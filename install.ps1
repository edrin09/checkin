#Requires -Version 5.1
<#
.SYNOPSIS
  checkin 安装助手：检查环境、装依赖、生成 .env，可选注册计划任务。

.DESCRIPTION
  只在本机操作：不下载任何远程脚本、不上传任何数据、不读取账号凭据文件内容。
  它做的事只有四件——找 Python、装两个依赖、复制 .env 模板、按需注册计划任务。

  用法（在仓库根目录）：
    .\install.ps1                 检查 + 装依赖 + 生成 .env
    .\install.ps1 -Check          只检查，不改动任何东西
    .\install.ps1 -DryRun         只打印将要做的事
    .\install.ps1 -RegisterTasks  额外注册 4 个签到任务 + 1 个发信任务
    .\install.ps1 -SkipDeps       跳过装依赖（依赖已装好时用）

.NOTES
  本文件必须以 UTF-8 BOM 保存：Windows PowerShell 5.1 对无 BOM 的 .ps1 按 ANSI 解码，
  中文会变成乱码。改完请用「另存为 → UTF-8 带 BOM」。
#>
[CmdletBinding()]
param(
    [switch]$Check,
    [switch]$DryRun,
    [switch]$RegisterTasks,
    [switch]$SkipDeps,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:PyExe = ''
$script:PyPre = @()

function Write-Step($msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "   [OK]   $msg" -ForegroundColor Green }
function Write-Warn2($msg){ Write-Host "   [注意] $msg" -ForegroundColor Yellow }
function Write-Bad($msg)  { Write-Host "   [失败] $msg" -ForegroundColor Red }
function Write-Info($msg) { Write-Host "          $msg" -ForegroundColor Gray }

function Invoke-Py {
    param([string[]]$PyArgs)
    & $script:PyExe @($script:PyPre + $PyArgs)
}

function Resolve-PythonExe {
    param([string]$Explicit)

    if ($Explicit) {
        if (Test-Path $Explicit) { return @{ Exe = $Explicit; Pre = @() } }
        Write-Bad "指定的 Python 不存在：$Explicit"
    }

    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd) { return @{ Exe = $cmd.Source; Pre = @() } }

    # py 启动器需要 -3 才会选 Python 3
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { return @{ Exe = $py.Source; Pre = @('-3') } }

    return $null
}

