# -*- coding: utf-8 -*-
"""WorkBuddy 每日自动签到（多账号）

通过 HTTP API 调用官方签到接口（读取本地登录态，无需打开客户端）。
- 只读登录态文件，不修改任何文件
- 多账号：登录态会汇总到同目录 accounts.json（按账号 uid 归并），
  之后每天对 accounts.json 里的所有账号依次签到
- 自动吸收登录态：auth 目录下每个 *.info 每次运行都会被读入并保存，
  因此「登录一个新账号」后跑一次脚本（或开着 --watch）就完成该账号的登记
- 两种落盘都读：明文（CodeBuddy 的 Tencent-Cloud.coding-copilot.info）和
  桌面端加密（workbuddy-desktop.info，{$wbEncrypted, envelope} 的 AES-256-GCM 信封）。
  加密字段的密钥向本机 WorkBuddy 客户端要（复用切号脚本的实现，同一份逻辑），
  与切号脚本一样要求装了桌面端 + pycryptodome；拿不到密钥时只降级提示，不误判
- 只信「最新的那份」：同一个 uid 可能同时存在明文（可能已被服务端作废）和桌面端
  加密两份会话，按 token 到期时间择新，避免死 token 反复触发「需要重新登录」
- 自动续期：accessToken 快到期时（< 2 天），用 refreshToken 调客户端自己的
  /v2/plugin/auth/token/refresh 换新 token 并写回 accounts.json；
  refreshToken 也会随之轮换，正常每天运行即可长期免登录
- 签到按「腾讯账号」计算：同一账号的多个产品登录态只领一次，按 uid 去重
- 随机延时启动：计划任务触发的时刻固定，脚本内部再随机等待一段时间才真正请求，
  使每天的实际请求时刻都不同，避开整点高峰；同时与 Trae 签到任务错开
- 单次运行限时 25 分钟（计划任务里两个产品错开 30 分钟启动）：预算用完就不再开新账号，
  剩下的留给下午的补签任务，保证两边的日志按时间段能分开、不会互相穿插
- 不打印 token；accounts.json 内含 token，已在 .gitignore 中忽略
- 结果写入仓库根目录 checkin.log（与 Trae 共用一份，每行带 [WorkBuddy] 前缀区分）；
  账号状态（签到/连续/累计/余额/合计）写入同目录 accounts.md，每签完一个账号就刷新一次

用法：
  python checkin_workbuddy.py                 # 正常签到（带随机延时）
  python checkin_workbuddy.py --no-delay      # 立即签到（验证/补签）
  python checkin_workbuddy.py --list          # 查看已捕获账号与本机登录过的账号
  python checkin_workbuddy.py --capture       # 只抓取当前登录态（明文 + 桌面端加密），不签到
  python checkin_workbuddy.py --refresh       # 只续期所有账号的 token（不签到）
  python checkin_workbuddy.py --watch 30      # 监听 30 分钟，自动捕获期间登录的账号
"""
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# 缺依赖时给出明确指引，而不是直接抛一堆栈
try:
    import requests
except ModuleNotFoundError:
    sys.stderr.write(
        "缺少依赖 requests：当前解释器没有安装。\n"
        f"  当前解释器：{sys.executable}\n"
        "请先安装依赖：pip install requests pycryptodome\n"
        "或直接用同目录的 workbuddy.bat 运行：\n"
        "  .\\workbuddy.bat --watch 15\n"
    )
    raise SystemExit(2)

# ---- 配置 ----
# 登录态剩余天数 / 凭证提醒统一走仓库根目录的 cred_common（切换脚本、汇总邮件同一口径），
# 脚本在 workbuddy/ 子目录里跑，sys.path 里没有父目录，这里补一下
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
import cred_common as cred          # noqa: E402  （必须在 sys.path 调整之后导入）

# WorkBuddy 签到 API（Desktop 网关）
API_BASE = "https://copilot.tencent.com/v2/billing/meter"

# 积分余额 API：客户端「账户用量」面板读的同一个接口（注意这个在根路径下，没有 /v2）
BALANCE_URL = "https://copilot.tencent.com/billing/meter/get-user-resource-summary"

# 网关按 UA 识别客户端来源，缺 User-Agent 会直接 403（code 10085 请求不合法）
CLIENT_USER_AGENT = "WorkBuddy/1.0.0"

# 登录态续期 API（客户端自己用的接口，只需 refreshToken，无需 client secret）
REFRESH_URL = "https://copilot.tencent.com/v2/plugin/auth/token/refresh"

# accessToken 剩余有效期低于该值时自动续期（毫秒）
# 定 7 天而不是 2 天：accessToken 只有 28 天、refreshToken 只有 30 天，2 天窗口意味着
# 那两天里计划任务只要没跑成（关机 / 睡眠 / 任务失败），凭证就直接过期，容错约等于 0
REFRESH_AHEAD_MS = 7 * 24 * 3600 * 1000
CRED_WARN_DAYS = REFRESH_AHEAD_MS // (24 * 3600 * 1000)   # 凭证提醒阈值（天）

# 登录态文件目录：%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth
AUTH_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "CodeBuddyExtension" / "Data" / "Public" / "auth"

# WorkBuddy 客户端数据目录（用于识别「登录过但没有可用 token」的账号）
WORKBUDDY_HOME = Path(os.environ.get("USERPROFILE", "")) / ".workbuddy"

BASE_DIR = Path(__file__).parent
LOG_FILE = BASE_DIR.parent / "checkin.log"   # 日志统一放仓库根目录（与 Trae 共用一份）
LOG_TAG = "WorkBuddy"                        # 每行日志的产品前缀，两个产品共用日志时用来区分
STORE_FILE = BASE_DIR / "accounts.json"   # 多账号登录态仓库（含 token，注意保密）
ACCOUNTS_MD = BASE_DIR / "accounts.md"    # 账号状态文档（每次签到后自动更新）

# 随机延时启动区间（秒）：计划任务触发时间不变，脚本内部随机等待 1~15 分钟后再请求，
# 使每天的实际请求时刻都不同，避开整点高峰的限流，并与 Trae 签到任务错开
STARTUP_DELAY_RANGE = (60, 900)

# 本次运行的时间预算（分钟）：计划任务里 WorkBuddy 和 Trae 错开 30 分钟启动，
# 单个产品必须在半小时内跑完，日志才不会互相穿插（排查时按时间段就能分清）
RUN_BUDGET_MINUTES = 25
RUN_DEADLINE = 0.0       # main() 里初始化；0 表示不限时（--list / --watch 等命令）

# --watch 的轮询间隔（秒）
WATCH_INTERVAL = 5

# 多账号之间的随机间隔（秒）：避免多个账号在同一秒连发请求，看起来更像真人操作
ACCOUNT_GAP_RANGE = (5, 15)


