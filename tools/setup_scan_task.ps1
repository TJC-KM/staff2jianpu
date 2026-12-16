# 在 Windows 工作排程器註冊「掃描的譜排隊處理」：每隔一段時間跑一次 scan_queue.py run。
# 電腦關機、睡眠時錯過的那次，開機後會盡快補跑；要登入這個 Windows 帳號才會跑
# （網址、鑰匙、Gmail 密碼存在這個帳號的認證管理員裡）。
#
# 用法（在排程專用的資料夾開 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File tools\setup_scan_task.ps1              每 15 分鐘
#   powershell -ExecutionPolicy Bypass -File tools\setup_scan_task.ps1 -Minutes 30  改成每 30 分鐘
#   powershell -ExecutionPolicy Bypass -File tools\setup_scan_task.ps1 -Hours 6     改成每 6 小時（不常開機的電腦）
#   powershell -ExecutionPolicy Bypass -File tools\setup_scan_task.ps1 -Audiveris D:\Audiveris\Audiveris.exe
#   powershell -ExecutionPolicy Bypass -File tools\setup_scan_task.ps1 -Remove    拿掉
# 沒給 -Audiveris 就依序找：環境變數 AUDIVERIS、預設安裝位置、下載資料夾裡解開的 audiveris-*（版本新的優先）。
# 找到的位置寫進排程的參數；Audiveris 搬家或換版本要重跑一次這個腳本。
param(
    [double]$Minutes = 15,
    [double]$Hours = 0,
    [string]$Audiveris = '',
    [switch]$Remove
)

# New-TimeSpan 的 -Hours、-Minutes 只收整數（0.25 小時會變成 0），用 TimeSpan 換算
if ($Hours -gt 0) {
    $Minutes = $Hours * 60
}
$interval = [TimeSpan]::FromMinutes($Minutes)

$taskName = 'Staff2Jianpu_ScanQueue'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "已拿掉排程「$taskName」"
    exit 0
}

$repo   = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
$pyExe  = Join-Path $repo '.venv\Scripts\pythonw.exe'
$script = Join-Path $repo 'scan_queue.py'
if (-not (Test-Path $pyExe)) {
    Write-Host "找不到 $pyExe：先照 MAINTENANCE.md 建好 .venv、裝好套件"
    exit 1
}

if (-not $Audiveris) {
    $places = @(
        $env:AUDIVERIS,
        'C:\Program Files\Audiveris\Audiveris.exe',
        (Join-Path $env:LOCALAPPDATA 'Programs\Audiveris\Audiveris.exe')
    )
    $unzipped = Get-ChildItem -Path (Join-Path $env:USERPROFILE 'Downloads') -Directory -Filter 'audiveris-*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending
    foreach ($dir in $unzipped) {
        $places += (Join-Path $dir.FullName 'app\Audiveris\Audiveris.exe')
    }
    foreach ($place in $places) {
        if ($place -and (Test-Path $place)) {
            $Audiveris = $place
            break
        }
    }
}
if (-not $Audiveris -or -not (Test-Path $Audiveris)) {
    Write-Host "找不到 Audiveris.exe：先安裝 Audiveris，或用 -Audiveris 指定位置"
    exit 1
}

# pythonw：沒有黑色視窗；-X utf8：中文檔名、訊息不會亂碼
$arguments = '-X utf8 "{0}" run --audiveris "{1}"' -f $script, $Audiveris
$action   = New-ScheduledTaskAction -Execute $pyExe -Argument $arguments -WorkingDirectory $repo
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval $interval
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

Write-Host "已註冊排程「$taskName」：每 $Minutes 分鐘跑一次（第一次在 5 分鐘後）"
Write-Host "Audiveris：$Audiveris"
Write-Host "處理紀錄：$env:LOCALAPPDATA\Staff2Jianpu\scan_queue.log"
Write-Host "馬上跑一次：Start-ScheduledTask -TaskName '$taskName'"
