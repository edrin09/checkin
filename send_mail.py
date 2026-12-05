# -*- coding: utf-8 -*-
"""签到汇总邮件

默认先跑 WorkBuddy、再跑 Trae 的每日积分领取（直接调用两个子脚本，签到逻辑与计划任务完全一致），
全部跑完后再把两个产品的账号状态合并成一张表，用 SMTP 发一封汇总邮件；
--mail-only 时只发信（计划任务的第二个动作就是这么用的）。

表格列：类型 | 账号 | 签到 | 签到前 | 签到后

邮件最下面会附一段「未签到成功原因」：从 checkin.log 里挑出终态失败行（限流、
登录态过期、接口失败、预算用完…），按原因归类后关联到未成功的账号。
发信成功后会清空 checkin.log，所以邮件必须自包含，不再让用户去翻日志；
--dry-run / --no-mail 不发信，也就不会清空日志。

余额来自两个签到脚本写进 accounts.json 的 balanceDay 快照：
  · pre  = 签到请求发出前读到的余额（即「昨天结束时的余额」，也就是签到前的余额）
  · post = 签到完成后刷新到的余额（服务端入账有延迟，脚本会重读几次再落盘）
  · 没有 balanceDay（今天没跑签到 / 旧数据）时退回 balance 缓存 + 各产品目录下的
    balance_history.json，拿不到签到前读数就用「签到后 - 今日签到积分」推算，前面加 ≈ 标记

用法：
  python send_mail.py               # 签到（各自带随机延时）→ 发汇总邮件
  python send_mail.py --no-delay    # 跳过随机延时，立即签到 → 发邮件
  python send_mail.py --mail-only   # 不签到，只按 accounts.json 现状发一封汇总
  python send_mail.py --no-mail     # 只签到，不发邮件
  python send_mail.py --dry-run     # 不发邮件，渲染到 mail_preview.html 预览
  python send_mail.py --only wb     # 只跑 WorkBuddy（Trae 用 --only trae）

邮件配置读同目录 .env（同名的系统环境变量优先），字段见 .env：
  MAIL_HOST / MAIL_PORT / MAIL_SECURE / MAIL_USER / MAIL_PASS / MAIL_TO（多个收件人用逗号分隔）
"""
import html
import json
import os
import re
import smtplib
import ssl
import subprocess
import sys
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

BASE_DIR = Path(__file__).parent
LOG_FILE = BASE_DIR / "checkin.log"          # 与两个签到脚本共用一份日志
LOG_TAG = "Mail"                             # 本脚本的日志前缀

# 登录态剩余天数 / 凭证提醒：与两个签到脚本、两个切换脚本共用同一套口径
sys.path.insert(0, str(BASE_DIR))
import cred_common as cred                   # noqa: E402  （必须在 sys.path 调整之后导入）

ENV_FILE = BASE_DIR / ".env"
PREVIEW_FILE = BASE_DIR / "mail_preview.html"
HISTORY_KEEP_DAYS = 60                        # 每个账号最多留 60 天快照

TODAY = datetime.now().strftime("%Y-%m-%d")

# 子脚本要用的解释器：与计划任务一致（自带 requests / pycryptodome）
SCHEDULED_PYTHON = r"C:\uv\py3.14.8\Scripts\python.exe"
PYTHON = SCHEDULED_PYTHON if Path(SCHEDULED_PYTHON).exists() else sys.executable

# 单个产品的执行上限（分钟）：子脚本自带 25 分钟预算，这里只兜底防止卡死
RUN_TIMEOUT_MINUTES = 40

PRODUCTS = [
    {
        "key": "wb",
        "name": "WorkBuddy",
        "script": BASE_DIR / "workbuddy" / "checkin_workbuddy.py",
        "store": BASE_DIR / "workbuddy" / "accounts.json",
        "history": BASE_DIR / "workbuddy" / "balance_history.json",   # 每日余额快照，算「昨日余额」用
    },
    {
        "key": "trae",
        "name": "Trae",
        "script": BASE_DIR / "trae" / "checkin_trae.py",
        "store": BASE_DIR / "trae" / "accounts.json",
        "history": BASE_DIR / "trae" / "balance_history.json",
    },
]

# 表格里产品标签的配色（邮件客户端只认行内样式）
TYPE_STYLE = {
    "WorkBuddy": ("#1d4ed8", "#dbeafe"),
    "Trae": ("#6d28d9", "#ede9fe"),
}


# ---- 基础 ----

def log(msg: str) -> None:
    """写一行日志：终端 + 根目录 checkin.log（带 [Mail] 前缀）"""
    tag = f"[{LOG_TAG}]"
    if msg.startswith(tag):
        msg = msg[len(tag):].lstrip()
    if msg and not msg.startswith("="):
        msg = f"{tag} {msg}"
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def fmt_num(value) -> str:
    """积分数字：整数不带小数，其余保留两位"""
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{v:.0f}" if abs(v - round(v)) < 0.005 else f"{v:.2f}"


def to_num(value):
    """能转成 float 就转，否则 None（accounts.json 里的字段可能是 null / 字符串）"""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    return f"{seconds // 60} 分 {seconds % 60:02d} 秒"


def fmt_delta(value) -> str:
    """增减量：始终带正负号，0 就是 0"""
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if abs(v) < 0.005:
        return "0"
    return f"{v:+.0f}" if abs(v - round(v)) < 0.005 else f"{v:+.2f}"


# ---- 余额快照（昨日余额的来源） ----
# 每个产品一份：workbuddy/balance_history.json、trae/balance_history.json，
# 键是账号在该产品里的原始标识（uid / userId），不带产品前缀。

def load_history(path: Path) -> dict:
    """读 {账号键: {日期: 剩余积分}}；文件不存在或损坏时按空历史处理"""
    entries = read_json(path).get("entries")
    return entries if isinstance(entries, dict) else {}


