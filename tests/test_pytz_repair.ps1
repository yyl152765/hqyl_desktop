param(
    [Parameter(Mandatory = $true)][string]$ReferenceExe,
    [Parameter(Mandatory = $true)][string]$WorkDirectory,
    [Parameter(Mandatory = $true)][string]$ArchiveInspector,
    [Parameter(Mandatory = $true)][string]$PytzBuildExe
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\scripts\repair_pytz_residue.ps1') -InspectorPath $ArchiveInspector
# Filesystem cases use a stub; the real installed self-check is verified separately.
function Invoke-InstalledSelfCheck { return '1.0.18' }
if (Test-Path -LiteralPath $WorkDirectory) { throw 'Test directory must be new.' }
New-Item -ItemType Directory -Path $WorkDirectory | Out-Null

function Assert([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function New-Case([string]$Name, [bool]$MatchingExe = $true) {
    $Dir = Join-Path $WorkDirectory $Name
    New-Item -ItemType Directory -Path (Join-Path $Dir '_internal\pytz\zoneinfo\Asia') -Force | Out-Null
    if ($MatchingExe) { Copy-Item -LiteralPath $ReferenceExe -Destination (Join-Path $Dir 'HQYLAutomation.exe') }
    else { Set-Content -LiteralPath (Join-Path $Dir 'HQYLAutomation.exe') -Value 'different build' }
    Set-Content -LiteralPath (Join-Path $Dir '_internal\pytz\zoneinfo\Asia\Shanghai') -Value 'timezone fixture'
    Set-Content -LiteralPath (Join-Path $Dir 'settings.json') -Value '{"fixture":"preserve"}'
    return $Dir
}
function Assert-Rejected([string]$Dir) {
    $Rejected = $false
    try { Invoke-PytzRepair $Dir | Out-Null } catch { $Rejected = $true }
    Assert $Rejected 'Unsafe/unexpected installation was accepted.'
    Assert (Test-Path -LiteralPath (Join-Path $Dir '_internal\pytz\zoneinfo\Asia\Shanghai')) 'Rejected operation changed original data.'
}

$Good = New-Case 'matching build'
$ConfigHash = (Get-FileHash -LiteralPath (Join-Path $Good 'settings.json')).Hash
$ExeHash = (Get-FileHash -LiteralPath (Join-Path $Good 'HQYLAutomation.exe')).Hash
$DataHash = (Get-FileHash -LiteralPath (Join-Path $Good '_internal\pytz\zoneinfo\Asia\Shanghai')).Hash
$Result = Invoke-PytzRepair $Good
Assert ($Result.Status -eq 'repaired') 'Matching residue was not repaired.'
Assert (-not (Test-Path -LiteralPath (Join-Path $Good '_internal\pytz'))) 'Original namespace remains.'
Assert ((Get-FileHash -LiteralPath (Join-Path $Result.Backup 'zoneinfo\Asia\Shanghai')).Hash -eq $DataHash) 'Backup data changed.'
Assert ((Get-FileHash -LiteralPath (Join-Path $Good 'settings.json')).Hash -eq $ConfigHash) 'Configuration changed.'
Assert ((Get-FileHash -LiteralPath (Join-Path $Good 'HQYLAutomation.exe')).Hash -eq $ExeHash) 'Executable changed.'
Assert ((Invoke-PytzRepair $Good).Status -eq 'already_absent') 'Repeat invocation is not safe.'
Assert-Rejected (New-Case 'other build' $false)
$HasCode = New-Case 'unexpected code'
Set-Content -LiteralPath (Join-Path $HasCode '_internal\pytz\__init__.py') -Value 'do not touch'
Assert-Rejected $HasCode
$BadBackup = New-Case 'invalid backup location'
Set-Content -LiteralPath (Join-Path $BadBackup 'repair_backups') -Value 'existing file'
Assert-Rejected $BadBackup
$OtherHash = New-Case 'same module layout with different hash'
$Stream = [IO.File]::Open((Join-Path $OtherHash 'HQYLAutomation.exe'), [IO.FileMode]::Append)
try { $Stream.WriteByte(0) } finally { $Stream.Dispose() }
Assert ((Invoke-PytzRepair $OtherHash).Status -eq 'repaired') 'Safe matching structure with different hash was rejected.'
$NeedsPytz = New-Case 'complete pytz dependency'
Copy-Item -LiteralPath $PytzBuildExe -Destination (Join-Path $NeedsPytz 'HQYLAutomation.exe') -Force
Assert-Rejected $NeedsPytz
$Rollback = New-Case 'failed startup rollback'
function Invoke-InstalledSelfCheck { throw 'Simulated startup failure' }
Assert-Rejected $Rollback
Assert ((Get-ChildItem -LiteralPath (Join-Path $Rollback 'repair_backups') -Directory).Count -eq 0) 'Failed repair left the original directory in backup.'
Write-Host 'PASS: backup integrity; configuration/executable preservation; repeat invocation; malformed build rejection; unexpected contents rejection; invalid backup rejection; different hash accepted by structure; genuine pytz dependency protected; startup failure rollback.'