function Test-Deps {
    try {
        $out = Invoke-Py @('-c', 'import requests, Crypto; print(requests.__version__)') 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Test-PythonVersion {
    # -c 的参数里不要出现引号：Windows PowerShell 5.1 调原生程序会吃掉内嵌双引号，
    # Python 收到残缺表达式后静默失败，表现成「找到了 Python 但跑不起来」。
    try {
        $raw = (Invoke-Py @('-c', 'import sys;print(sys.version_info[0],sys.version_info[1])') 2>$null | Out-String).Trim()
        if (-not $raw) { return $null }
        $parts = $raw -split '\s+'
        if ($parts.Count -lt 2) { return $null }
        return [version]("$($parts[0]).$($parts[1])")
    } catch {
        return $null
    }
}

Write-Host ""
Write-Host "checkin 安装助手" -ForegroundColor White
Write-Host "仓库：$root"
if ($DryRun) { Write-Host "模式：DryRun（只打印，不执行任何写操作）" -ForegroundColor Yellow }
if ($Check)  { Write-Host "模式：Check（只检查）" -ForegroundColor Yellow }

# ---------------------------------------------------------------- 1. Python
Write-Step "1/5 查找 Python"
$resolved = Resolve-PythonExe -Explicit $Python
if (-not $resolved) {
    Write-Bad "没有找到 Python。"
    Write-Info "装 Python 3.9+ 后勾选「Add python.exe to PATH」，再重跑本脚本。"
    Write-Info "下载：https://www.python.org/downloads/windows/"
    exit 1
}
$script:PyExe = $resolved.Exe
$script:PyPre = $resolved.Pre
$ver = Test-PythonVersion
if (-not $ver) {
    Write-Bad "Python 已找到但无法运行：$($script:PyExe)"
    exit 1
}
Write-Ok "Python $ver（$($script:PyExe)）"
if ($ver -lt [version]'3.9') {
    Write-Bad "需要 Python 3.9 或更高，当前是 $ver。"
    exit 1
}

# ---------------------------------------------------------------- 2. 依赖
Write-Step "2/5 检查依赖（requests / pycryptodome）"
$depsOk = Test-Deps
if ($depsOk) {
    Write-Ok "依赖已就绪"
} elseif ($SkipDeps) {
    Write-Warn2 "依赖缺失，但已指定 -SkipDeps，跳过安装"
} elseif ($DryRun -or $Check) {
    Write-Warn2 "依赖缺失（本次不安装）"
} else {
    Write-Info "安装中：pip install requests pycryptodome"
    & $script:PyExe @($script:PyPre + @('-m', 'pip', 'install', '--disable-pip-version-check', 'requests', 'pycryptodome'))
    if ($LASTEXITCODE -ne 0) {
        Write-Warn2 "常规安装失败，改用 --user 重试（不需要管理员权限）"
        & $script:PyExe @($script:PyPre + @('-m', 'pip', 'install', '--user', '--disable-pip-version-check', 'requests', 'pycryptodome'))
    }
    if (Test-Deps) {
        Write-Ok "依赖安装完成"
    } else {
        Write-Bad "依赖仍然缺失，请手动执行：python -m pip install requests pycryptodome"
    }
}

# ---------------------------------------------------------------- 3. .env
Write-Step "3/5 邮件配置（.env）"
$envPath = Join-Path $root '.env'
$envSample = Join-Path $root '.env.example'
$mailReady = $false
if (Test-Path $envPath) {
    Write-Ok "已存在 .env（不覆盖）"
    $envText = Get-Content $envPath -Raw -Encoding UTF8
    if ($envText -match 'your_name@126\.com|your_authorization_code|you@example\.com') {
        Write-Warn2 "检测到占位符未替换，邮件日报暂时发不出去（签到本身不受影响）"
    } else {
        $mailReady = $true
    }
} elseif ($DryRun -or $Check) {
    Write-Warn2 ".env 不存在（本次不创建）"
} elseif (Test-Path $envSample) {
    Copy-Item $envSample $envPath
    Write-Ok "已从 .env.example 生成 .env"
    Write-Info "下一步：编辑 .env，填 MAIL_HOST / MAIL_USER / MAIL_PASS（邮箱授权码）/ MAIL_TO"
    Write-Info "不发邮件也能用：跑签到脚本时加 --no-mail，或直接不发信任务。"
} else {
    Write-Warn2 "没有找到 .env.example，跳过"
}

# ---------------------------------------------------------------- 4. 客户端与账号
Write-Step "4/5 检查客户端数据与账号"
$wbAcc = Join-Path $root 'workbuddy\accounts.json'
$traeAcc = Join-Path $root 'trae\accounts.json'
$hasWb = Test-Path $wbAcc
$hasTrae = Test-Path $traeAcc
if ($hasWb) { Write-Ok "WorkBuddy 账号文件已存在" }
else { Write-Warn2 "没有 workbuddy\accounts.json —— 先运行 .\workbuddy\workbuddy.bat --watch 30 并登录客户端" }
if ($hasTrae) { Write-Ok "Trae 账号文件已存在" }
else { Write-Warn2 "没有 trae\accounts.json —— 先运行 .\trae\trae.bat --login" }

# ---------------------------------------------------------------- 5. 计划任务
Write-Step "5/5 计划任务"
$taskSpecs = @(
    @{ Name = 'WorkBuddy每日签到'; At = '10:00'; Script = 'workbuddy\checkin_workbuddy.py'; Extra = @() },
    @{ Name = 'TraeCN每日签到';    At = '10:30'; Script = 'trae\checkin_trae.py';           Extra = @() },
    @{ Name = 'WorkBuddy每日补签'; At = '15:00'; Script = 'workbuddy\checkin_workbuddy.py'; Extra = @() },
    @{ Name = 'TraeCN每日补签';    At = '15:30'; Script = 'trae\checkin_trae.py';           Extra = @() },
    @{ Name = '签到日报';          At = '16:10'; Script = 'send_mail.py';                   Extra = @('--mail-only') }
)

if ($RegisterTasks -and -not ($hasWb -or $hasTrae)) {
    # 没有账号就注册，等于每天定时静默失败：用户第二天看到"没签到"，只会得出"这工具坏了"
    Write-Bad "还没有任何账号文件，注册定时任务会每天静默失败，已跳过。"
    Write-Info "先加账号：.\workbuddy\workbuddy.bat --watch 30（登录客户端）或 .\trae\trae.bat --login"
    Write-Info "加完账号再执行一次：.\install.ps1 -RegisterTasks"
    $RegisterTasks = $false
}
if ($RegisterTasks -and -not $mailReady) {
    # 邮件没配好就注册发信任务，会每天失败一次，且日志被清空的假象更误导
    $taskSpecs = @($taskSpecs | Where-Object { $_.Name -ne '签到日报' })
    Write-Warn2 "邮件未配置好，本次不注册「签到日报」任务（签到任务不受影响）"
}

if (-not $RegisterTasks) {
    Write-Warn2 "未注册（这是可选项，需要时加 -RegisterTasks）"
    Write-Info "注册后的效果：每天 10:00 / 10:30 签到，15:00 / 15:30 补签，16:10 发日报。"
} elseif ($DryRun) {
    foreach ($t in $taskSpecs) { Write-Info "将注册：$($t.Name) @ $($t.At) → $($t.Script)" }
} else {
    # 用与当前 Python 同目录的 pythonw.exe：无控制台窗口，计划任务里更干净
    $pyw = ''
    $cand = Join-Path (Split-Path -Parent $script:PyExe) 'pythonw.exe'
    if (Test-Path $cand) { $pyw = $cand }
    if (-not $pyw) {
        $g = Get-Command pythonw.exe -ErrorAction SilentlyContinue
        if ($g) { $pyw = $g.Source }
    }
    if (-not $pyw) {
        $pyw = $script:PyExe
        Write-Warn2 "没找到 pythonw.exe，任务里会用 python.exe（会弹控制台窗口）"
    }

    # 同名任务会被 -Force 覆盖（可反复执行）；名字不同的同类任务不会被覆盖，
    # 会和本脚本注册的任务一起跑，导致同一天签两遍——先提示出来，不擅自删除。
    $existing = Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskName -match '签到|checkin' }
    $ours = $taskSpecs | ForEach-Object { $_.Name }
    $extra = $existing | Where-Object { $ours -notcontains $_.TaskName }
    if ($extra) {
        Write-Warn2 "检测到 $($extra.Count) 个名字不同的同类任务（不会被覆盖，可能重复执行）："
        foreach ($e in $extra) { Write-Info " - $($e.TaskName)" }
        Write-Info '确认不需要后手动删除：Unregister-ScheduledTask -TaskName <名字> -Confirm:$false'
    }

    foreach ($t in $taskSpecs) {
        $scriptPath = Join-Path $root $t.Script
        $argLine = '"' + $scriptPath + '"'
        if ($t.Extra.Count -gt 0) { $argLine = $argLine + ' ' + ($t.Extra -join ' ') }

        $action = New-ScheduledTaskAction -Execute $pyw -Argument $argLine -WorkingDirectory $root
        $trigger = New-ScheduledTaskTrigger -Daily -At $t.At
        # StartWhenAvailable：错过的时间点（笔记本休眠/关机）在下次可用时补跑
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
                                                 -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 1)
        try {
            Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
                                   -Settings $settings -Description 'checkin 自动签到' -Force | Out-Null
            Write-Ok "$($t.Name) @ $($t.At)"
        } catch {
            Write-Bad "$($t.Name) 注册失败：$($_.Exception.Message)"
            Write-Info "若提示权限不足，改用「以管理员身份运行 PowerShell」重跑本脚本；否则按 README 的手动命令注册。"
        }
    }
}

