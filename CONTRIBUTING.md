# 参与贡献

先谢过。这是个单人维护的小工具，合并速度取决于改动是否好验证——下面几条是为了让 PR 一次过。

## 环境

- Windows 10 / 11，Python 3.9+，依赖只有 `requests` 与 `pycryptodome`
- 需要一个已登录的 WorkBuddy 或 Trae 客户端（登录态从客户端目录读取，无法用假数据替代）
- 没有测试框架、没有 lint 配置，验证靠下面的人工清单

## 提交规范

- 分支：`main` 保持可运行；功能用 `feat/xxx`，修复用 `fix/xxx`
- 提交信息用 Conventional Commits：`feat:` / `fix:` / `docs:` / `refactor:` / `chore:`
- 一个 PR 一件事；顺手改文案可以，顺手重构无关模块请另开

## 三条硬约束（改之前先确认）

1. **`.bat` 只能有 ASCII**。cmd 在 `chcp 65001` 下按字节偏移重读 `.bat`，混进中文会从半行处接着执行，表现为莫名其妙的命令错误。中文提示统一放 `switch.py` 与各产品的 `switch_account.py`。
2. **登录态只认一个口径**。剩余天数、到期文案、告警级别都必须走 `cred_common.py`。改了它，要同步核对四处：切号脚本的「剩余」列、`accounts.md` 的「登录态 / 登录剩余」列、邮件底部「登录态」行、`cred_common.PRODUCTS` 的阈值（Trae 6 天、WorkBuddy 7 天）。
3. **不引入云端依赖**。不加上报端点、不加第三方 SDK、不要求把凭据传到任何服务器。这条是项目的立身之本，不接受折中。
4. **编码有两条硬规则**。`.ps1` 必须带 UTF-8 BOM（Windows PowerShell 5.1 对无 BOM 文件按 ANSI 解码，中文直接变乱码）；调用原生程序时 `-c` 参数里不要出现引号（5.1 会吃掉内嵌双引号，Python 收到残缺表达式后静默失败，表现成"找到了 Python 但跑不起来"）。

## 验证清单（PR 里如实勾选）

```powershell
.\workbuddy\workbuddy.bat --no-delay     # 涉及签到逻辑
.\trae\trae.bat --no-delay               # 涉及签到逻辑
python send_mail.py --dry-run            # 涉及邮件，产出 mail_preview.html
.\sa.bat w --verify                      # 涉及切号
.\sa.bat t --verify
```

- 涉及邮件版式：`--dry-run` 后打开 `mail_preview.html`，确认金额、✅/❌ 标记、失败归因、登录态行都对
- 涉及重试/限流：说明改了哪条退避规则，以及为什么不会放大限流
- 涉及接口适配：写清客户端版本与接口变化点

## 不做的事

- 账号注册、批量建号、账号买卖、商业代签
- 云端签到 / 云函数代签（要交出 token）
- 为"保证不封号"做任何承诺性设计
- macOS / Linux 支持（登录态路径与计划任务需重写，不是加判断能解决）

## 提 Issue

用模板，带上**客户端版本**和**报错原文**（脱敏后）。只有一句"签到失败了"的 issue 只能回一句"请补日志"，对双方都是浪费。