def save_history(path: Path, entries: dict) -> None:
    try:
        path.write_text(
            json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception as e:
        log(f"写入余额历史失败（{path.name}）：{type(e).__name__}：{e}")


def prev_entry(entries: dict, key: str):
    """该账号今天之前最近一次快照 → (日期, 余额)；没有就返回 None"""
    series = entries.get(key)
    if not isinstance(series, dict):
        return None
    dates = sorted(d for d in series if d < TODAY and series.get(d) is not None)
    if not dates:
        return None
    try:
        return dates[-1], float(series[dates[-1]])
    except (TypeError, ValueError):
        return None


def record_balances(path: Path, entries: dict, rows: list) -> None:
    """把今天读到的余额写进快照（只记今天确实刷新过、且签到积分已入账的值）"""
    changed = False
    for row in rows:
        if row["left"] is None or not row["fresh"] or row["pending"]:
            continue
        series = entries.get(row["id"])
        if not isinstance(series, dict):
            series = entries[row["id"]] = {}
        if series.get(TODAY) != row["left"]:
            series[TODAY] = row["left"]
            changed = True
    for key in list(entries):
        series = entries[key]
        if not isinstance(series, dict):
            entries.pop(key)
            continue
        if len(series) > HISTORY_KEEP_DAYS:
            for old in sorted(series)[:len(series) - HISTORY_KEEP_DAYS]:
                series.pop(old, None)
        if not series:
            entries.pop(key)
    if changed or not path.exists():
        save_history(path, entries)


# ---- 邮件配置 ----

def load_env() -> None:
    """把 .env 里的键值补进环境变量（已存在的系统环境变量优先，方便临时覆盖）"""
    if not ENV_FILE.exists():
        return
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except Exception as e:
        log(f"读取 .env 失败：{e}")
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def cfg(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


# ---- 执行签到 ----

def run_product(product: dict, extra_args: list) -> dict:
    """跑一个产品的签到脚本，返回 {code, seconds}"""
    script = product["script"]
    if not script.exists():
        log(f"[{product['name']}] 找不到脚本：{script}")
        return {"code": "missing", "seconds": 0.0}

    cmd = [PYTHON, str(script)] + extra_args
    log(f"[{product['name']}] 开始执行（{' '.join(extra_args) or '默认参数'}）")
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(script.parent), stdin=subprocess.DEVNULL,
                              timeout=RUN_TIMEOUT_MINUTES * 60)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        code = "timeout"
        log(f"[{product['name']}] 超过 {RUN_TIMEOUT_MINUTES} 分钟仍未结束，已中断")
    except Exception as e:
        code = f"error:{type(e).__name__}"
        log(f"[{product['name']}] 启动失败：{e}")
    seconds = time.time() - started
    log(f"[{product['name']}] 执行结束：退出码 {code}，用时 {fmt_duration(seconds)}")
    return {"code": code, "seconds": seconds}


# ---- 汇总数据 ----

def balance_cache_today(bal: dict) -> bool:
    """balance.updatedAt 是不是今天：不是就说明本轮没刷新成功，沿用旧缓存"""
    try:
        return datetime.fromtimestamp(float(bal.get("updatedAt")) / 1000).strftime("%Y-%m-%d") == TODAY
    except (TypeError, ValueError, OSError, OverflowError):
        return False


def collect_rows(product: dict, history: dict) -> list:
    """从 accounts.json 读出该产品的账号状态，整理成统一的行（含签到前/签到后余额）

    余额取值优先级：
      · 签到后：balanceDay.post（今天签到过程中读到的，最贴近真实）
      · 签到前：balanceDay.pre（签到请求发出前读到的，就是「昨天结束时的余额」）
      · 没有 balanceDay 时退回 balance 缓存（校验 updatedAt 是否今天）+ 该产品目录下的
        balance_history.json，再拿不到签到前读数就用「签到后 - 今日签到积分」推算，标记为 ≈
    """
    store = read_json(product["store"])
    rows = []
    for rec in (store.get("accounts") or {}).values():
        st = rec.get("lastStatus") or {}
        same_day = st.get("date") == TODAY
        if product["key"] == "wb":
            name = (rec.get("nickname") or Path(rec.get("source") or "").stem
                    or (rec.get("uid") or "")[:8])
            credit = st.get("today_credit") if same_day else None
            raw_id = rec.get("uid") or ""
        else:
            name = rec.get("username") or rec.get("userId") or "?"
            credit = st.get("credit") if same_day else None
            raw_id = rec.get("userId") or ""

        bal = rec.get("balance") or {}
        day = rec.get("balanceDay") if isinstance(rec.get("balanceDay"), dict) else {}
        day_ok = day.get("date") == TODAY

        # 签到后余额
        if day_ok and day.get("post") is not None:
            left, fresh = to_num(day.get("post")), True
        else:
            left, fresh = to_num(bal.get("left")), balance_cache_today(bal)
        pending = bool(day_ok and day.get("pending") and left is not None)

        key = raw_id or name          # 与 history 文件里的键一致（该产品自己的账号标识）
        # 签到前余额，按可信度依次取：
        #   pre     = 签到请求发出前真实读到的余额（签到脚本写进 balanceDay 的 pre）
        #   derived = 没有真实读数时按「签到后 - 今日签到积分」倒推
        #   history = 连积分都不知道才退回昨日快照（那个值是昨天签到后的，夹着昨天的消耗，只作兜底）
        prev_left, prev_est, prev_src = None, False, "none"
        if day_ok and day.get("pre") is not None:
            prev_left, prev_est = to_num(day.get("pre")), bool(day.get("pre_est"))
            prev_src = "pre"
        elif left is not None and fresh and credit is not None:
            prev_left, prev_est = round(left - float(credit), 2), True
            prev_src = "derived"
        elif left is not None:
            hit = prev_entry(history, key)
            if hit:
                prev_left = hit[1]
                prev_est, prev_src = True, "history"

        awarded = to_num(day.get("awarded")) if day_ok else None
        if not awarded:
            awarded = to_num(credit)
        expected = None
        if pending and prev_left is not None and awarded:
            expected = round(prev_left + awarded, 2)

        rows.append({
            "type": product["name"],
            "id": key,
            "name": name,
            "today": same_day,
            "checked": bool(st.get("checked_in")) if same_day else False,
            "credit": credit,
            "left": left,
            "fresh": fresh,
            "pending": pending,
            "expected": expected,
            "prev_left": prev_left,
            "prev_est": prev_est,
            "prev_src": prev_src,
            "delta": (left - prev_left) if (left is not None and prev_left is not None) else None,
        })
    rows.sort(key=lambda r: str(r["name"]).casefold())
    return rows


def summarize(rows: list) -> dict:
    total = len(rows)
    done = sum(1 for r in rows if r["checked"])
    credit_sum = sum(float(r["credit"]) for r in rows if r["credit"] is not None)
    known = [r for r in rows if r["left"] is not None]
    # 只有本轮确实刷新过余额、且签到积分已经入账的账号才参与「签到前 → 签到后」合计，
    # 否则拿旧缓存或未入账的读数算增减会失真
    compared = [r for r in known if r["prev_left"] is not None and r["fresh"] and not r["pending"]]
    return {
        "total": total, "done": done,
        "credit": credit_sum,
        "left": sum(r["left"] for r in known), "balance_known": len(known),
        "prev": sum(r["prev_left"] for r in compared),
        "today_cmp": sum(r["left"] for r in compared),
        "prev_known": len(compared),
        "delta": sum(r["delta"] for r in compared) if compared else None,
        "stale": [r["name"] for r in known if not r["fresh"]],
        "pending": [r["name"] for r in known if r["pending"]],
        "derived": [r["name"] for r in known if r.get("prev_src") == "derived"],
    }


def balance_text(row: dict) -> str:
    """纯文本里的余额：签到前 → 签到后；没刷新 / 积分没入账的不参与对比，直接标注"""
    if row["left"] is None:
        return "—"
    today = fmt_num(row["left"])
    if not row["fresh"]:
        return f"{today}（未刷新，沿用上次读数）"
    if row["pending"]:
        note = f"待入账，预计 {fmt_num(row['expected'])}" if row["expected"] else "待入账"
        return f"{today}（{note}）"
    if row["prev_left"] is None:
        return today
    mark = "≈" if row["prev_est"] else ""
    return f"{mark}{fmt_num(row['prev_left'])} → {today}"


def check_mark(row: dict) -> str:
    if row["checked"]:
        return "✅"
    return "❌" if row["today"] else "—"


def build_subject(groups: list) -> str:
    all_rows = [r for _, rows in groups for r in rows]
    s = summarize(all_rows)
    subject = f"[签到汇总] {TODAY} · {s['done']}/{s['total']} 已领取"
    if s["balance_known"]:
        subject += f" · 余额 {fmt_num(s['left'])}"
        if s["delta"] is not None:
            subject += f"（{fmt_delta(s['delta'])}）"
    return subject


# ---- 未签到成功原因汇总 ----
# 发信成功后 checkin.log 会被清空，所以「为什么没签到成功」必须在邮件里自包含：
# 只挑日志里的「终态失败」行，按原因归类并关联到汇总表里未成功的账号。
# 中间态（限流重试、续期告警、余额等待、账号间隔…）不进汇总，避免刷屏。

LOG_LINE_RE = re.compile(r"^\[(?P<ts>[^\]]+)\]\s+\[(?P<tag>[^\]]+)\]\s+(?P<rest>.*)$")
ACCOUNT_RE = re.compile(r"^\[(?P<who>[^\]]+)\]\s*(?P<msg>.*)$")

# 这些是过程信息，不是失败结论
FAIL_NOISE = (
    "第 ", "后发起第", "命中限流 9074", "使用随机设备号", "后处理下一个账号",
    "查询签到状态失败（继续尝试领取）", "签到失败，尝试续期登录态后重试",
    "自动续期失败", "余额暂未入账", "重读后余额仍未到账", "查询积分余额失败",
    "当前积分余额", "客户端登录态落后于账号库", "没有需要续期的账号",
    "凭证提醒",        # 提醒是预警，不是失败原因，别混进「未签到成功原因」
)

# 鉴权被拒（网关 401/403、续期凭证被撤销、invalid_grant）：结论是「需要重新登录」。
# 这类行哪怕长得像中间态（上面 FAIL_NOISE 里的「查询积分余额失败」「自动续期失败」），
# 也必须参与归因，否则整个账号会被归成「签到接口返回失败」，看起来像接口故障
AUTH_FAIL_RE = re.compile(r"HTTP\s*40[13]|invalid_grant|refresh token revoked|鉴权失败")

# (匹配式, 归一化文案)：文案固定，同一原因的多个账号才能合并成一行
FAIL_RULES = [
    (r"已重试\s*\d+\s*次仍被限流\s*9074|仍被限流\s*9074",
     "服务端限流（9074 当前参与用户太多），重试后仍未成功"),
    # 登录态类失败统一成一句：过期、凭证被撤销、网关 401 都只能靠重新登录解决
    (r"accessToken\s*已于.*过期|登录态已过期|登录态需要重新登录|续期凭证已失效|需要重新登录"
     r"|HTTP\s*40[13]|invalid_grant|refresh token revoked|鉴权失败",
     "登录态已失效，需要重新登录"),
    (r"\(API\)\s*签到失败|领取积分失败|签到请求失败",
     "签到接口返回失败"),
    (r"剩余时间不足以再重试",
     "剩余时间不足，跳过重试（留给下午补签）"),
    (r"已用满\s*\d+\s*分钟预算",
     "运行预算用完，剩余账号本轮未跑到（留给下午补签）"),
    (r"没有可用登录态|没有可用 token",
     "本机账号没有可用登录态，未参与签到"),
    (r"^ERROR|启动失败|超过\s*\d+\s*分钟仍未结束|找不到脚本",
     "签到脚本执行异常"),
]

FAIL_UNKNOWN = "本轮日志里没有明确的失败记录（可能未跑到 / 计划任务未触发）"
MAX_FAILURE_LINES = 8


def read_log_text() -> str:
    """读共用日志全文（必须在发信 / 清空之前取）"""
    try:
        return LOG_FILE.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""


def split_log_line(line: str):
    """拆成 (日期, 产品标签, 账号名或 None, 消息)；不是标准日志行返回 None"""
    m = LOG_LINE_RE.match(line.strip())
    if not m:
        return None
    ts, tag, rest = m.group("ts"), m.group("tag"), m.group("rest")
    who = None
    am = ACCOUNT_RE.match(rest)
    if am:
        who, rest = am.group("who"), am.group("msg")
    if who:
        # 日志里的账号标签是「昵称 + uid/userId」，展示时去掉后面的标识
        who = re.sub(r"\s+[0-9a-zA-Z]{6,}$", "", who).strip() or who
    return ts[:10], tag, who, rest.strip()


def collect_failures(log_text: str, all_rows: list, runs: dict) -> list:
    """把「本轮没签到成功」的原因按类别聚合。

    返回 [{"reason": 原因, "names": [账号…]}, ...]；names 为空表示全局性原因。
    只认最近一个有签到记录的日期，避免发信前没清空时把前几天的内容混进来；
    日志里找不到原因的未成功账号，用兜底文案补一条，不让邮件里出现「原因不明」。
    """
    pending = {(r["type"], str(r["name"])): f'{r["type"]} {r["name"]}'
               for r in all_rows if not r["checked"]}
    bad_run = any(str(i.get("code")) != "0" for i in (runs or {}).values())
    if not pending and not bad_run:
        return []                      # 全部签到成功，邮件底部不必出现这一块

    parsed = []
    for line in log_text.splitlines():
        item = split_log_line(line)
        if not item:
            continue
        date, tag, who, msg = item
        if tag == LOG_TAG or not msg:       # 跳过 [Mail] 自产日志
            continue
        parsed.append((date, tag, who, msg))
    dates = sorted({p[0] for p in parsed})
    if dates:
        parsed = [p for p in parsed if p[0] == dates[-1]]

    grouped = {}                          # reason -> {"pos": 顺序, "names": []}
    seen = set()                          # (账号, 原因) 去重
    explained = set()                     # 已有明确原因的未成功账号

    def add(reason: str, name: str, pos: int) -> None:
        g = grouped.setdefault(reason, {"pos": pos, "names": []})
        g["pos"] = min(g["pos"], pos)
        if name and name not in g["names"]:
            g["names"].append(name)

    for _date, tag, who, msg in parsed:
        # 鉴权失败的行不按中间态过滤：它就是「没签上」的最终原因
        if not AUTH_FAIL_RE.search(msg) and any(n in msg for n in FAIL_NOISE):
            continue
        hit = None
        for i, (pat, reason) in enumerate(FAIL_RULES):
            if re.search(pat, msg):
                hit = (i, reason)
                break
        if not hit:
            continue
        pos, reason = hit
        if not who:
            add(reason, "", pos)           # 预算用完 / 无登录态 / 脚本异常等全局原因
            continue
        key = (tag, who)
        display = pending.get(key)
        if not display:                    # 账号名可能与 accounts.json 里的略有出入
            for (ptype, pname), label in pending.items():
                if ptype == tag and (pname == who or pname in who or who in pname):
                    display, key = label, (ptype, pname)
                    break
        if not display or (key, reason) in seen:
            continue                      # 该账号最终成功了，不作为「未成功原因」
        seen.add((key, reason))
        explained.add(key)
        add(reason, display, pos)

    missing = [label for key, label in pending.items() if key not in explained]
    if missing:
        g = grouped.setdefault(FAIL_UNKNOWN, {"pos": len(FAIL_RULES) + 1, "names": []})
        g["names"].extend(x for x in missing if x not in g["names"])

    for name, info in (runs or {}).items():
        if str(info.get("code")) != "0":
            add(f"{name} 脚本退出码 {info['code']}（异常，详见本轮执行）", "", len(FAIL_RULES))

    items = [{"reason": reason, "names": g["names"]}
             for reason, g in sorted(grouped.items(), key=lambda kv: (kv[1]["pos"], kv[0]))]
    return items[:MAX_FAILURE_LINES]


def collect_cred_alerts(products: list) -> list:
    """找出「快到期 / 已作废」的登录态。

    这与失败原因是两件事：账号今天可能签到成功，但它的登录态只剩几天，或者续期凭证
    已被服务端作废。到期后脚本换不回来，只能人工在客户端重新登录一次，所以要提前提醒。
    返回 [{product, name, level, text}]，level 2 = 必须处理（已作废），1 = 建议处理。

    判断一律交给 cred_common.cred_alert()：数据源（续期凭证到期）、取整、阈值、文案
    与签到脚本写进 accounts.md 的那句话完全相同，避免「文档说 172 天、邮件说 6 天」。
    """
    out = []
    for product in products:
        store = read_json(product["store"])
        for rec in (store.get("accounts") or {}).values():
            if product["key"] == "wb":
                name = rec.get("nickname") or (rec.get("uid") or "")[:8] or "?"
            else:
                name = rec.get("username") or rec.get("userId") or "?"
            level, text = cred.cred_alert(rec, product["key"])
            if level:
                out.append({"product": product["name"], "name": name,
                            "level": level, "text": text})
    return sorted(out, key=lambda x: (-x["level"], x["product"], x["name"]))


def cred_next_expiry(products: list):
    """全库最近到期的一个登录态 → (产品名, 账号名, 剩余天数, 到期时间)；没有凭证返回 None

    只用于「一切正常」时的报平安：给个具体天数，邮件里的数字就能和 accounts.md 对上。
    """
    best = None
    for product in products:
        store = read_json(product["store"])
        for rec in (store.get("accounts") or {}).values():
            days = cred.cred_days_left(rec)
            if days is None:
                continue
            if product["key"] == "wb":
                name = rec.get("nickname") or (rec.get("uid") or "")[:8] or "?"
            else:
                name = rec.get("username") or rec.get("userId") or "?"
            if best is None or days < best[2]:
                best = (product["name"], name, days, cred.cred_expire_text(rec))
    return best


def cred_lines(alerts: list, next_expiry=None) -> list:
    """纯文本版登录态区块：有提醒就逐条列，全部正常就给一句带天数的结论

    两种形态用的是同一套数字（cred_common），所以邮件里的天数和 accounts.md 里的
    「登录态」列永远相等——以前只在快到期时才输出，正常时什么都不说，出问题时才发现
    两处对不上。
    """
    if not alerts:
        if not next_expiry:
            return ["", "登录态：全部正常。"]
        product, name, days, expire_at = next_expiry
        return ["", f"登录态：全部正常，最近到期 {product} {name} "
                    f"{cred.cred_days_text(days)}（{expire_at} 到期）。"]
    lines = ["", "登录态提醒（到期后脚本无法自愈，需人工在客户端登录一次）："]
    for item in alerts:
        tag = "必须处理" if item["level"] >= 2 else "建议处理"
        lines.append(f"  [{tag}] {item['product']} {item['name']}：{item['text']}")
    return lines


def cred_html(alerts: list, next_expiry=None) -> str:
    """HTML 版登录态卡片：有提醒时黄色告警，全部正常时一行浅灰说明"""
    esc = html.escape
    if not alerts:
        if not next_expiry:
            return ('<p style="margin:10px 0 0;font-size:11px;line-height:17px;color:#9ca3af">'
                    '登录态：全部正常</p>')
        product, name, days, expire_at = next_expiry
        return ('<p style="margin:10px 0 0;font-size:11px;line-height:17px;color:#9ca3af">'
                f'登录态：全部正常，最近到期 {esc(str(product))} {esc(str(name))} '
                f'{esc(cred.cred_days_text(days))}（{esc(expire_at)} 到期）</p>')
    items = ""
    for item in alerts:
        bad = item["level"] >= 2
        color = "#b91c1c" if bad else "#b45309"
        tag = "必须处理" if bad else "建议处理"
        items += (f'<li style="margin:0 0 3px;line-height:18px">'
                  f'<b style="color:{color}">[{tag}]</b> '
                  f'{esc(item["product"])} {esc(item["name"])}：{esc(item["text"])}</li>')
    return (f'<div style="margin:14px 0 0;padding:10px 12px;background:#fffbeb;'
            f'border:1px solid #fde68a;border-radius:6px">'
            f'<div style="margin:0 0 6px;font-size:12px;font-weight:600;color:#92400e">'
            f'登录态提醒（到期后脚本无法自愈，需人工在客户端登录一次）</div>'
            f'<ul style="margin:0;padding-left:18px;font-size:11px;line-height:18px;color:#78350f">'
            f'{items}</ul></div>')


def failure_lines(failures: list) -> list:
    """纯文本版底部区块；没有失败时返回空列表"""
    if not failures:
        return []
    lines = ["", "未签到成功原因（本轮日志汇总）："]
    for item in failures:
        names = ("：" + "、".join(item["names"])) if item["names"] else ""
        lines.append(f"  · {item['reason']}{names}")
    return lines


def failure_html(failures: list) -> str:
    """HTML 版底部卡片；没有失败时不渲染"""
    if not failures:
        return ""
    esc = html.escape
    items = []
    for item in failures:
        reason = esc(item["reason"])
        names = ""
        if item["names"]:
            names = '<span style="color:#475569">：' + esc("、".join(item["names"])) + "</span>"
        items.append(f'<li style="margin:0 0 3px;line-height:18px">{reason}{names}</li>')
    return (f'<div style="margin:14px 0 0;padding:10px 12px;background:#f8fafc;'
            f'border:1px solid #e5e7eb;border-radius:6px">'
            f'<div style="margin:0 0 6px;font-size:12px;font-weight:600;color:#334155">'
            f'未签到成功原因（本轮日志汇总）</div>'
            f'<ul style="margin:0;padding-left:18px;font-size:11px;line-height:18px;color:#64748b">'
            f'{"".join(items)}</ul></div>')


def render_text(groups: list, runs: dict, failures: list, alerts: list = None,
                next_expiry=None) -> str:
    """纯文本版（不支持 HTML 的客户端看这个）"""
    all_rows = [r for _, rows in groups for r in rows]
    lines = [
        f"每日积分领取汇总 · {TODAY}",
        "=" * 64,
        "类型 | 账号 | 签到 | 签到前 → 签到后",
        "-" * 64,
    ]
    for row in all_rows:
        lines.append(f"{row['type']} | {row['name']} | {check_mark(row)} | {balance_text(row)}")
    lines.append("-" * 64)
    s = summarize(all_rows)
    if s["prev_known"]:
        lines.append(f"余额合计：签到前 {fmt_num(s['prev'])} → 签到后 {fmt_num(s['today_cmp'])}"
                     f"（{fmt_delta(s['delta'])}，今日签到积分 {fmt_num(s['credit'])}）")
    if s["pending"]:
        lines.append(f"待入账：{'、'.join(s['pending'])}（积分已领到，余额接口还没刷新出来）")
    if s["stale"]:
        lines.append(f"余额未刷新：{'、'.join(s['stale'])}（沿用上次读数，未计入对比）")
    if any(r["prev_est"] for r in all_rows):
        lines.append("注：带 ≈ 的签到前余额是推算值——按「签到后余额 - 今日签到积分」倒推，"
                     "没有积分信息时才退回昨日快照")
    if s["derived"]:
        lines.append(f"     本轮没读到签到前的真实余额（{len(s['derived'])} 个账号），"
                     "下次签到起会在签到请求前先读一次")
    lines.append("说明：签到前 = 签到请求发出前的余额（即昨天结束时的余额）；"
                 "签到后 = 签到完成后刷新到的余额")
    missing = [f"{r['type']} {r['name']}" for r in all_rows if not r["checked"]]
    if missing:
        lines += ["", f"未完成领取：{'、'.join(missing)}（原因见邮件末尾汇总）"]
    if runs:
        lines += ["", "本轮执行："]
        for name, info in runs.items():
            bad = str(info["code"]) != "0"
            lines.append(f"  {name} 退出码 {info['code']}，用时 {fmt_duration(info['seconds'])}"
                         + ("  ← 异常，原因见邮件末尾汇总" if bad else ""))
    lines += cred_lines(alerts or [], next_expiry)   # 登录态：签到成功也要看
    lines += failure_lines(failures)      # 最下面：未签到成功的原因
    return "\n".join(lines) + "\n"


# 窄屏（手机）断点：只覆盖内边距和字号，表格结构不变。
# 单列成常量是因为里面有 CSS 的 { }，塞进 f-string 会炸。
MOBILE_STYLE = """<style type="text/css">
@media only screen and (max-width: 480px) {
  table.mail-table th, table.mail-table td { padding: 3px 3px !important; }
  table.mail-table th { font-size: 10px !important; }
  table.mail-table .c-name { font-size: 12px !important; }
  table.mail-table .badge { font-size: 9px !important; padding: 0 4px !important; line-height: 13px !important; }
  table.mail-table .c-bal, table.mail-table .c-mark, table.mail-table .c-prev { font-size: 12px !important; }
  table.mail-table .c-delta { font-size: 9px !important; }
}
</style>"""


def balance_cells(row: dict) -> tuple:
    """返回（签到前单元格 HTML, 签到后单元格 HTML）。

    签到前：有签到前读数就用真实值，推算值前加 ≈，没有就 —。
    签到后：只显示最终余额；本轮没刷新成功时灰色显示「未刷新」，
            签到积分还没入账时标「待入账」并提示预计值。
    """
    if row["prev_left"] is None:
        prev_html = '<span style="color:#9ca3af">—</span>'
    elif row["prev_est"]:
        prev_html = f'<span style="color:#6b7280" title="按签到后余额-今日签到积分推算">≈{fmt_num(row["prev_left"])}</span>'
    else:
        prev_html = f'<span style="color:#4b5563">{fmt_num(row["prev_left"])}</span>'

    if row["left"] is None:
        today_html = '<div style="font-size:13px;font-weight:600;color:#111827">—</div>'
    elif not row["fresh"]:
        today_html = (f'<div style="font-size:13px;font-weight:600;color:#6b7280">{fmt_num(row["left"])}</div>'
                      '<div class="c-delta" style="font-size:10px;line-height:13px;color:#9ca3af">未刷新</div>')
    elif row["pending"]:
        tip = f"签到积分未入账，按签到前+今日积分应为 {fmt_num(row['expected'])}" if row["expected"] else "签到积分未入账"
        today_html = (f'<div style="font-size:13px;font-weight:600;color:#111827">{fmt_num(row["left"])}</div>'
                      f'<div class="c-delta" style="font-size:10px;line-height:13px;color:#b45309" title="{tip}">待入账</div>')
    else:
        today_html = f'<div style="font-size:13px;font-weight:600;color:#111827">{fmt_num(row["left"])}</div>'
    return prev_html, today_html


def render_html(groups: list, runs: dict, failures: list, alerts: list = None,
                next_expiry=None) -> str:
    """HTML 版邮件：手机 / 电脑都能看。

    手机端的坑与对策：
      · 表格加 36 位 uid 会把每列挤到几像素宽，数字被拆行——uid 列直接删掉
      · 表头五列：类型 / 账号 / 签到 / 签到前 / 签到后，每行单行显示，整体更紧凑
      · 数字列一律 nowrap，宁可整列变宽也不在数字中间换行
      · 签到前与签到后并列，直接对比两个数字即可判断签到是否到账，不再叠加增减小字
    """
    all_rows = [r for _, rows in groups for r in rows]
    esc = html.escape

    cell = "padding:3px 6px;border-bottom:1px solid #eef2f7;line-height:17px"
    rows_html = []
    for idx, row in enumerate(all_rows):
        fg, bg = TYPE_STYLE.get(row["type"], ("#374151", "#f3f4f6"))
        zebra = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        mark = check_mark(row)
        mark_color = "#16a34a" if row["checked"] else ("#dc2626" if row["today"] else "#9ca3af")
        prev_html, today_html = balance_cells(row)
        rows_html.append(
            f'<tr style="background:{zebra}">'
            f'<td class="c-type" style="padding:3px 6px;border-bottom:1px solid #eef2f7;line-height:17px;white-space:nowrap">'
            f'<span class="badge" style="display:inline-block;padding:0 5px;border-radius:8px;'
            f'font-size:10px;line-height:15px;color:{fg};background:{bg}">{esc(row["type"])}</span></td>'
            f'<td class="c-name" style="{cell};font-size:13px;font-weight:600;color:#111827">{esc(str(row["name"]))}</td>'
            f'<td class="c-mark" style="{cell};text-align:center;color:{mark_color};font-size:13px">{mark}</td>'
            f'<td class="c-prev" style="{cell};text-align:right;font-size:13px;white-space:nowrap">{prev_html}</td>'
            f'<td class="c-bal" style="{cell};text-align:right;white-space:nowrap">{today_html}</td>'
            f'</tr>'
        )

    note = ""
    s = summarize(all_rows)
    missing = [f'{r["type"]} {r["name"]}' for r in all_rows if not r["checked"]]
    if missing:
        note += (f'<p style="margin:12px 0 0;padding:9px 11px;background:#fef2f2;'
                 f'border-left:3px solid #dc2626;color:#991b1b;font-size:12px;line-height:19px">'
                 f'未完成领取：{esc("、".join(missing))}（原因见邮件末尾汇总）</p>')
    if s["prev_known"]:
        d_val = s["delta"] or 0
        d_color = "#16a34a" if d_val > 0.005 else ("#dc2626" if d_val < -0.005 else "#6b7280")
        note += (f'<p style="margin:10px 0 0;font-size:12px;line-height:19px;color:#6b7280">'
                 f'余额合计：签到前 {fmt_num(s["prev"])} → 签到后 '
                 f'<b style="color:#111827">{fmt_num(s["today_cmp"])}</b>'
                 f'（<b style="color:{d_color}">{fmt_delta(s["delta"])}</b>，'
                 f'今日签到积分 {fmt_num(s["credit"])}）</p>')
    if s["pending"]:
        note += (f'<p style="margin:4px 0 0;font-size:11px;line-height:17px;color:#b45309">'
                 f'待入账：{esc("、".join(s["pending"]))}（积分已领到，余额接口还没刷新出来，'
                 f'签到后一列暂时是入账前的读数）</p>')
    if s["stale"]:
        note += (f'<p style="margin:4px 0 0;font-size:11px;line-height:17px;color:#b45309">'
                 f'余额未刷新：{esc("、".join(s["stale"]))}（沿用上次读数，未计入对比）</p>')
    if any(r["prev_est"] for r in all_rows):
        note += ('<p style="margin:4px 0 0;font-size:11px;line-height:17px;color:#9ca3af">'
                 '带 ≈ 的签到前余额是推算值——按「签到后余额 - 今日签到积分」倒推，'
                 '没有积分信息时才退回昨日快照</p>')
    if s["derived"]:
        note += (f'<p style="margin:4px 0 0;font-size:11px;line-height:17px;color:#9ca3af">'
                 f'本轮没读到签到前的真实余额（{len(s["derived"])} 个账号），'
                 f'下次签到起会在签到请求前先读一次</p>')
    note += ('<p style="margin:4px 0 0;font-size:11px;line-height:17px;color:#9ca3af">'
             '签到前 = 签到请求发出前的余额（即昨天结束时的余额）；'
             '签到后 = 签到完成后刷新到的余额</p>')
    if runs:
        items = ""
        for name, info in runs.items():
            bad = str(info["code"]) != "0"
            color = "#dc2626" if bad else "#8b95a5"
            items += (f'<span style="display:inline-block;margin-right:12px;color:{color}">'
                      f'{esc(name)} 退出码 <b>{esc(str(info["code"]))}</b>'
                      f'，用时 {fmt_duration(info["seconds"])}'
                      + ("　← 异常，原因见邮件末尾汇总" if bad else "")
                      + "</span>")
        bad_any = any(str(i["code"]) != "0" for i in runs.values())
        note += (f'<p style="margin:10px 0 0;font-size:12px;line-height:19px;'
                 f'color:{"#b91c1c" if bad_any else "#8b95a5"}">本轮执行：{items}</p>')

    note += cred_html(alerts or [], next_expiry)   # 登录态：签到成功也要看
    note += failure_html(failures)        # 最下面：未签到成功的原因

    return f"""<div style="max-width:560px;margin:0 auto;padding:2px;font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;color:#1f2937">
{MOBILE_STYLE}
<h2 style="margin:0 0 3px;font-size:18px;line-height:26px;color:#111827">每日积分领取汇总</h2>
<p style="margin:0 0 8px;font-size:12px;color:#9ca3af">{TODAY}</p>
<table class="mail-table" cellpadding="0" cellspacing="0" width="100%" style="width:100%;max-width:560px;table-layout:fixed;border-collapse:collapse;border:1px solid #e5e7eb;font-size:13px">
  <colgroup>
    <col style="width:17%" />
    <col style="width:33%" />
    <col style="width:10%" />
    <col style="width:20%" />
    <col style="width:20%" />
  </colgroup>
  <thead>
    <tr style="background:#f1f5f9">
      <th style="padding:6px 6px;text-align:left;font-size:12px;font-weight:600;color:#475569;border-bottom:1px solid #e5e7eb;white-space:nowrap">类型</th>
      <th style="padding:6px 6px;text-align:left;font-size:12px;font-weight:600;color:#475569;border-bottom:1px solid #e5e7eb">账号</th>
      <th style="padding:6px 6px;text-align:center;font-size:12px;font-weight:600;color:#475569;border-bottom:1px solid #e5e7eb;white-space:nowrap">签到</th>
      <th style="padding:6px 6px;text-align:right;font-size:12px;font-weight:600;color:#475569;border-bottom:1px solid #e5e7eb;white-space:nowrap">签到前</th>
      <th style="padding:6px 6px;text-align:right;font-size:12px;font-weight:600;color:#475569;border-bottom:1px solid #e5e7eb;white-space:nowrap">签到后</th>
    </tr>
  </thead>
  <tbody>
{''.join(rows_html)}
  </tbody>
</table>
{note}
</div>"""


# ---- 发信 ----

def send_mail(subject: str, text: str, html_body: str) -> bool:
    host, port = cfg("MAIL_HOST"), int(cfg("MAIL_PORT", "465") or 465)
    user, password = cfg("MAIL_USER"), cfg("MAIL_PASS")
    to_list = [x.strip() for x in cfg("MAIL_TO").replace(";", ",").split(",") if x.strip()]
    secure = cfg("MAIL_SECURE", "true").lower() in ("1", "true", "yes", "on")

    if not (host and user and password and to_list):
        log("邮件配置不完整：请在 .env 里填 MAIL_HOST / MAIL_USER / MAIL_PASS / MAIL_TO")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg("MAIL_FROM") or user
    msg["To"] = ", ".join(to_list)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")

    try:
        if secure:
            with smtplib.SMTP_SSL(host, port, timeout=30,
                                  context=ssl.create_default_context()) as smtp:
                smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(user, password)
                smtp.send_message(msg)
    except Exception as e:
        log(f"发送失败：{type(e).__name__}：{e}")
        return False
    log(f"邮件已发送 → {'、'.join(to_list)}：{subject}")
    return True


def clear_log() -> None:
    """发信成功后清空共用日志（只清文件，终端输出保留）

    必须是 main() 里最后一次写日志的动作：清空之后再调 log() 会立刻写回一行，
    看起来就像没清干净。失败只提示、不影响本轮已经发出去的邮件。
    """
    stamp = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] [{LOG_TAG}]"
    try:
        LOG_FILE.write_text("", encoding="utf-8")
        print(f"{stamp} 日志已清空：{LOG_FILE.name}（下次签到会重新写入）", flush=True)
    except Exception as e:
        print(f"{stamp} 清空日志失败：{type(e).__name__}：{e}", flush=True)


