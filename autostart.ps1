#Requires -Version 5.1
<#
.SYNOPSIS
  Oracle DB Tool 开机自启：登录 Windows 后在后台启动服务（无窗口），启动失败写日志。

.DESCRIPTION
  用计划任务的「登录时」触发器直接运行 pythonw.exe run.py --no-browser：
  - pythonw 没有控制台，全程不出现黑窗口；
  - run.py 把启动过程和失败原因写到 logs\oracledb-tool.log；
  - 任务设置为不限运行时长、只允许一个实例、启动失败 1 分钟后重试（最多 3 次）。

.EXAMPLE
  .\autostart.ps1 -Install     注册自启，并立即在后台启动一次
  .\autostart.ps1 -Uninstall   取消自启（正在运行的服务不受影响，停止用 stop.bat）
  .\autostart.ps1 -Status      查看自启是否注册、服务是否在运行、最近日志
#>
param(
    [switch]$Install,
    [switch]$Uninstall,
    [switch]$Status
)

$ErrorActionPreference = "Stop"
$TaskName = "OracleDBTool"
$Root = $PSScriptRoot
$RunPy = Join-Path $Root "run.py"
$LogFile = Join-Path $Root "logs\oracledb-tool.log"
$Url = "http://127.0.0.1:8912/"

function Get-Pythonw {
    $candidates = @()
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    if ($cmd) { $candidates += $cmd.Source }
    $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    if ($pyCmd) { $candidates += (Join-Path (Split-Path -Parent $pyCmd.Source) "pythonw.exe") }
    foreach ($path in $candidates) {
        if ($path -and (Test-Path -LiteralPath $path)) {
            return (Resolve-Path -LiteralPath $path).Path
        }
    }
    throw "找不到 pythonw.exe（Python 没装，或者不在 PATH 里）"
}

function Get-ServiceStatus {
    # WebClient without proxy: a system proxy must never see requests to 127.0.0.1.
    try {
        $wc = New-Object System.Net.WebClient
        $wc.Proxy = $null
        $wc.Encoding = [System.Text.Encoding]::UTF8
        return ($wc.DownloadString($Url + "api/status") | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Format-TaskResult([int64]$Code) {
    switch ($Code) {
        0 { return "成功" }
        267009 { return "正在运行" }
        267011 { return "还没运行过" }
        267014 { return "被手动停止" }
        2147942402 { return "找不到要运行的程序（0x80070002），检查 Python 和 run.py 的路径" }
        default { return ("失败，代码 0x{0:X}，看日志 {1}" -f $Code, $LogFile) }
    }
}

function Install-Autostart {
    if (-not (Test-Path -LiteralPath $RunPy)) { throw "找不到 $RunPy" }
    $pyw = Get-Pythonw
    $py = Join-Path (Split-Path -Parent $pyw) "python.exe"

    # 依赖不全的话登录时会静默失败，安装时先检查一遍。
    $check = Start-Process -FilePath $py -ArgumentList '-c "import fastapi, uvicorn, oracledb, pymysql, psycopg"' `
        -Wait -PassThru -WindowStyle Hidden
    if ($check.ExitCode -ne 0) {
        throw "Python 依赖不完整，先运行：`"$py`" -m pip install -r `"$Root\requirements.txt`""
    }

    $user = "$env:USERDOMAIN\$env:USERNAME"
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$RunPy`" --no-browser" -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $trigger.Delay = "PT10S"
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 1)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Description "登录 Windows 后在后台启动 Oracle DB Tool（$Url），无窗口。日志：$LogFile。取消：$PSCommandPath -Uninstall" `
        -Force | Out-Null

    Write-Host "已注册开机自启：计划任务 $TaskName（登录 Windows 10 秒后在后台启动，无窗口）"
    Write-Host "  程序：$pyw `"$RunPy`" --no-browser"

    if (Get-ServiceStatus) {
        Write-Host "服务已经在运行：$Url"
        return
    }
    Write-Host "现在先在后台启动一次…"
    Start-ScheduledTask -TaskName $TaskName
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        $st = Get-ServiceStatus
        if ($st) {
            Write-Host "已启动：$Url（PID $($st.pid)）"
            return
        }
    }
    Write-Warning "20 秒内没有启动成功，看日志：$LogFile"
}

function Uninstall-Autostart {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Host "没有找到自启任务 $TaskName，无需取消"
        return
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "已取消开机自启（删除了计划任务 $TaskName）"
    Write-Host "正在运行的服务不受影响；要停掉它，运行 stop.bat"
}

function Show-Status {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        $exec = $task.Actions | Select-Object -First 1
        Write-Host "开机自启：已注册（计划任务 $TaskName，$($task.State)）"
        Write-Host "  触发：登录时（$($task.Triggers[0].UserId)）"
        Write-Host "  程序：$($exec.Execute) $($exec.Arguments)"
        Write-Host ("  上次运行：{0}，结果：{1}" -f $info.LastRunTime, (Format-TaskResult $info.LastTaskResult))
    } else {
        Write-Host "开机自启：未注册（安装：autostart.ps1 -Install）"
    }
    $st = Get-ServiceStatus
    if ($st) {
        Write-Host "服务：运行中 $Url（PID $($st.pid)，v$($st.version)）"
    } else {
        Write-Host "服务：没有在运行（启动：双击 start.bat）"
    }
    if (Test-Path -LiteralPath $LogFile) {
        Write-Host "最近日志（$LogFile）："
        Get-Content -LiteralPath $LogFile -Tail 8 -Encoding UTF8 | ForEach-Object { Write-Host "  $_" }
    }
}

if ($Install) {
    Install-Autostart
} elseif ($Uninstall) {
    Uninstall-Autostart
} else {
    Show-Status
}