# ---------------------------------------------------------------- 收尾
Write-Host ""
Write-Host "------------------------------------------------------------" -ForegroundColor DarkGray
if ($Check -or $DryRun) {
    Write-Host "检查结束，未改动任何文件。" -ForegroundColor Yellow
} else {
    # 刻意不写"接下来三步"：满屏绿勾最容易让人以为装完了，第二天没签到就成了负评。
    # 这里逐项列出还没做的，缺哪项一眼能看到。
    $done = {
        param($ok)
        if ($ok) { return '[x]' }
        return '[ ]'
    }
    Write-Host "安装状态" -ForegroundColor White
    Write-Host "  [x] Python $ver 与依赖"
    Write-Host "  $(& $done $mailReady) 邮件配置（.env 填 MAIL_USER / MAIL_PASS / MAIL_TO）"
    Write-Host "  $(& $done $hasWb) WorkBuddy 账号    $(& $done $hasTrae) Trae 账号"
    Write-Host "  $(& $done $RegisterTasks) 计划任务"

    $todo = @()
    if (-not $mailReady) { $todo += "编辑 .env（不收信可跳过）" }
    if (-not ($hasWb -or $hasTrae)) { $todo += "添加账号：.\workbuddy\workbuddy.bat --watch 30  或  .\trae\trae.bat --login" }
    $todo += "手动试跑一次：.\workbuddy\workbuddy.bat --no-delay  和  .\trae\trae.bat --no-delay"
    if (-not $RegisterTasks) { $todo += "注册定时：.\install.ps1 -RegisterTasks" }

    Write-Host ""
    Write-Host "还差这几步：" -ForegroundColor White
    $i = 1
    foreach ($t in $todo) { Write-Host "  $i) $t"; $i++ }
    Write-Host ""
    Write-Host "验收标准：试跑输出「退出码 0」才算装好（有绿勾不等于装完）。" -ForegroundColor Green
}
Write-Host "前提提醒：这台电脑每天要开着。关机期间不跑，休眠错过的会在下次开机时补跑。" -ForegroundColor Yellow
Write-Host ""
