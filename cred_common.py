# -*- coding: utf-8 -*-
"""登录态剩余天数：全仓库唯一口径（签到脚本 / 切换脚本 / 汇总邮件共用）

为什么需要这个模块
------------------
两个产品的「登录态」都由两份凭证组成：

  · 访问 token（access token）：Trae 14 天、WorkBuddy 28 天，签发即固定；
    到期前脚本会用续期凭证自动换一张新的，所以「访问 token 到期」不等于登录态失效。
  · 续期凭证（refresh token）：Trae 180 天、WorkBuddy 30 天；到期或被服务端作废后
    脚本自己换不回来，只能人工在客户端登录一次。

于是「剩余天数」有两种算法，含义完全不同：

  A. 距 access token 到期  —— 只说明「该自动续期了」，正常账号长期就落在这个窗口里；
  B. 距 refresh token 到期 —— 才是「再不登录就要失效」的时间点。

以前三个地方各写了一套：切换脚本的「剩余」列用 B（172 天），签到脚本的「登录态」列
用 B，而汇总邮件的「登录态 X 天后到期」用 A + 7 天阈值（6 天）。同一个账号在同一时刻
终端写「剩余 172 天」、邮件写「登录态 6 天后到期」，看起来像自相矛盾，其实是三套口径。
本模块把口径、取整、阈值、文案统一到一处，三处调用方只负责排版。

统一后的规则
------------
1. 数据源：refreshExpiresAt 优先；缺失才退回 expiresAt（老数据 / 未拿到续期凭证时）。
   续期凭证比 access token 更短时也以它为准——那是自动续期能力的终点，宁可早提醒。
2. 取整：整天向下取整（172.9 天显示 172 天，绝不把「还差 6.9 天」说成 7 天）；
   不足 1 天按小时显示，已过期显示「已过期」。
3. 阈值：按产品配置，与各自的自动续期窗口对齐（Trae 6 天、WorkBuddy 7 天），
   避免出现「续期脚本还没试过，邮件就先催你登录」。
4. 文案：告警文案也在这里生成，签到脚本写进 accounts.md 的那句话与邮件里那句完全一致。
"""
import time

MS_PER_DAY = 86_400_000

# 各产品的凭证规则。warn_days 必须等于该产品签到脚本的续期窗口：
#   Trae      REFRESH_THRESHOLD_DAYS = 6（access token 14 天，续期凭证 180 天）
#   WorkBuddy REFRESH_AHEAD_MS       = 7 天（access token 28 天，续期凭证 30 天）
# dead_key 是该产品「续期凭证已被服务端作废」的标记字段，dead_msg 为对应文案。
PRODUCTS = {
    "trae": {
        "warn_days": 6,
        "dead_key": "renewDead",
        "dead_msg": "续期凭证已废，需要在客户端重新登录一次",
    },
    "wb": {
        "warn_days": 7,
        "dead_key": "needLogin",
        "dead_msg": "续期凭证已被服务端作废，需要在客户端重新登录一次",
    },
}

RESET_HINT = "，建议在客户端登录一次以重置有效期"


def now_ms() -> int:
    return int(time.time() * 1000)


def product_rule(product: str) -> dict:
    """取产品规则；未知产品按最保守的 7 天处理（不会漏提醒）"""
    return PRODUCTS.get(product) or {"warn_days": 7, "dead_key": "", "dead_msg": ""}


def cred_deadline(rec: dict) -> tuple:
    """登录态真正失效的时间点 → (毫秒时间戳, 依据字段名)；都没有返回 (0, "")

    续期凭证优先：access token 到期能自动续，续期凭证到期才必须人工登录。
    """
    rt = int(rec.get("refreshExpiresAt") or 0)
    if rt:
        return rt, "refreshExpiresAt"
    at = int(rec.get("expiresAt") or 0)
    if at:
        return at, "expiresAt"
    return 0, ""


def cred_days_left(rec: dict):
    """距「必须人工重新登录」还有几天（float，负数=已过期）；没有凭证返回 None"""
    ms, _ = cred_deadline(rec)
    if not ms:
        return None
    return (ms - now_ms()) / MS_PER_DAY


def cred_days_text(days) -> str:
    """统一的剩余天数文案：172 天 / 7 小时 / 已过期 / —（向下取整，不四舍五入）"""
    if days is None:
        return "—"
    if days < 0:
        return "已过期"
    if days >= 1:
        return f"{int(days)} 天"
    return f"{max(1, int(days * 24))} 小时"


def cred_remaining_text(rec: dict) -> str:
    """账号剩余有效期文案（列表「剩余」列 / 文档「登录态」列）：172 天 / 7 小时 / 已过期 / —"""
    return cred_days_text(cred_days_left(rec))


def cred_expire_text(rec: dict) -> str:
    """到期时间文案（毫秒 → 本地时间字符串），与剩余天数取自同一个字段"""
    ms, _ = cred_deadline(rec)
    if not ms:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def cred_alert(rec: dict, product: str) -> tuple:
    """凭证健康度 → (级别, 文案)。0=正常 1=即将到期 2=需重新登录

    到期或被服务端作废后脚本都换不回来，只能人工在客户端登录一次，
    所以要在临近到期时就提醒，而不是等接口报错。
    """
    rule = product_rule(product)
    if rule["dead_key"] and rec.get(rule["dead_key"]):
        return 2, rule["dead_msg"]
    days = cred_days_left(rec)
    if days is None:
        return 0, ""
    if days > rule["warn_days"]:
        return 0, ""
    if days < 0:
        head = "登录态已过期"
    elif days < 1:
        head = f"登录态 {cred_days_text(days)}后到期"
    else:
        head = f"登录态 {int(days)} 天后到期"
    return 1, head + RESET_HINT


def cred_alerts(accounts, product: str, label=None) -> list:
    """批量体检 → [(账号名, 级别, 文案)]，需人工处理的排前面

    label 是账号名取法（各产品字段不同），默认按 username → nickname → userId 兜底。
    """
    if label is None:
        def label(rec):
            return (rec.get("username") or rec.get("nickname")
                    or str(rec.get("userId") or rec.get("uid") or "?"))
    out = []
    for rec in accounts:
        level, msg = cred_alert(rec, product)
        if level:
            out.append((label(rec), level, msg))
    return sorted(out, key=lambda x: (-x[1], x[0]))