# ---- 主流程 ----

def main() -> int:
    argv = sys.argv[1:]
    dry_run = "--dry-run" in argv
    mail_only = "--mail-only" in argv
    no_mail = "--no-mail" in argv
    only = ""
    if "--only" in argv:
        i = argv.index("--only")
        if i + 1 < len(argv):
            only = argv[i + 1].strip().lower()

    load_env()
    log("=" * 50)
    log(f"开始：{'只发汇总' if mail_only else '领取积分 → 发汇总'}"
        f"（{'预览模式，不发信' if dry_run else '正常发信'}）")
    log("=" * 50)

    targets = [p for p in PRODUCTS if not only or p["key"] == only]
    if not targets:
        log(f"--only 参数无效：{only}（可选 wb / trae）")
        return 1

    runs = {}
    if not mail_only:
        # 两个产品串行跑：日志按时间段就能分清是哪个产品的（与现有计划任务的节奏一致）
        child_args = ["--no-delay"] if "--no-delay" in argv else []
        for product in targets:
            runs[product["name"]] = run_product(product, child_args)

    groups = []
    for product in targets:
        # 各产品一份余额快照：先用它算「签到前」，再把今天的读数记进同一个文件
        history = load_history(product["history"])
        rows = collect_rows(product, history)
        if rows:
            groups.append((product["name"], rows))
            record_balances(product["history"], history, rows)
    if not groups:
        log("没有读到任何账号数据：先确认 accounts.json 里有账号（workbuddy/trae 各跑一次 --list）")
        return 1

    all_rows = [r for _, rows in groups for r in rows]

    # 发信后日志会被清空，失败原因必须在这之前从日志里取出来，直接写进邮件
    log_text = read_log_text()
    failures = collect_failures(log_text, all_rows, runs)
    # 凭证提醒只看 accounts.json 的现状：与「今天有没有签到成功」无关
    alerts_all = collect_cred_alerts([p for p in targets])
    # 已经挂在「未签到成功原因」里的账号不再在提醒里重复一遍（同一件事说两次反而看不清）
    fail_names = {n for item in failures for n in item["names"]}
    alerts = [a for a in alerts_all
              if a["level"] < 2 or f"{a['product']} {a['name']}" not in fail_names]
    # 一条提醒都没有时才报平安；否则「全部正常」会和上面的告警自相矛盾
    next_expiry = None if alerts_all else cred_next_expiry(targets)

    subject = build_subject(groups)
    text = render_text(groups, runs, failures, alerts, next_expiry)
    html_body = render_html(groups, runs, failures, alerts, next_expiry)

    if dry_run:
        PREVIEW_FILE.write_text(html_body, encoding="utf-8")
        log(f"预览已写入 {PREVIEW_FILE}（未发信）")
        print("\n" + text)
        return 0

    if no_mail:
        log("--no-mail：跳过发信")
        print("\n" + text)
        return 0

    ok = send_mail(subject, text, html_body)
    if not ok:
        return 1

    s = summarize(all_rows)
    log(f"汇总：{s['done']}/{len(all_rows)} 个账号已领取，"
        f"今日积分 {fmt_num(s['credit'])}，余额合计 {fmt_num(s['left'])}"
        + (f"（签到前 {fmt_num(s['prev'])}，{fmt_delta(s['delta'])}）" if s["prev_known"] else ""))
    # 最后一步：邮件已经发出，清空共用日志（--dry-run / --no-mail 走不到这里）
    clear_log()
    # 邮件发出去就算完成；有账号没领到用非 0 退出码提醒（计划任务里能看出来）
    return 0 if s["done"] == len(all_rows) else 1


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)
