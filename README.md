<div align="center">

<img src="assets/logo.svg" width="88" alt="checkin logo">

# WorkBuddy & Trae 自动签到

把每天两次签到，交给一台不上云的 Windows 机器。

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](#快速开始)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-lightgrey.svg)](#能做什么--不能做什么)
[![Stars](https://img.shields.io/github/stars/edrin09/checkin?style=social)](https://github.com/edrin09/checkin)

[GitHub](https://github.com/edrin09/checkin) · [Gitee](https://gitee.com/edrin/checkin) · [文档](docs/README.md) · [变更日志](CHANGELOG.md)

</div>

## 它解决什么问题

每天手动点签到，成本不是那 10 秒，是**忘了**。号一多，还要切来切去；登录态什么时候过期，只有失效那天才知道。

这个脚本用**本机已经登录的客户端凭据**，调 WorkBuddy / Trae CN 的官方接口把账号挨个签一遍，再把签到前后的余额做成一封邮件。没有服务器，没有云端 token 托管，也没有任何上报端点。

三条硬事实：

- **凭据不出本机**：无服务端、无第三方 SDK、无埋点；所有请求只发往两个产品的官方域名。
- **一次跑完**：两个产品、多个账号串行执行，账号间随机间隔 5–15 秒，启动随机延时 1–15 分钟避开高峰。
- **失败不静默**：邮件按原因归类列出没签上的账号，并给出登录态剩余天数——日志在发信后就清空，原因只留在邮件里。

## 快速开始

需要 Windows 10/11、Python 3.9+，以及已装好并登录过的客户端。

**这台电脑每天要开着。** 计划任务在关机、休眠时不执行：休眠唤醒后会补跑错过的时点，关机期间不会。

装之前先自检，四条都满足再往下：

| 检查 | 怎么确认 |
| :-- | :-- |
| Windows 10/11 | `winver` 能打开 |
| Python 3.9+ | `python --version` 有输出 |
| 一个能发信的邮箱 | 用授权码，不是登录密码；不想收信可跳过 |
| 这台电脑每天开着 | 台式机常开即可；笔记本要接受「合盖那天不签」 |

```powershell
git clone https://gitee.com/edrin/checkin.git    # 或上方 GitHub 地址
cd checkin
.\install.bat
```

`install.bat` 只做三件事：找 Python、装 `requests` + `pycryptodome`、从 `.env.example` 生成 `.env`。
不下载远程脚本、不上传任何数据、不读账号文件。想先看它要干什么：

```powershell
.\install.bat -DryRun    # 只打印计划，不动文件
.\install.bat -Check     # 只检查环境
```

**1. 添加账号**

```powershell
.\workbuddy\workbuddy.bat --watch 30   # 开着他，然后去登录 WorkBuddy 客户端
.\trae\trae.bat --login                # 浏览器登录，不用开客户端
```

登录完成会写进对应的 `accounts.json`，之后就不用再管了。

**2. 先手动跑一次**

```powershell
.\workbuddy\workbuddy.bat --no-delay
.\trae\trae.bat --no-delay
```

看到「退出码 0」就算装好了。这一步是后面所有自动化的前提——手动都跑不通，定时也跑不通。

**3. 交给计划任务**

```powershell
.\install.ps1 -RegisterTasks
```

注册 5 个任务：10:00 / 10:30 签到，15:00 / 15:30 补签，16:10 发日报。
两个产品错开 30 分钟，日志按时间段就能分清来源；启动自带 1~15 分钟随机延时；下午那一轮是补签，已领过的自动跳过。
任务勾了「错过的时间点下次可用时补跑」，机器休眠错过的那一轮会在唤醒后补上。

<details>
<summary>不想跑脚本，手动注册（管理员 PowerShell）</summary>

```powershell
$root = "D:\path\to\checkin"
$pyw  = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pyw) { $pyw = (Get-Command python.exe).Source }

function New-CheckinTask($name, $time, $script, $extra) {
    $action  = New-ScheduledTaskAction -Execute $pyw -Argument "`"$root\$script`" $extra" -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -Daily -At $time
    $set     = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $set -Force
}

New-CheckinTask 'WorkBuddy每日签到' '10:00' 'workbuddy\checkin_workbuddy.py' ''
New-CheckinTask 'TraeCN每日签到'    '10:30' 'trae\checkin_trae.py'           ''
New-CheckinTask 'WorkBuddy每日补签' '15:00' 'workbuddy\checkin_workbuddy.py' ''
New-CheckinTask 'TraeCN每日补签'    '15:30' 'trae\checkin_trae.py'           ''
New-CheckinTask '签到日报'          '16:10' 'send_mail.py'                   '--mail-only'
```

`-StartWhenAvailable` 是关键：没有它，休眠错过的时点不会补跑。

</details>

**4. 汇总邮件（可选）**

```powershell
Copy-Item .env.example .env
notepad .env                     # 填 SMTP 与收件人
python send_mail.py --dry-run    # 预览到 mail_preview.html
python send_mail.py --mail-only  # 立刻发一封
```

`install.bat` 已经帮你生成过 `.env` 的话，直接改里面四项即可。想每天自动收信：`install.ps1 -RegisterTasks` 已包含 16:10 的发信任务；手动装的话在计划任务里追加一个动作 `pythonw.exe send_mail.py --mail-only`。

## 邮件长什么样

纯文本版（HTML 版是同一份数据，带表格和金额色块）：

```text
每日积分领取汇总 · 2026-12-05
================================================================
类型 | 账号 | 签到 | 签到前 → 签到后
----------------------------------------------------------------
WorkBuddy | alice | ✅ | 12,480 → 12,780
WorkBuddy | bob | ✅ | 8,120 → 8,420
Trae | alice | ✅ | 5,600 → 5,900
Trae | carol | ❌ | 3,200
----------------------------------------------------------------
余额合计：签到前 29,400 → 签到后 30,300（+900，今日签到积分 900）
未完成领取：Trae carol（原因见邮件末尾汇总）

本轮执行：
  WorkBuddy 退出码 0，用时 2 分 13 秒
  Trae 退出码 0，用时 1 分 47 秒

登录态：全部正常，最近到期 Trae alice 5 天（2026-12-10 09:12 到期）。

未签到成功原因：
  服务端限流（9074 当前参与用户太多），重试后仍未成功
    - Trae carol
```

邮件末尾固定带一段「未签到成功原因」：从 `checkin.log` 里挑出终态失败行（限流 9074、登录态过期、续期凭证失效、接口失败、时间预算用完等），按原因归类并列出涉及的账号；日志里查不到原因的未成功账号也会兜底标注。**邮件发出成功后 `checkin.log` 会自动清空**，所以原因都写进邮件本身，不用再回去翻日志。`--dry-run` / `--no-mail` 不发信，不会清空日志。

## 能做什么 / 不能做什么

| 能做 | 不能做 |
| --- | --- |
| 电脑开着时每天自动签到；休眠唤醒后补跑错过的时点 | 关机期间不签到——关机或长期休眠的那几天不会补 |
| 本机多账号签到，已领过的自动跳过 | 注册账号、批量建号、账号买卖、商业代签 |
| 登录态自动续期：Trae 剩余 < 6 天、WorkBuddy 访问 token 剩余 < 7 天时自动换新 | 保证接口永久可用——跟着客户端走，客户端更新就可能失效 |
| 签到前后余额对比，HTML + 纯文本两版邮件 | 云端托管 / 云函数代签：要你把 token 交给第三方 |
| 一键切号，带 `--verify` 校验客户端真实读取的账号 | macOS / Linux：登录态路径、计划任务、切号都依赖 Windows 客户端 |
| 失败原因按类归因，登录态剩余天数与切号列表同源 | 保证不被限流、不被平台风控——频率与人工点击一致，条款解释权在平台 |

## 常用命令

| 场景 | 命令 |
| --- | --- |
| WorkBuddy 签到 | `.\workbuddy\workbuddy.bat` |
| Trae 签到 | `.\trae\trae.bat` |
| Trae 续期 / 看续期计划 | `.\trae\trae.bat --refresh` / `--refresh --dry-run` |
| 签到 + 发邮件 | `python send_mail.py` |
| 切号菜单（双击也走这里） | `.\sa.bat` |
| 看账号与余额 | `.\sa.bat w --list` / `.\sa.bat t --list` |
| 直接切某个账号 | `.\sa.bat w <账号名>` / `.\sa.bat t <账号名>` |
| 校验切号结果 | `.\sa.bat w --verify` / `.\sa.bat t --verify` |

切号支持 `--wait`（等客户端退出）、`--no-launch`（只切不启动）、`--dry-run`（只演练）、
`--json`（机器可读）、`--quiet`（只报错）。退出码：`0` 成功、`1` 一般错误、`2` 找不到账号、
`3` token 失效、`4` 写入校验失败、`5` 客户端正在运行。

## 文件结构

```
install.bat                 一键安装（纯 ASCII）：找 Python / 装依赖 / 生成 .env
install.ps1                 安装助手本体：环境检查 + 可选注册计划任务（UTF-8 BOM）
assets\
  logo.svg                  仓库标志，双色纯 SVG
  social-preview.png        1280×640 社交预览图（GitHub 仓库设置上传用）
  make_social_preview.py    上面那张图的生成器，改文案后重跑即可
sa.bat                      统一入口（纯 ASCII）：带 w/t 参数直接转发，无参数转交 switch.py
switch.py                   双击时的中文产品菜单（中文提示放 .py，避免 cmd 按字节重读 .bat）
cred_common.py              登录态剩余天数与告警文案的唯一口径，被下面各脚本共用
send_mail.py                汇总邮件
workbuddy\
  workbuddy.bat             签到 / 收号 / 续期入口
  checkin_workbuddy.py      签到主逻辑
  switch_account.py         切号逻辑（w）
trae\
  trae.bat                  签到 / 登录 / 续期入口
  checkin_trae.py           签到主逻辑
  switch_account.py         切号逻辑（t）
```

`sa.bat` 必须保持纯 ASCII：cmd 在 `chcp 65001` 下按字节偏移重读 `.bat`，混入中文会让它
从半行处接着执行。因此中文菜单与提示统一放在 `switch.py` 和两个 `switch_account.py` 里，
`sa.bat` 只负责选路和转发。

## 登录态是怎么算的

邮件底部有一行「登录态」：全部正常时给最近到期的那一个（产品 + 账号 + 剩余天数 + 到期时间），
进入提醒窗口或被作废时改成告警条目。这一行与终端列表的「剩余」列、`accounts.md` 的
「登录态 / 登录剩余」列是**同一个数**——都取自 `cred_common.py`：

- **数据源**：续期凭证（`refreshExpiresAt`）优先，缺失才退回访问 token（`expiresAt`）。
  访问 token 到期会自动续期，不算登录态失效；续期凭证到期才必须人工登录一次。
- **取整**：整天向下取整（172.9 天显示 172 天），不足 1 天按小时显示。
- **阈值**：Trae 6 天、WorkBuddy 7 天，与各自的自动续期窗口对齐，见 `cred_common.PRODUCTS`。

改了这块逻辑要手工核对四处是否仍然一致：切号脚本的「剩余」列、`accounts.md` 的
「登录态 / 登录剩余」列、邮件底部的「登录态」行、以及 `cred_common.PRODUCTS` 里的阈值
（Trae 6 天、WorkBuddy 7 天）。

## 配置

复制 `.env.example` 为 `.env`：`MAIL_HOST` / `MAIL_PORT` / `MAIL_SECURE` / `MAIL_USER` /
`MAIL_PASS`（邮箱授权码，不是登录密码）/ `MAIL_TO`（多人用英文逗号分隔）。
同名系统环境变量优先于 `.env`。

## 凭据与数据

账号、token、余额快照、日志全部留在本机对应目录（`workbuddy\`、`trae\`、`checkin.log`），
已加入 `.gitignore`，不会被提交，也不会上传任何服务器。

需要明确一点：`accounts.json` 是**明文 JSON**，没有加密。这是当前版本的已知取舍——
加密会引入密钥管理，而密钥最终也得落在同一台机器上，收益有限。因此：

- 不要把仓库目录放进同步盘（OneDrive / Dropbox）或公开分享；
- 共用电脑时给账号目录设 NTFS 权限，或直接把整个仓库放到自己的用户目录下；
- 发现 `accounts.json` 出现在 `git status` 里，先查 `.gitignore`，不要提交。

## 常见问题

**日志里没有当天记录？** 每次汇总邮件发送成功后都会清空 `checkin.log`，空文件是正常状态；
发信之前的原因汇总已经附在邮件末尾。若确实没收到邮件，再查 `Get-ScheduledTaskInfo` 的
`LastRunTime`，并确认当时电脑开着且已登录。

**Trae 报 9074？** 服务端限流。脚本会自动换设备号重试，仍失败就等下午补签。

**余额显示旧值？** token 可能失效。先跑 `.\trae\trae.bat --refresh`，不行再 `--login` 重新登录。

**支持 macOS / Linux？** 暂不支持，登录态路径、计划任务和切号都依赖 Windows 客户端。

**接口变了？** 这类工具跟着客户端接口走，产品更新后可能需要调整，欢迎提 Issue——
带上客户端版本号和报错原文，定位会快很多。

**`install.bat` 说找不到 Python？** Python 装了但没进 PATH。重装时勾选「Add python.exe to PATH」，
或者用参数指定：`.\install.ps1 -Python "C:\Python312\python.exe"`。

**计划任务显示执行了，但没签到？** 先看 `Get-ScheduledTaskInfo -TaskName 'WorkBuddy每日签到'` 的
`LastTaskResult`：`0` 是成功。非 0 时按退出码对症（`3` token 失效 → 重新登录；`5` 客户端正在运行 → 先关掉）。
另外确认当时电脑是开着的——关机期间任务不会补跑。

## 维护与发布

本仓库双远程：`origin` 为 Gitee（主），`github` 为 GitHub（镜像）。文案口径、改文案顺序与
对外数字的唯一来源见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [docs/README.md](docs/README.md)。

维护者侧有四条固定事实，写在这里是为了不必每轮重复核对：

1. **仓库元数据不能用 git 改**。description / topics / homepage 属于仓库设置，只能走网页或 REST API。
   两个接口的差异是踩过的坑：GitHub 的 `PATCH /repos/{owner}/{repo}` **不更新 topics**，须单独
   `PUT /repos/{owner}/{repo}/topics`；Gitee 的 `PATCH /v5/repos/{owner}/{repo}` **必须带 `name`**，
   否则返回 400 `name is missing`。
2. **不依赖 `gh` CLI**。元数据与推送统一走 REST 封装，令牌在运行时由本地环境注入，不入库、
   不写进任何文档与示例。
3. **GitHub 的 HTTPS 在部分网络下连不通**。表现为 `git push github` / `git fetch github` 报
   `schannel: failed to receive handshake, SSL/TLS connection failed`。此时改用 REST 推送：
   远端会新建提交，结果是「tree 相同、commit hash 分叉」，不是内容差异。
4. **分叉后的对齐**。网络恢复后执行 `git fetch github && git reset --hard github/main`，
   或先比 tree 再 `git push github main --force-with-lease`。动手前先比对 tree，能确认内容没有丢。

因此**需要人工介入的只有两类**：仓库设置类字段（第 1 条）与网络恢复后的分叉对齐（第 4 条）。
其余改动——改代码、改文档、提交、推送——都在本地一次做完，不需要额外确认。

## 免责声明

仅供个人学习与效率实践。请遵守 WorkBuddy / Trae 的服务条款，不要用于账号买卖、商业代签等滥用场景，
使用风险自负。本项目不提供账号注册、批量建号、代签服务，也不承诺接口永久可用。

## License

[MIT](LICENSE)
