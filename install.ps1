#requires -Version 5.1
[CmdletBinding()]
param([switch]$NoShortcut)

$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
$checkVersion = 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    if (Test-Path -LiteralPath $venv) {
        throw '已存在不完整的 .venv。请先检查并移走旧环境，再重新安装。'
    }
    foreach ($name in @('py.exe', 'python.exe')) {
        $executable = Get-Command -Name $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $executable) { continue }
        $options = @()
        if ($name -eq 'py.exe') { $options = @('-3') }
        & $executable.Source @options -I -c $checkVersion
        if ($LASTEXITCODE -ne 0) { continue }
        & $executable.Source @options -I -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw '创建虚拟环境失败。' }
        break
    }
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw '未找到 Python 3.11 或更高版本。请安装 Python 并确保 py 或 python 命令可用。'
}
& $python -I -c $checkVersion
if ($LASTEXITCODE -ne 0) { throw '请使用 Python 3.11 或更高版本创建 .venv。' }
& $python -I -m pip install --no-input --disable-pip-version-check -r $requirements
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败。请检查网络连接和 pip 配置。' }
& $python -I -B (Join-Path $PSScriptRoot 'scripts/build_host.py')
if ($LASTEXITCODE -ne 0) { throw 'WebView2 桌面组件构建失败，请检查 NuGet 网络或使用预编译的便携版。' }
& (Join-Path $PSScriptRoot 'start.ps1') -Check

if (-not $NoShortcut) {
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    $pythonw = Join-Path $venv 'Scripts\pythonw.exe'
    $arguments = '-I "{0}"' -f (Join-Path $PSScriptRoot 'monitor.py')
    $icon = (Join-Path $PSScriptRoot 'codex-monitor.ico') + ',0'
    $legacyIcon = Join-Path $env:SystemRoot 'System32\perfmon.exe'
    $shell = New-Object -ComObject WScript.Shell
    for ($number = 1; ; $number++) {
        $name = if ($number -eq 1) { 'Codex Monitor.lnk' } else { "Codex Monitor ($number).lnk" }
        $shortcutPath = Join-Path $desktop $name
        if (Test-Path -LiteralPath $shortcutPath) {
            $existing = $shell.CreateShortcut($shortcutPath)
            if ($existing.TargetPath -eq $pythonw -and $existing.Arguments -ceq $arguments) {
                # Only replace an unset icon or the previous installer default.
                $oldIcon = [Environment]::ExpandEnvironmentVariables([string]$existing.IconLocation)
                $oldIcon = ($oldIcon -replace ',\s*0\s*$', '').Trim().Trim('"')
                if (-not $oldIcon -or $oldIcon -eq $legacyIcon) {
                    $existing.IconLocation = $icon
                    $existing.Save()
                }
                break
            }
            continue
        }
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $pythonw
        $shortcut.Arguments = $arguments
        $shortcut.WorkingDirectory = $PSScriptRoot
        $shortcut.Description = 'Codex Monitor'
        $shortcut.IconLocation = $icon
        $shortcut.Save()
        break
    }
    Write-Output "桌面快捷方式已就绪：$name"
}
Write-Output '安装完成。运行 .\start.ps1 即可打开 Codex Monitor。'
