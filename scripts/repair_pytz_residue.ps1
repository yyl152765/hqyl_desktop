param([string]$InstallDirectory = '', [string]$InspectorPath = '')

$ErrorActionPreference = 'Stop'
if (-not $InspectorPath) { $InspectorPath = Join-Path $PSScriptRoot 'Inspect-Pyz.exe' }
$script:RepairDiagnostic = @{ tool_version = 2; status = 'checking' }

function Get-PytzInspection([string]$Exe) {
    if (-not (Test-Path -LiteralPath $InspectorPath -PathType Leaf)) {
        throw '缺少 Inspect-Pyz.exe，请完整解压新版修复包后重试。'
    }
    $Raw = & $InspectorPath $Exe
    $Code = $LASTEXITCODE
    $Inspection = ($Raw -join "`n") | ConvertFrom-Json
    $script:RepairDiagnostic['inspection'] = $Inspection
    if ($Code -ne 0 -or -not $Inspection.ok) {
        throw ('无法识别所选程序，未修改文件。检查结果：' + $Inspection.error)
    }
    return $Inspection
}

function Invoke-InstalledSelfCheck([string]$Exe, [string]$Report, [string]$ExpectedHash) {
    $Process = Start-Process -FilePath $Exe -WorkingDirectory (Split-Path -Parent $Exe) -ArgumentList @('--self-check', ('"--self-check-report=' + $Report + '"')) -WindowStyle Hidden -PassThru
    if (-not $Process.WaitForExit(60000)) {
        $Process.Kill()
        $Process.WaitForExit()
        throw '启动自检超时。'
    }
    if ($Process.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $Report -PathType Leaf)) {
        throw '启动自检未通过，可能还存在其他依赖问题。'
    }
    $Check = Get-Content -LiteralPath $Report -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($Check.status -ne 'passed' -or $Check.executable.sha256 -ine $ExpectedHash) {
        throw '启动自检结果与所选程序不一致。'
    }
    return $Check.version
}

function Assert-RealDirectory([string]$Path) {
    $Item = Get-Item -LiteralPath $Path -Force
    if (-not $Item.PSIsContainer -or ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "目录不是普通文件夹，已停止：$Path"
    }
}

