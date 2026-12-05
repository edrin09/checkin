# 变更日志

本项目的所有对外变更记录在此。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

**约定**：此前仓库没有版本号与 tag，`0.1.0` / `0.2.0` 是按提交历史回溯划分的；从本次起，
未发布内容先记入 `[Unreleased]`，发版时打 tag `vX.Y.Z` 并把该段改成具体版本。

## [Unreleased]

（暂无）

## [0.3.0] - 2026-12-05

把"能装起来"这件事从 5 步手工压到 1 步，并补上视觉物料。功能逻辑未变。

### 新增

- `install.ps1` / `install.bat`：一键安装。找 Python（含 `py` 启动器兜底）、检查版本与依赖、
  装 `requests` + `pycryptodome`（普通安装失败自动退回 `--user`）、从 `.env.example` 生成 `.env`、
  可选 `-RegisterTasks` 注册 5 个计划任务。`-Check` 只检查、`-DryRun` 只打印，都不改文件；
  不下载远程脚本、不上传任何数据、不读取账号文件内容
- `assets/logo.svg`、`assets/social-preview.png`（1280×640）、`assets/make_social_preview.py`
  （社交预览图的生成器，改文案重跑即可）

### 变更

- `README.md` 首屏加 logo；「快速开始」改为「装前自检表 → 一键安装 → 添加账号 → 手动试跑 → 注册定时」，
  手动注册的 PowerShell 收进折叠块
- 计划任务名统一为 `WorkBuddy每日签到` / `TraeCN每日签到` / `WorkBuddy每日补签` / `TraeCN每日补签` / `签到日报`，
  与机器上现存的同名，重复执行 `-RegisterTasks` 是覆盖而不是新增
- 计划任务加 `-StartWhenAvailable`：休眠错过的时间点在唤醒后补跑

### 修正

- 边界表补一条「关机期间不签到」——此前只在常见问题里提过，与首屏「不会再断签」的说法不一致
- 旧版快速开始把 `pip install` 写在 `git clone` 之前，顺序颠倒（还没有仓库目录，且可能装到另一个解释器）
- `install.ps1` 必须以 UTF-8 BOM 保存，否则 Windows PowerShell 5.1 会按 ANSI 解码中文成乱码；
  这条约束写进了文件头注释与 `CONTRIBUTING.md`


## [0.2.0] - 2026-12-05

面向"能被看懂、能被反馈"的整理，功能逻辑未变。

### 新增

- `docs/` 文档目录与索引：推广口径与执行记录集中在 `docs/GitHub推广方案.md`
- `.github/ISSUE_TEMPLATE/`：问题反馈与功能建议模板，强制填写产品、客户端版本、报错原文
- `.github/PULL_REQUEST_TEMPLATE.md`：自测清单（含 `cred_common` 口径的四处一致性核对）
- `CONTRIBUTING.md`：环境、提交规范、代码约定与人工验证清单
- `CHANGELOG.md`：本文件

### 变更

- `README.md` 重构：首屏改为"给谁 / 解决什么 / 凭什么信"，新增「能做什么 / 不能做什么」边界表、
  邮件样例、「凭据与数据」说明（明确 `accounts.json` 为明文 JSON 的取舍）
- 徽章与文档入口补齐（License / Python / Platform / Stars）

### 说明

- 本轮不含代码改动；对外数字与说法以 `docs/GitHub推广方案.md` §4 为准

## [0.1.0] - 2026-11-03

首个公开版本：WorkBuddy / Trae 多账号签到、切号与汇总邮件。

### 新增

- WorkBuddy 签到（`workbuddy/checkin_workbuddy.py`）：多账号串行、已领跳过、随机延时启动
- Trae CN 签到（`trae/checkin_trae.py`）：多账号串行、9074 限流换设备号重试、登录态自动续期
- 汇总邮件（`send_mail.py`）：HTML + 纯文本两版，签到前后余额对比，失败原因归因，发信后清空日志
- 一键切号（`sa.bat` / `switch.py` / 各产品 `switch_account.py`）：菜单与参数两种入口，`--verify` 校验
- 登录态剩余天数的单一口径（`cred_common.py`）：续期凭证优先，Trae 6 天 / WorkBuddy 7 天阈值
- `LICENSE`（MIT）、`.gitignore`（账号、日志、余额快照均在忽略列表内）

### 变更（同版本内迭代，按提交历史归并）

- 余额快照按产品拆分（`balance_history.json` 由单一文件改为按产品记录）
- `main.bat` 重命名为 `sa.bat`，全仓库引用同步修正；`sa.bat` 保持纯 ASCII，中文提示移入 `.py`
- 清理构建产物与失效引用，README 补「文件结构」与 ASCII 约束说明
