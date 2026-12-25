#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Source,
    [string]$Python = (Get-Command python.exe -ErrorAction Stop).Source,
    [ValidatePattern('^([01]\d|2[0-3]):[0-5]\d$')][string]$At = '08:00',
    [switch]$Register,
    [switch]$Preview
)
$ErrorActionPreference='Stop'
$inputPath=(Resolve-Path -LiteralPath $Source).Path
if (-not (Test-Path -LiteralPath $inputPath -PathType Leaf)) { throw 'CSV file required' }
$arguments='-B -X utf8 -m dwh run "{0}" --db output/daily.sqlite3 --html output/daily.html' -f $inputPath
if ($Preview) {
    [pscustomobject]@{Executable=$Python;Arguments=$arguments;WorkingDirectory=$PSScriptRoot;Daily=$At}
} elseif ($Register) {
    $action=New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $PSScriptRoot
    $trigger=New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($At,'HH:mm',$null))
    $settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'RetailWarehouseDaily' -Trigger $trigger -Action $action -Settings $settings -Description 'Refresh local retail report from a CSV file'
} else {
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $Python -B -X utf8 -m dwh run $inputPath --db output/daily.sqlite3 --html output/daily.html
        if ($LASTEXITCODE -ne 0) {throw 'Warehouse refresh failed'}
    } finally { Pop-Location }
}