def log(msg: str) -> None:
    # 每一行都带产品标签：账号相关的行就是 "[WorkBuddy] [账号名] ..."，
    # 和 Trae 的日志合在根目录同一个 checkin.log 里也能一眼分清是谁的
    tag = f"[{LOG_TAG}]"
    if msg.startswith(tag):
        msg = msg[len(tag):].lstrip()
    if msg and not msg.startswith("="):          # 纯分隔线不加前缀，免得碍眼
        msg = f"{tag} {msg}"
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def now_ms() -> int:
    return int(time.time() * 1000)


def time_left() -> float:
    """本次运行的时间预算还剩多少秒（没设预算时返回无穷大）"""
    return RUN_DEADLINE - time.time() if RUN_DEADLINE else float("inf")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def fmt_ts(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "未知"


def short_uid(uid: str) -> str:
    return (uid or "")[:8]


# ---- 登录态读取 ----

# 桌面端加密字段（at-rest）：
#   新版客户端把 accessToken / refreshToken / nickname 写成
#   {"$wbEncrypted": 1, "envelope": base64({suite, keyId, nonce, authTag, ciphertext})}
# 加解密实现只在 switch_account.py 里维护一份（它切号时必须能重新密封），这里按需复用，
# 避免两份算法跑偏。向客户端要密钥需要临时以纯 Node 模式跑一次 exe，所以延迟到真的
# 遇到加密字段才做，且进程内只做一次。
_ATREST = {"tried": False, "key": None, "error": ""}


def is_encrypted_field(value) -> bool:
    """是不是桌面端的加密字段信封"""
    return (isinstance(value, dict) and value.get("$wbEncrypted") == 1
            and isinstance(value.get("envelope"), str))


def _switch_module():
    """导入切号脚本（它顶部又 import 本模块，以 __main__ 跑时要先登记别名）"""
    sys.modules.setdefault("checkin_workbuddy", sys.modules[__name__])
    import switch_account
    return switch_account


def atrest_key():
    """桌面端字段密钥；拿不到返回 None，原因记在 _ATREST['error']"""
    if _ATREST["tried"]:
        return _ATREST["key"]
    _ATREST["tried"] = True
    try:
        _ATREST["key"], _kid = _switch_module().get_atrest_key()
    except Exception as exc:
        _ATREST["error"] = f"{type(exc).__name__}: {exc}"
        _ATREST["key"] = None
    return _ATREST["key"]


def field_text(value) -> tuple:
    """把「明文 str / 加密信封」统一解成 (明文, 失败原因)"""
    if isinstance(value, str) and value.strip():
        return value.strip(), None
    if is_encrypted_field(value):
        key = atrest_key()
        if key is None:
            return "", f"加密字段取不到密钥（{_ATREST['error'] or '未知'}）"
        try:
            return _switch_module().open_field(value, key), None
        except Exception as exc:
            return "", f"加密字段解密失败（{type(exc).__name__}）"
    return "", "字段为空"


def extract_token(session: dict) -> tuple:
    """从登录态中取出可用的 accessToken 明文。

    新版客户端把 auth.accessToken 从明文字符串改成了加密结构 dict
    （{'$wbEncrypted': 1, 'envelope': ...}）：这里向客户端要一次字段密钥再解开，
    只有真的拿不到密钥才算失败。"""
    auth = session.get("auth") or {}
    tok = auth.get("accessToken")
    if isinstance(tok, str) and tok.strip():
        return tok.strip(), None
    if isinstance(tok, dict):
        # 兜底：若加密结构里仍带明文字段则优先使用
        for k in ("token", "accessToken", "plaintext", "value"):
            v = tok.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip(), None
        text, err = field_text(tok)
        return (text, None) if text else (None, err)
    return None, "登录态中没有 accessToken，请重新登录"



def scan_sessions() -> tuple:
    """扫描 auth 目录下所有 *.info 登录态。

    返回 (usable, unavailable)：
      usable      —— 带明文 token 的账号记录列表
      unavailable —— 读不到明文 token 的登录态（uid 可能为空）
    """
    usable, unavailable = [], []
    if not AUTH_DIR.is_dir():
        return usable, unavailable

    for path in sorted(AUTH_DIR.glob("*.info")):
        name = path.stem
        session = read_json(path)
        if not isinstance(session, dict):
            unavailable.append({"name": name, "uid": "", "nickname": "", "error": "登录态文件无法解析"})
            continue
        account = session.get("account") or {}
        auth = session.get("auth") or {}
        uid = account.get("uid") or ""
        token, err = extract_token(session)
        # refreshToken 同样可能是加密信封（桌面端两份都加了），单独解一次
        refresh, _rerr = field_text(auth.get("refreshToken"))
        # 昵称在桌面端也是加密字段，解不开就留空，由 merge 沿用仓库里的旧昵称
        nick, _nerr = field_text(account.get("nickname"))

        entry = {
            "name": name,
            "uid": uid,
            "nickname": nick,
            "domain": auth.get("domain") or "",
            "token": token,
            "refreshToken": refresh,
            "expiresAt": auth.get("expiresAt") or 0,
            "refreshExpiresAt": auth.get("refreshExpiresAt") or 0,
            "source": str(path),
            "sourceMtime": path.stat().st_mtime if path.exists() else 0,
            "encrypted": is_encrypted_field(auth.get("accessToken")),
        }
        if err:
            entry["error"] = err
            unavailable.append(entry)
        else:
            usable.append(entry)
    return usable, unavailable


def current_login() -> dict:
    """客户端当前登录的账号（按登录态文件最后写入时间取最新的一份）。

    为什么需要它：--capture 只能读到「客户端此刻停留的那个账号」的 token。
    登录另一个账号会就地覆盖同一批文件，所以「登录过」≠「已被捕获」。
    拿它和 needLogin 的账号列表对比，就能判断用户刚登录的账号是否已经被覆盖掉。
    """
    if not AUTH_DIR.is_dir():
        return None
    best = None
    for path in sorted(AUTH_DIR.glob("*.info")):
        session = read_json(path)
        if not isinstance(session, dict):
            continue
        account = session.get("account") or {}
        auth = session.get("auth") or {}
        uid = account.get("uid")
        if not uid:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if best is not None and mtime <= best["mtime"]:
            continue
        nick, _nerr = field_text(account.get("nickname"))
        token, _terr = extract_token(session)
        best = {
            "uid": uid,
            "nickname": nick,
            "expiresAt": auth.get("expiresAt") or 0,
            "path": path,
            "mtime": mtime,
            # 这份登录态是不是加密落盘、脚本有没有能力读出 token：
            # 「需重新登录」的提示要据此区分「登录没提交」和「读不出加密凭证」
            "encrypted": is_encrypted_field(auth.get("accessToken")),
            "readable": bool(token),
        }
    return best


# ---- 多账号仓库 ----

def load_store() -> dict:
    data = read_json(STORE_FILE) if STORE_FILE.exists() else None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("accounts"), dict):
        data = {"version": 1, "accounts": {}}
    return data