function Invoke-PytzRepair([string]$Directory) {
    $InstallRoot = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $Directory).Path).TrimEnd('\')
    Assert-RealDirectory $InstallRoot
    $Exe = Join-Path $InstallRoot 'HQYLAutomation.exe'
    $ExeItem = Get-Item -LiteralPath $Exe -Force
    if ($ExeItem.PSIsContainer -or ($ExeItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw '请选择普通安装目录中的 HQYLAutomation.exe。'
    }
    $Inspection = Get-PytzInspection $Exe
    if ($Inspection.has_pytz_modules) {
        throw '所选程序仍包含完整 pytz 模块，不符合本次残留目录故障，未修改文件。请确认选择的是实际报错的程序。'
    }
    if (-not $Inspection.eligible) {
        throw '所选程序不支持本工具需要的启动自检，未修改文件。'
    }
    foreach ($Running in @(Get-Process -Name HQYLAutomation -ErrorAction SilentlyContinue)) {
        try { $RunningPath = $Running.Path } catch { $RunningPath = '' }
        if (-not $RunningPath -or $RunningPath -ieq $Exe) {
            throw '请先关闭软件和报错窗口，再重新运行修复工具。'
        }
    }
    $Internal = Join-Path $InstallRoot '_internal'
    Assert-RealDirectory $Internal
    $Source = Join-Path $Internal 'pytz'
    if (-not (Test-Path -LiteralPath $Source)) {
        return [PSCustomObject]@{ Status = 'already_absent'; Backup = ''; InstallRoot = $InstallRoot }
    }
    Assert-RealDirectory $Source
    foreach ($Child in @(Get-ChildItem -LiteralPath $Source -Force)) {
        if ($Child.Name -ne 'zoneinfo' -or -not $Child.PSIsContainer) {
            throw 'pytz 目录包含其他内容，不符合本次残留目录特征，未修改文件。'
        }
    }
    # Inspect without traversing junctions or symbolic links.
    $Pending = New-Object 'System.Collections.Generic.Stack[string]'
    $Pending.Push($Source)
    while ($Pending.Count -gt 0) {
        $Current = $Pending.Pop()
        Assert-RealDirectory $Current
        foreach ($Child in @(Get-ChildItem -LiteralPath $Current -Force)) {
            if ($Child.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'pytz 目录包含链接，已停止，未修改文件。'
            }
            if ($Child.PSIsContainer) { $Pending.Push($Child.FullName) }
        }
    }
    $BackupRoot = Join-Path $InstallRoot 'repair_backups'
    if (Test-Path -LiteralPath $BackupRoot) { Assert-RealDirectory $BackupRoot }
    $Backup = Join-Path $BackupRoot ('pytz_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '_' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    $Prefix = $InstallRoot + '\'
    foreach ($Target in @($Source, $BackupRoot, $Backup)) {
        $Absolute = [IO.Path]::GetFullPath($Target)
        if (-not $Absolute.StartsWith($Prefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw '备份路径不在安装目录内，已停止。'
        }
    }
    if (Test-Path -LiteralPath $Backup) { throw '备份目录已存在，已停止。' }
    if ((Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash -ine $Inspection.sha256) {
        throw '程序文件在检查期间发生变化，已停止。'
    }
    [IO.Directory]::CreateDirectory($BackupRoot) | Out-Null
    Move-Item -LiteralPath $Source -Destination $Backup
    if ((Test-Path -LiteralPath $Source) -or -not (Test-Path -LiteralPath $Backup -PathType Container)) {
        throw '目录移动结果异常，请保留当前文件并联系维护人员。'
    }
    try {
        $Version = Invoke-InstalledSelfCheck $Exe ($Backup + '.self_check.json') $Inspection.sha256
    } catch {
        $Failure = $_.Exception.Message
        if (-not (Test-Path -LiteralPath $Source) -and (Test-Path -LiteralPath $Backup -PathType Container)) {
            Move-Item -LiteralPath $Backup -Destination $Source
            throw ('修复后自检失败，已自动恢复原目录。原因：' + $Failure)
        }
        throw ('自检失败且无法自动恢复，请保留备份目录并联系维护人员：' + $Backup)
    }
    return [PSCustomObject]@{ Status = 'repaired'; Backup = $Backup; InstallRoot = $InstallRoot; Version = $Version }
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        if ([string]::IsNullOrWhiteSpace($InstallDirectory)) {
            Add-Type -AssemblyName System.Windows.Forms
            $Picker = New-Object System.Windows.Forms.OpenFileDialog
            $Picker.Title = '请选择发生报错的软件安装目录中的 HQYLAutomation.exe'
            $Picker.Filter = 'HQYLAutomation.exe|HQYLAutomation.exe'
            $Picker.CheckFileExists = $true
            $Default = Join-Path $env:LOCALAPPDATA 'Programs\HQYLAutomation'
            if (Test-Path -LiteralPath $Default -PathType Container) { $Picker.InitialDirectory = $Default }
            try {
                if ($Picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
                    Write-Host '已取消，未修改文件。'
                    exit 0
                }
                $InstallDirectory = Split-Path -Parent $Picker.FileName
            } finally { $Picker.Dispose() }
        }
        $Result = Invoke-PytzRepair $InstallDirectory
        $script:RepairDiagnostic['status'] = $Result.Status
        if ($Result.Status -eq 'already_absent') {
            Write-Host '未发现 pytz 残留目录，无需执行本项修复。如仍报错，请将完整提示发给维护人员。'
        } else {
            Write-Host ('旧 pytz 数据目录已备份移出，启动自检已通过。程序版本：' + $Result.Version) -ForegroundColor Green
            Write-Host '请重新打开软件。'
            Write-Host ('备份位置：' + $Result.Backup)
            Write-Host '账号配置、业务数据和程序文件均未修改。'
        }
    } catch {
        $script:RepairDiagnostic['status'] = 'stopped'
        $script:RepairDiagnostic['error'] = $_.Exception.Message
        Write-Host ('修复停止：' + $_.Exception.Message) -ForegroundColor Red
        exit 1
    } finally {
        try {
            $DiagnosticFile = Join-Path $PSScriptRoot 'Repair-Diagnostic.json'
            $script:RepairDiagnostic | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $DiagnosticFile -Encoding UTF8
            Write-Host ('诊断结果：' + $DiagnosticFile)
        } catch { Write-Host '无法保存诊断文件，请截图保留本窗口提示。' }
    }
}
