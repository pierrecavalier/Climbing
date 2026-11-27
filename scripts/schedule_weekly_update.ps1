# Register (or update) the weekly database update in the Windows Task Scheduler.
#
#   powershell -ExecutionPolicy Bypass -File scripts\schedule_weekly_update.ps1
#
# The task runs the `climbing-update` command every Monday at 08:00 for the
# current user. If the computer is off at that time, it runs as soon as possible
# after the next logon (StartWhenAvailable), once the network is up.
# Remove it with:  Unregister-ScheduledTask -TaskName "Climbing weekly update"

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
# A console window shows the progress for the ~2 minutes of the update.
# The command is installed by `uv sync` (see [project.scripts] in pyproject.toml),
# so the task does not depend on where the code lives inside the package.
$command = Join-Path $root ".venv\Scripts\climbing-update.exe"
if (-not (Test-Path $command)) { throw "Command not found: $command (run 'uv sync' first)" }

$action = New-ScheduledTaskAction -Execute $command `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At "08:00"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)

Register-ScheduledTask -TaskName "Climbing weekly update" -Force `
    -Description "Weekly update of the Climbing database (reports in $root\logs)" `
    -Action $action -Trigger $trigger -Settings $settings | Out-Null

Get-ScheduledTask -TaskName "Climbing weekly update" | Get-ScheduledTaskInfo |
    Select-Object TaskName, NextRunTime