def save_store(store: dict) -> None:
    store["version"] = 1
    tmp = STORE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STORE_FILE)


def status_row(rec: dict) -> tuple:
    """返回 (今日是否签到, 连续天数, 累计积分)；只认今天的数据，过期显示为空"""
    st = rec.get("lastStatus") or {}
    if st.get("date") != datetime.now().strftime("%Y-%m-%d"):
        return False, None, None
    return bool(st.get("checked_in")), st.get("streak_days") or 0, st.get("total_credits") or 0


def fmt_credits(value) -> str:
    """积分数字：整数不带小数，其余保留两位（余额是浮点，累计签到是整数）"""
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{v:.0f}" if abs(v - round(v)) < 0.005 else f"{v:.2f}"


def balance_stale(rec: dict):
    """余额读数是不是今天读的：返回 None 表示今日读数，否则返回要展示的日期标记。

    余额只在读到的那一刻有效。今天读取失败的账号会一直沿用上次的值，
    不加标记就会被当成「今日余额」——和「读取成功」的账号混在一起看不出问题。"""
    bal = rec.get("balance") or {}
    if bal.get("left") is None:
        return None
    ts = bal.get("updatedAt")
    if not ts:
        return "历史读数"
    try:
        day = datetime.fromtimestamp(int(ts) / 1000)
    except (TypeError, ValueError, OSError):
        return "历史读数"
    if day.strftime("%Y-%m-%d") == datetime.now().strftime("%Y-%m-%d"):
        return None
    return f"{day:%m-%d} 读数"


def balance_cell(rec: dict) -> str:
    """余额列：剩余 / 总额；非今日读数会带上日期标记，没读到过显示 —"""
    bal = rec.get("balance") or {}
    left, total = bal.get("left"), bal.get("total")
    if left is None:
        return "—"
    text = fmt_credits(left) if not total else f"{fmt_credits(left)} / {fmt_credits(total)}"
    stale = balance_stale(rec)
    return f"{text}（{stale}）" if stale else text


def fetch_balance(rec: dict):
    """读取账号当前的积分余额（客户端「账户用量」同款接口）。

    返回 {left, total, used, plan, is_paid, updatedAt}；失败返回 None。
    left 就是客户端里显示的「剩余积分」，total 是各积分包额度之和。"""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {rec['token']}",
        "Content-Type": "application/json",
        "X-User-Id": rec.get("uid", ""),
        "X-Domain": rec.get("domain", ""),
        "User-Agent": CLIENT_USER_AGENT,
    }
    name = f"[{account_label(rec)} {short_uid(rec.get('uid', ''))}]"
    try:
        r = requests.post(BALANCE_URL, headers=headers, json={}, timeout=30)
    except Exception as e:
        log(f"{name} 查询积分余额失败：{type(e).__name__}")
        return None

    # 鉴权层被拒（网关直接回 HTML 401/403）必须报状态码：只报 JSONDecodeError
    # 会让「登录态被撤销」看起来像接口故障，排查时找不到北
    if r.status_code in (401, 403):
        log(f"{name} 查询积分余额失败：HTTP {r.status_code}（鉴权失败，登录态可能已失效）")
        return None

    try:
        payload = r.json()
    except ValueError:
        snippet = " ".join((r.text or "").split())[:60]
        log(f"{name} 查询积分余额失败：HTTP {r.status_code}"
            + (f"，返回非 JSON：{snippet}" if snippet else "，返回空响应"))
        return None

    if payload.get("code") != 0:
        log(f"{name} 查询积分余额失败："
            f"{payload.get('msg') or payload.get('error_msg') or '未知错误'}")
        return None

    data = payload.get("data") or {}
    packages = data.get("Packages") or []
    try:
        total = sum(float(p.get("CycleTotalCapacity") or 0) for p in packages)
        used = sum(float(p.get("CycleUsedCapacity") or 0) for p in packages)
    except (TypeError, ValueError):
        total = used = 0.0
    left = data.get("TotalCredits")
    try:
        left = float(left)
    except (TypeError, ValueError):
        left = max(total - used, 0.0)

    return {
        "left": round(left, 2),
        "total": round(total, 2),
        "used": round(used, 2),
        "plan": data.get("SubscriptionPackageName") or "",
        "is_paid": bool(data.get("IsPaidUser")),
        "updatedAt": now_ms(),
    }


# 签到积分入账有延迟：余额没到账时隔几秒重读（秒）
CREDIT_RETRY_WAITS = (5, 10, 20, 30)


def await_credit(rec: dict, pre, post, awarded: int):
    """签到后余额没涨（服务端入账延迟）时隔几秒重读，直到看到新增积分或重试用完。

    实测：签到成功 +100 后立刻读 TotalCredits，偶尔仍返回签到前的值，
    过几分钟才更新。直接把这个旧值当成「今日余额」会让邮件里的增减变成 0。"""
    if not (pre and post and awarded and awarded > 0):
        return post
    name = f"[{account_label(rec)} {short_uid(rec.get('uid', ''))}]"
    expected = float(pre["left"]) + float(awarded) - 0.005
    best = post
    for wait in CREDIT_RETRY_WAITS:
        if float(best["left"]) >= expected:
            return best
        log(f"{name} 余额暂未入账（读到 {fmt_credits(best['left'])}，"
            f"签到前 {fmt_credits(pre['left'])} + {fmt_credits(awarded)}），{wait}s 后重读")
        time.sleep(wait)
        again = fetch_balance(rec)
        if again and float(again["left"]) > float(best["left"]):
            best = again
    if float(best["left"]) < expected:
        log(f"{name} 重读后余额仍未到账：{fmt_credits(best['left'])}"
            f"（应为 {fmt_credits(expected)}），邮件里会标注「待入账」")
    return best


