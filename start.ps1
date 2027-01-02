#requires -Version 5.1
[CmdletBinding()]
param([switch]$Check)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$entry = Join-Path $PSScriptRoot 'monitor.py'
foreach ($file in @($python, $pythonw, $entry, 'backend\history.py', 'backend\desktop.py', 'backend\memory_tools.py', 'backend\usage.py', 'backend\tray.py', 'backend\power.py', 'backend\insights.py', 'backend\engineering.py', 'backend\english.py', 'ui\index.html', 'ui\app.js', 'codex-monitor.ico', 'codex-monitor.png', 'icons\tray-running.ico', 'icons\tray-attention.ico', 'icons\tray-failed.ico')) {
    $path = if ([IO.Path]::IsPathRooted($file)) { $file } else { Join-Path $PSScriptRoot $file }
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "缺少 $file。请确认已完整下载仓库，并运行 install.ps1。"
    }
}

if ($Check) {
    # Load the entry point under a different module name so no server is started.
    $probe = "import sys, runpy; sys.exit('Python 3.11+ required') if sys.version_info < (3,11) else None; import psutil, zstandard; runpy.run_path(sys.argv[1], run_name='monitor_check')"
    & $python -I -B -c $probe $entry
    if ($LASTEXITCODE -ne 0) { throw '自检失败，请检查 Python 环境并重新运行 install.ps1。' }
    Write-Output 'Codex Monitor 自检通过。未启动监控服务。'
    return
}

Start-Process -FilePath $pythonw -ArgumentList ('-I "{0}"' -f $entry) -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