def record_balance_day(rec: dict, pre, post, info) -> None:
    """把今天的「签到前 / 签到后」余额写进账号记录，供汇总邮件直接使用。

    pre 是签到请求发出前读到的余额（= 昨天的余额），post 是签到完成后读到的余额；
    今天已经签到过、本轮没有新领积分时，沿用今天早些时候记录的 pre，
    否则会把签到后的读数当成签到前，增减就变成 0 了。"""
    today = datetime.now().strftime("%Y-%m-%d")
    info = info or {}
    awarded = int(info.get("awarded") or 0)
    credit = info.get("today_credit")
    day = rec.get("balanceDay") if isinstance(rec.get("balanceDay"), dict) else {}
    same_day = day.get("date") == today

    pre_left, pre_est = (float(pre["left"]) if pre else None), False
    if awarded <= 0:
        if same_day and day.get("pre") is not None:
            # 今天早些时候已经签到过：沿用当时记录的签到前余额，别把签到后的读数当成签到前
            pre_left, pre_est = day.get("pre"), bool(day.get("pre_est"))
        elif credit and pre_left is not None:
            # 今天在本次运行之前就签过了，签到前的读数已经取不到：按「当前余额 - 今日签到积分」倒推
            pre_left, pre_est = round(pre_left - float(credit), 2), True
    if pre_left is None and post and credit:
        # 没读到签到前余额（请求失败）：用签到后余额 - 今日签到积分倒推，标记为推算值
        pre_left, pre_est = round(float(post["left"]) - float(credit), 2), True

    post_left = float(post["left"]) if post else (day.get("post") if same_day else None)
    pending = bool(post and pre_left is not None and awarded > 0
                   and float(post["left"]) < float(pre_left) + awarded - 0.005)
    rec["balanceDay"] = {
        "date": today,
        "pre": round(pre_left, 2) if pre_left is not None else None,
        "pre_est": pre_est,
        "post": round(float(post_left), 2) if post_left is not None else None,
        "awarded": awarded,
        "credit": int(credit or 0),
        "pending": pending,
        "updatedAt": now_ms(),
    }


def cred_alert(rec: dict) -> tuple:
    """凭证健康度：(级别, 文案)。0=正常 1=即将到期 2=需重新登录

    提醒的意义：accessToken 只有 28 天、refreshToken 只有 30 天，一旦过期或被服务端
    作废，脚本自己换不回来，只能人工在客户端登录一次。所以要提前说，而不是等接口 401。
    判断口径统一在 cred_common：与汇总邮件、切换脚本的「剩余」列同一个数据源和阈值。
    """
    return cred.cred_alert(rec, "wb")


def cred_alerts(store: dict) -> list:
    """返回 [(账号名, 级别, 文案)]，需人工处理的排前面"""
    return cred.cred_alerts((store.get("accounts") or {}).values(), "wb",
                            label=account_label)


def cred_left_text(rec: dict) -> str:
    """账号剩余有效期文案（accounts.md 的「登录剩余」列）：29 天 / 5 小时 / 已过期 / 需重新登录"""
    if rec.get("needLogin"):
        return "需重新登录"
    return cred.cred_remaining_text(rec)


def render_accounts_md(store: dict) -> None:
    """生成 accounts.md：账号 / uid / 今日是否签到 / 连续天数 / 签到累计积分 / 剩余积分 / 登录剩余 + 合计"""
    accounts = sorted(store.get("accounts", {}).values(), key=account_label)
    lines = [
        "# WorkBuddy 账号签到状态",
        "",
        f"最后更新：{datetime.now():%Y-%m-%d %H:%M}",
        "",
        "| 账号 | uid | 今日签到 | 连续签到 | 签到累计积分 | 积分余额（剩余/总额） | 登录剩余 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    total, done, left_sum = 0, 0, 0.0
    fresh, stale_names = 0, []
    for rec in accounts:
        checked, streak, credits = status_row(rec)
        if checked:
            done += 1
        if credits is not None:
            total += credits
        bal = rec.get("balance") or {}
        if bal.get("left") is not None:
            left_sum += float(bal["left"])
            # 合计里混着旧读数：要单独点出来，否则「余额合计」会被当真
            if balance_stale(rec) is None:
                fresh += 1
            else:
                stale_names.append(rec.get("nickname") or short_uid(rec.get("uid", "")))
        lines.append(
            "| {name} | `{uid}` | {checked} | {streak} | {credits} | {balance} | {credleft} |".format(
                name=rec.get("nickname") or short_uid(rec.get("uid", "")),
                uid=rec.get("uid", ""),
                checked="✅" if checked else "—",
                streak=f"{streak} 天" if streak else "—",
                credits=credits if credits is not None else "—",
                balance=balance_cell(rec),
                credleft=cred_left_text(rec),
            )
        )
    lines.append("")
    lines.append(f"今日已签到 **{done}/{len(accounts)}** 个账号，签到累计 **{total}** 积分。")
    summary = (f"账号积分余额合计 **{fmt_credits(left_sum)}**"
               f"（今日读数 {fresh}/{len(accounts)} 个账号")
    if stale_names:
        summary += f"；{'、'.join(stale_names)} 今日未读到余额，沿用上次读数"
    summary += "）。"
    lines.append(summary)
    if stale_names:
        lines.append("")
        lines.append(f"> 余额列带「（… 读数）」标记的账号表示今日未读到余额，显示的是上次成功读数，"
                     f"不代表当前余额：{'、'.join(stale_names)}。")
    lines.append("")
    # 凭证提醒：到期/作废后脚本无法自愈，必须人工在客户端登录一次，所以要写在文档里
    alerts = cred_alerts(store)
    if lines and lines[-1] != "":
        lines.append("")
    lines.append("## 凭证提醒")
    lines.append("")
    if alerts:
        for name, level, msg in alerts:
            tag = "必须处理" if level >= 2 else "建议处理"
            body = f"[{tag}] {name}：{msg}"
            lines.append(f"- **{body}**" if level >= 2 else f"- {body}")
    else:
        # 「凭证正常」也要给个具体数字，口径同「登录剩余」列（续期凭证到期），
        # 这样文档里的天数与邮件里的天数永远对得上
        soonest = [d for d in (cred.cred_days_left(r) for r in accounts) if d is not None]
        if soonest:
            lines.append(f"全部账号凭证正常，最近到期的一个还有 {cred.cred_days_text(min(soonest))}。")
        else:
            lines.append("全部账号凭证正常。")
    lines.append("")
    tmp = ACCOUNTS_MD.parent / "accounts.md.tmp"
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, ACCOUNTS_MD)


def merge_into_store(store: dict, entries: list) -> list:
    """把扫描到的登录态并入仓库，返回实际新增/更新的账号记录列表。

    同一账号只保留「过期时间更晚」的 token；客户端刷新 token 时（凭证变化）
    也会跟着更新。同一 uid 可能被多个登录态文件命中（明文 + 桌面端加密），
    最终只算一条，否则日志里会出现同一个账号名两次。"""
    updated, accounts = {}, store["accounts"]
    for e in entries:
        uid, token = e.get("uid"), e.get("token")
        if not uid or not token:
            continue
        old = accounts.get(uid) or {}
        new_exp = e.get("expiresAt") or 0
        old_exp = old.get("expiresAt") or 0
        new_m = e.get("sourceMtime") or 0
        old_m = old.get("sourceMtime") or 0

        # 以「过期时间更晚」的那份为准；token 和 refreshToken 必须成对使用，
        # 否则可能把自动续期拿到的新凭证覆盖成文件里的旧凭证。
        # 同一账号经常同时存在两份会话：明文（Tencent-Cloud.coding-copilot.info，
        # 可能早被服务端作废）和桌面端加密（workbuddy-desktop.info）。登录有效期固定
        # 28 天，所以到期时间就是「哪次登录更新」的可靠信号；到期时间相同时再比文件
        # 写入时间，避免用旧文件覆盖刚登录进来的新凭证。
        use_new = (not old.get("token") or new_exp > old_exp
                   or (new_exp == old_exp and new_m >= old_m))
        if use_new:
            token_v = token
            rt_v = e.get("refreshToken") or ""
            exp_v = new_exp or old_exp
            rexp_v = e.get("refreshExpiresAt") or 0
            src_v = e.get("source") or old.get("source") or ""
            nick_v = e.get("nickname") or old.get("nickname") or ""
            dom_v = e.get("domain") or old.get("domain") or ""
        else:
            # 保留仓库里的旧凭证时，昵称和域也必须跟着旧凭证走：
            # 明文文件和桌面端文件的 domain 不同（codebuddy.cn / workbuddy.cn），
            # 混着用会让 X-Domain 与 token 对不上，接口直接 401
            token_v = old.get("token")
            rt_v = old.get("refreshToken") or ""
            exp_v = old_exp
            rexp_v = old.get("refreshExpiresAt") or 0
            src_v = old.get("source") or e.get("source") or ""
            nick_v = old.get("nickname") or e.get("nickname") or ""
            dom_v = old.get("domain") or e.get("domain") or ""

        record = {
            "uid": uid,
            "nickname": nick_v,
            "token": token_v,
            "refreshToken": rt_v,
            "domain": dom_v,
            "expiresAt": exp_v,
            "refreshExpiresAt": rexp_v,
            "source": src_v,
            "sourceMtime": new_m if use_new else old_m,
            "updatedAt": now_ms(),
        }
        # 文件里没有续期凭证、token 也没变时，保留仓库里已有的凭证
        if not record["refreshToken"] and old.get("token") == record["token"]:
            record["refreshToken"] = old.get("refreshToken") or ""
            record["refreshExpiresAt"] = record["refreshExpiresAt"] or old.get("refreshExpiresAt") or 0
        if old.get("refreshedAt") and old.get("token") == record["token"]:
            record["refreshedAt"] = old["refreshedAt"]
        # 签到历史/余额读数属于「账号」而不是「这份 token」：客户端刷新 token
        # （每天都会发生）时不能把它们抹掉，否则 accounts.md 会凭空变成未签到。
        for key in ("lastStatus", "balance", "balanceDay"):
            if old.get(key):
                record[key] = old[key]
        # token 没变就不是「新登录」，此时必须保住 needLogin：
        # 被作废的旧凭证若被重新写回登录态文件（例如切号脚本回写），
        # 直接覆盖会让它又显示成「可用」，下次运行再撞 401。
        if old.get("token") == record["token"]:
            for key in ("needLogin", "needLoginAt", "needLoginReason"):
                if old.get(key):
                    record[key] = old[key]
        same = all(old.get(k) == record[k] for k in
                   ("token", "refreshToken", "domain", "expiresAt", "nickname"))
        if same:
            continue
        accounts[uid] = record
        updated[uid] = record
    if updated:
        store["updatedAt"] = now_ms()
    return list(updated.values())


def known_accounts() -> dict:
    """本机「登录过」的账号（uid -> 昵称），用于提示哪些账号还没捕获到 token。

    只看客户端留下的账号痕迹，不含 token：
      local_storage/wb_entry_*.info  客户端账号列表
      connectors/<uid>/              每个账号一份主密钥目录
      storage/user-<uid>-personal/   每个账号的存储目录
      storage/skeleton/account-snapshot.json  当前账号昵称
    """
    known = {}

    for path in (WORKBUDDY_HOME / "local_storage").glob("wb_entry_*.info"):
        data = read_json(path)
        if not isinstance(data, list):
            continue
        for item in data:
            key = item.get("key") if isinstance(item, dict) else None
            if not isinstance(key, str):
                continue
            uid = key.split("|")[0]
            if len(uid) == 36:
                known.setdefault(uid, "")

    for parent, prefix in ((WORKBUDDY_HOME / "connectors", ""),
                           (WORKBUDDY_HOME / "storage", "user-"),
                           (WORKBUDDY_HOME / "security", "")):
        if not parent.is_dir():
            continue
        for p in parent.iterdir():
            if not p.is_dir():
                continue
            uid = p.name[len(prefix):] if prefix and p.name.startswith(prefix) else p.name
            if len(uid) == 36:
                known.setdefault(uid, "")

    snap = read_json(WORKBUDDY_HOME / "storage" / "skeleton" / "account-snapshot.json")
    if isinstance(snap, dict):
        primary = snap.get("primary") or {}
        uid = primary.get("uid") or ""
        if uid:
            known[uid] = primary.get("nickname") or known.get(uid, "")
    return known


def account_label(rec: dict) -> str:
    return rec.get("nickname") or (rec.get("source") and Path(rec["source"]).stem) or short_uid(rec.get("uid", ""))


# ---- 自动续期 ----

def refresh_account(rec: dict) -> tuple:
    """用 refreshToken 换新 token，成功后就地更新 rec（不落盘）。

    返回 (ok, err)。接口是客户端自己用的那个，只需 refreshToken + X-Domain。
    注意：服务端会轮换 refreshToken，成功后必须立即保存。"""
    rt = rec.get("refreshToken") or ""
    if not rt:
        return False, "没有 refreshToken"

    headers = {
        "X-Refresh-Token": rt,
        "X-Auth-Refresh-Source": "plugin",
        "X-Domain": rec.get("domain") or "",
        "Content-Type": "application/json",
    }
    try:
        r = requests.post(REFRESH_URL, headers=headers, json={}, timeout=30)
    except Exception as e:
        return False, f"请求异常 {type(e).__name__}"

    try:
        body = r.json()
    except ValueError:
        body = None

    code = str(body.get("code") or "") if isinstance(body, dict) else ""
    if r.status_code != 200 or (code and code != "0"):
        detail = ""
        if isinstance(body, dict):
            detail = body.get("msg") or body.get("error_msg") or body.get("error") or ""
        if not detail:
            detail = " ".join((r.text or "").split())[:60]
        # 服务端已作废该会话（Keycloak invalid_grant）：续期换不回来，只能重新登录。
        # 文案固定成「续期凭证已失效…需要重新登录」，send_mail 的失败归因据此归类
        if code == "12153" or "invalid_grant" in detail or "revoked" in detail.lower():
            return False, f"续期凭证已失效（{code or r.status_code}）：{detail}，需要重新登录"
        return False, f"HTTP {r.status_code}" + (f"：{detail}" if detail else "")

    payload = body
    if not isinstance(payload, dict):
        return False, "返回非 JSON"

    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    if not isinstance(data, dict) or not data.get("accessToken"):
        return False, "返回结构中没有 accessToken"

    now = now_ms()
    expires_at = data.get("expiresAt") or (now + int(data.get("expiresIn") or 0) * 1000)
    if data.get("refreshExpiresAt"):
        refresh_expires_at = data["refreshExpiresAt"]
    elif data.get("refreshExpiresIn"):
        refresh_expires_at = now + int(data["refreshExpiresIn"]) * 1000
    else:
        refresh_expires_at = rec.get("refreshExpiresAt") or 0

    rec["token"] = data["accessToken"]
    if data.get("refreshToken"):
        rec["refreshToken"] = data["refreshToken"]
    rec["expiresAt"] = expires_at
    rec["refreshExpiresAt"] = refresh_expires_at
    rec["refreshedAt"] = now
    rec["updatedAt"] = now
    return True, None


def ensure_fresh(store: dict, rec: dict, force: bool = False) -> bool:
    """token 快过期（或 force）时自动续期，返回是否持有可用 token。

    已被服务端撤销的账号（needLogin）每轮仍试一次续期：万一凭证恢复了就自动复活，
    续期仍失败则返回 False，由调用方跳过签到，不再拿死 token 去撞接口。"""
    exp = rec.get("expiresAt") or 0
    if rec.get("needLogin") and not force:
        force = True        # 上次已判定需要重新登录：先试续期，别按「token 未到期」直接放行
    if not force and exp and exp - now_ms() > REFRESH_AHEAD_MS:
        return True
    if not rec.get("refreshToken"):
        return bool(exp and exp > now_ms())

    name = f"{account_label(rec)} {short_uid(rec.get('uid', ''))}"
    ok, err = refresh_account(rec)
    if ok:
        rec.pop("needLogin", None)
        rec.pop("needLoginAt", None)
        rec.pop("needLoginReason", None)
        save_store(store)   # 服务端已轮换 refreshToken，必须立即落盘
        log(f"[{name}] 已自动续期，新 token 到期 {fmt_ts(rec['expiresAt'])}")
        return True
    if "需要重新登录" in (err or ""):
        # 续期凭证已被作废：现有 accessToken 必然同样被网关拒绝，重试没有意义
        rec["needLogin"] = True
        rec["needLoginAt"] = now_ms()
        rec["needLoginReason"] = err
        save_store(store)
        log(f"[{name}] {err}（现有 token 亦已失效，本轮跳过签到；重新登录后运行 --capture 即可恢复）")
        return False
    log(f"[{name}] 自动续期失败：{err}（先用现有 token 尝试签到）")
    return bool(exp and exp > now_ms())


# ---- 签到 ----

def api(path: str, rec: dict) -> dict:
    headers = {
        "Authorization": f"Bearer {rec['token']}",
        "X-User-Id": rec["uid"],
        "X-Domain": rec.get("domain", ""),
        "Content-Type": "application/json",
    }
    r = requests.post(f"{API_BASE}/{path}", headers=headers, json={}, timeout=30)
    try:
        return r.json()
    except ValueError:
        # 未登录/无权限时网关可能直接返回 HTML 或空响应
        snippet = " ".join((r.text or "").split())[:80]
        raise RuntimeError(f"HTTP {r.status_code}"
                           + (f"，返回非 JSON：{snippet}" if snippet else "，返回空响应"))


def status_snapshot(data: dict) -> dict:
    """把接口返回的签到状态整理成要存进 accounts.json / accounts.md 的字段"""
    return {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "checked_in": bool(data.get("today_checked_in")),
        "streak_days": int(data.get("streak_days") or 0),
        "total_credits": int(data.get("total_credits") or 0),
        "today_credit": int(data.get("today_credit") or 0),
        "awarded": 0,
        "updatedAt": now_ms(),
    }


def checkin_api(rec: dict) -> tuple:
    """HTTP API 签到，返回 (是否成功, 状态信息)"""
    name = f"{account_label(rec)} {short_uid(rec.get('uid', ''))}"
    expires_at = rec.get("expiresAt") or 0
    if expires_at and expires_at / 1000 < time.time():
        log(f"[{name}] accessToken 已于 {fmt_ts(expires_at)} 过期，"
            f"请在对应客户端/IDE 登录该账号以刷新登录态")
        return False, None

    # 先查签到活动状态：今日已领取就不再发领取请求
    data = {}
    try:
        status = api("checkin-activity-status", rec)
        if status.get("code") == 0:
            data = status.get("data") or {}
    except Exception as e:
        log(f"[{name}] 查询签到状态失败（继续尝试领取）：{e}")

    if data.get("today_checked_in"):
        extra = []
        if data.get("streak_days"):
            extra.append(f"连续 {data['streak_days']} 天")
        if data.get("total_credits"):
            extra.append(f"累计 {data['total_credits']} 积分")
        log(f"[{name}] (API) 今日已签到" + (f"（{'，'.join(extra)}）" if extra else ""))
        info = status_snapshot(data)
        info["awarded"] = 0          # 本轮没有新领到积分（不是本次签到涨的）
        return True, info

    awarded = 0
    try:
        claim = api("daily-checkin", rec)
    except Exception as e:
        log(f"[{name}] 领取积分失败：{e}")
        return False, status_snapshot(data) if data else None

    if claim.get("code") == 0:
        credit = (claim.get("data") or {}).get("credit")
        awarded = int(credit or 0)
        log(f"[{name}] (API) 签到成功，获得积分：{credit if credit is not None else '?'}")
    elif claim.get("code") == 10001:  # 今天已签到，请明天再来
        log(f"[{name}] (API) 今日已签到")
    else:
        log(f"[{name}] (API) 签到失败：{claim.get('msg')}")
        return False, status_snapshot(data) if data else None

    # 领取后重新查一次，拿到最新的连续天数 / 累计积分
    try:
        fresh = api("checkin-activity-status", rec)
        if fresh.get("code") == 0:
            data = fresh.get("data") or data
    except Exception:
        pass

    info = status_snapshot(data)
    if claim.get("code") == 0 and not info["checked_in"]:
        # 查询失败时的兜底：按刚领到的积分推算
        credit = int((claim.get("data") or {}).get("credit") or 0)
        info["checked_in"] = True
        info["today_credit"] = info["today_credit"] or credit
        info["streak_days"] = info["streak_days"] + 1 if info["streak_days"] else 1
        info["total_credits"] += info["today_credit"]
    info["awarded"] = awarded      # 本轮实际领到的积分（用于校验余额是否入账）
    return True, info


# ---- 命令 ----

def do_capture(reason: str = "") -> tuple:
    """扫描运行时的登录态并入仓库，返回 (store, 新增/更新列表, 不可用列表)"""
    usable, unavailable = scan_sessions()
    store = load_store()
    updated = merge_into_store(store, usable)
    if updated:
        save_store(store)
        render_accounts_md(store)
        names = "、".join(account_label(r) for r in updated)
        log(f"[WorkBuddy] 已保存 {len(updated)} 个账号的登录态：{names}{reason}")
        enc = [e for e in usable if e.get("encrypted")]
        if enc:
            log(f"[WorkBuddy] 其中 {len(enc)} 份来自桌面端加密登录态，已用客户端字段密钥解开")
    elif reason:
        log(f"[WorkBuddy] 登录态无变化{reason}")
    return store, updated, unavailable


def print_overview(store: dict, unavailable: list) -> None:
    """打印仓库 + 本机登录过但无 token 的账号"""
    accounts = store.get("accounts") or {}
    known = known_accounts()

    log(f"[WorkBuddy] 已捕获账号（accounts.json，共 {len(accounts)} 个）：")
    if not accounts:
        log("  （空）")
    for rec in sorted(accounts.values(), key=lambda r: account_label(r)):
        # needLogin：续期凭证已被服务端撤销，--list 里别再显示成「可用」，否则看不出要重新登录
        if rec.get("needLogin"):
            state = "需重新登录"
        elif (rec.get("expiresAt") or 0) and rec["expiresAt"] / 1000 < time.time():
            state = "已过期"
        else:
            left = cred.cred_days_left(rec)
            # 快到期时把剩余天数写进状态列（口径同 accounts.md / 邮件），扫一眼就知道该处理哪个
            state = (f"可用（剩 {cred.cred_days_text(left)}）"
                     if left is not None and left <= CRED_WARN_DAYS else "可用")
        nick = rec.get("nickname") or "未命名"
        log(f"  - {nick}  uid={short_uid(rec.get('uid'))}…  状态={state}  "
            f"token 到期={fmt_ts(rec.get('expiresAt'))}  "
            f"续期凭证到期={fmt_ts(rec.get('refreshExpiresAt'))}  "
            f"来源={Path(rec.get('source', '')).stem or '—'}")

    missing = [uid for uid in known if uid not in accounts]
    if missing:
        log(f"[WorkBuddy] 本机登录过但还没有可用 token 的账号（{len(missing)} 个）：")
        for uid in missing:
            nick = known.get(uid) or "未命名"
            log(f"  - {nick}  uid={short_uid(uid)}…")
        log("[WorkBuddy] 这些账号的登录态被新版客户端加密了，脚本无法解密。"
            "请用 CodeBuddy 命令行登录这些账号一次（终端运行 codebuddy，输入 /login 切换账号），"
            "然后运行 --capture（或提前开着 --watch），即可登记进 accounts.json。")

    for entry in unavailable:
        rec = accounts.get(entry.get("uid") or "")
        if rec and not rec.get("needLogin"):
            continue  # 同账号已有可用 token，无需提示
        name = entry.get("name") or "?"
        log(f"[WorkBuddy] 提示：[{name}] {entry.get('error')}"
            + (f"（uid={short_uid(entry['uid'])}…）" if entry.get("uid") else ""))

    cur = current_login()
    cur_name = ""
    if cur:
        cur_name = (cur["nickname"] or (accounts.get(cur["uid"]) or {}).get("nickname")
                    or f"{short_uid(cur['uid'])}…")
        log(f"[WorkBuddy] 客户端当前登录：{cur_name}"
            f"（uid={short_uid(cur['uid'])}…，登录态到期 {fmt_ts(cur['expiresAt'])}）")

    # 登录过 ≠ 已被捕获：明文会话只能读到客户端此刻停留的那个账号，登录别人会就地覆盖；
    # 桌面端的加密会话虽然按账号各存一份，但也要能取到字段密钥才读得出来
    stuck = [rec for rec in accounts.values() if rec.get("needLogin")]
    if stuck:
        names = "、".join(account_label(rec) for rec in stuck)
        if cur and any(rec.get("uid") == cur["uid"] for rec in stuck):
            if cur.get("encrypted") and not cur.get("readable"):
                log(f"[WorkBuddy] {names} 需重新登录：客户端最近一次登录写的是加密登录态"
                    f"（{cur['path'].name}），脚本取不到字段密钥、读不出 token。")
                log(f"[WorkBuddy] 取密钥失败原因：{_ATREST['error'] or '未知'}。"
                    "装上 WorkBuddy 桌面端并 pip install pycryptodome 后可自动解密。")
            else:
                log(f"[WorkBuddy] {names} 需重新登录，且客户端当前登录的就是它——"
                    f"文件里仍是那份已被作废的凭证，说明登录还没提交完成。")
                log("[WorkBuddy] 请完成登录后立刻运行 workbuddy.bat --capture "
                    "（或提前开着 workbuddy.bat --watch 20）。")
        else:
            log(f"[WorkBuddy] {names} 需重新登录，但它不是客户端当前登录的账号"
                f"（当前为 {cur_name or '未知'}）：该账号的登录态文件已被覆盖，"
                f"本机已没有可导入的新凭证。")
            log("[WorkBuddy] 请按这个顺序重新登录，否则新 token 会被下一次登录覆盖：")
            log("[WorkBuddy]   1) 先开着监听：workbuddy.bat --watch 20")
            log("[WorkBuddy]   2) 在客户端登录该账号（终端 codebuddy → /login 也可）")
            log("[WorkBuddy]   3) 日志出现「捕获到新账号」即已入库，可关监听、再切回原账号")

    alerts = cred_alerts(store)
    if alerts:
        log(f"[WorkBuddy] 凭证提醒（{len(alerts)} 个账号，到期后被作废脚本无法自愈）：")
        for name, level, msg in alerts:
            log(f"  - [{'必须处理' if level >= 2 else '建议处理'}] {name}：{msg}")


def watch(minutes: float) -> int:
    """监听登录态目录，自动捕获期间新登录的账号（明文登录态才会被捕获）"""
    log("=" * 50)
    log(f"[WorkBuddy] 监听登录态目录 {minutes:g} 分钟（每 {WATCH_INTERVAL}s 检查一次，Ctrl+C 结束）")
    log("=" * 50)

    store, _, _ = do_capture()
    seen = set(store["accounts"])
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        time.sleep(WATCH_INTERVAL)
        store, updated, _ = do_capture()
        for rec in updated:
            if rec["uid"] not in seen:
                seen.add(rec["uid"])
                log(f"[WorkBuddy] 捕获到新账号：{account_label(rec)}（已捕获 {len(store['accounts'])} 个）")
    log(f"[WorkBuddy] 监听结束，当前已捕获 {len(store['accounts'])} 个账号")
    return 0


def startup_delay() -> None:
    """随机延时启动：等随机一段时间后再请求，避开整点高峰（命令行加 --no-delay 可跳过）"""
    if "--no-delay" in sys.argv:
        log("[WorkBuddy] 检测到 --no-delay，跳过随机延时启动")
        return
    delay = random.uniform(*STARTUP_DELAY_RANGE)
    # 别把预算全花在等待上，否则签到本身没时间跑
    if RUN_DEADLINE:
        delay = min(delay, max(time_left() * 0.5, 60))
    eta = datetime.now() + timedelta(seconds=delay)
    log(f"[WorkBuddy] 随机延时启动 {int(delay) // 60} 分 {int(delay) % 60:02d} 秒"
        f"（{delay:.0f}s），预计 {eta:%H:%M:%S} 开始领取")
    time.sleep(delay)


def main() -> int:
    global RUN_DEADLINE
    argv = sys.argv[1:]
    # 计划任务给每个产品留的是 30 分钟槽位，这里按 25 分钟收口：
    # 超时就不再开新账号，宁可留给下午的补签任务，也别把日志和 Trae 的混在一起
    RUN_DEADLINE = time.time() + RUN_BUDGET_MINUTES * 60

    if "--list" in argv:
        store, _, unavailable = do_capture()
        print_overview(store, unavailable)
        return 0

    if "--watch" in argv:
        minutes = 30.0
        i = argv.index("--watch")
        if i + 1 < len(argv):
            try:
                minutes = float(argv[i + 1])
            except ValueError:
                pass
        return watch(minutes)

    capture_only = "--capture" in argv
    if not capture_only and "--refresh" not in argv:
        startup_delay()

    log("=" * 50)
    log("[WorkBuddy] 开始每日积分领取")
    log("=" * 50)

    store, _, unavailable = do_capture()
    if capture_only:
        log(f"[WorkBuddy] --capture 完成，当前已捕获 {len(store['accounts'])} 个账号")
        print_overview(store, unavailable)
        return 0

    accounts = sorted(store["accounts"].values(), key=lambda r: account_label(r))
    if not accounts:
        log("ERROR: 没有可用登录态，请先登录 WorkBuddy / CodeBuddy 后重试")
        print_overview(store, unavailable)
        return 1

    if "--refresh" in argv:
        ok = 0
        for rec in accounts:
            if ensure_fresh(store, rec, force=True):
                ok += 1
        log(f"[WorkBuddy] 续期完成：成功 {ok} / {len(accounts)} 个账号")
        return 0 if ok == len(accounts) else 1

    results = []
    for idx, rec in enumerate(accounts):
        if time_left() <= 0:
            log(f"[WorkBuddy] 已用满 {RUN_BUDGET_MINUTES} 分钟预算，"
                f"剩下 {len(accounts) - idx} 个账号留给下午的补签任务")
            break
        if idx and "--no-delay" not in argv and time_left() > 60:
            gap = random.uniform(*ACCOUNT_GAP_RANGE)
            log(f"[WorkBuddy] {gap:.1f}s 后处理下一个账号")
            time.sleep(gap)
        ensure_fresh(store, rec)
        if rec.get("needLogin"):
            # 续期凭证已被服务端撤销：再发签到/余额请求只会换来一串 401，直接跳过
            # （失败原因已由 ensure_fresh 打出，这里不再重复记日志）
            day = rec.get("balanceDay") if isinstance(rec.get("balanceDay"), dict) else {}
            if day.get("date") != datetime.now().strftime("%Y-%m-%d") or day.get("post") is None:
                # 今天还没留下有效读数时才写空快照，别把早上签到成功的读数覆盖掉
                rec["balanceDay"] = {"date": datetime.now().strftime("%Y-%m-%d"),
                                     "pre": None, "pre_est": False, "post": None,
                                     "awarded": 0, "credit": 0, "pending": False,
                                     "updatedAt": now_ms()}
            save_store(store)
            render_accounts_md(store)
            results.append(False)
            continue
        # 签到前的余额必须先读：服务端入账后就读不到了，而汇总邮件要用它当「昨天的余额」
        pre = fetch_balance(rec)
        ok, info = checkin_api(rec)
        # 签到失败时再强制续期一次（token 可能被服务端提前失效），续期成功则重试签到
        if not ok and rec.get("refreshToken"):
            log(f"[{account_label(rec)} {short_uid(rec.get('uid', ''))}] 签到失败，尝试续期登录态后重试")
            if ensure_fresh(store, rec, force=True):
                ok, info = checkin_api(rec)
        if not ok and rec.get("needLogin"):
            # 续期判定凭证已废：不再读余额（必然 401），本轮到此为止（原因已在续期那步记过）
            record_balance_day(rec, pre, None, None)
            save_store(store)
            render_accounts_md(store)
            results.append(False)
            continue
        # 签到后刷新该账号的积分余额（和客户端「账户用量」读的是同一个接口）
        bal = fetch_balance(rec)
        bal = await_credit(rec, pre, bal, int((info or {}).get("awarded") or 0))
        if bal:
            rec["balance"] = bal
            log(f"[{account_label(rec)} {short_uid(rec.get('uid', ''))}] 当前积分余额 "
                f"{fmt_credits(bal['left'])} / {fmt_credits(bal['total'])}")
        # 每签完一个账号就更新 accounts.md
        if info:
            rec["lastStatus"] = info
        record_balance_day(rec, pre, bal, info)
        save_store(store)
        render_accounts_md(store)
        results.append(ok)
    log(f"[WorkBuddy] 完成：成功 {sum(results)} / {len(accounts)} 个账号"
        + ("" if len(results) == len(accounts) else "（预算用完，提前收尾）"))

    # 跑完再提醒一次：签到成功不代表凭证健康，到期/被作废后只能人工在客户端登录
    for name, level, msg in cred_alerts(store):
        log(f"[WorkBuddy] 凭证提醒：[{'必须处理' if level >= 2 else '建议处理'}] {name}：{msg}")

    missing = [uid for uid in known_accounts() if uid not in store["accounts"]]
    if missing:
        log(f"[WorkBuddy] 另有 {len(missing)} 个本机登录过的账号没有可用 token，"
            f"运行 --list 查看详情（终端运行 codebuddy → /login 登录一次后用 --capture 登记）")
    return 0 if all(results) else 1


if __name__ == "__main__":
    code = main()
    try:
        if sys.stdin and sys.stdin.isatty() and "--watch" not in sys.argv:
            input("\n按回车键退出...")
    except Exception:
        pass
    sys.exit(code)
