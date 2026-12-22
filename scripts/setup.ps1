param([switch]$WithoutUIA, [switch]$Standalone)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    function Install-FreefallEnvironment([string]$Name, [string]$Version, [string]$Requirements) {
        $python = Join-Path $root "$Name/Scripts/python.exe"
        if (-not (Test-Path -LiteralPath $python)) {
            uv venv --python $Version $Name
            if ($LASTEXITCODE) { throw "Cannot create $Name." }
        }
        uv pip install --python $python -r $Requirements
        if ($LASTEXITCODE) { throw "Cannot install $Requirements." }
    }
    $requirements = if ($Standalone) { 'requirements.txt' } else { 'fieldlink/requirements.txt' }
    Install-FreefallEnvironment '.venv' '3.13' $requirements
    if (-not $WithoutUIA) {
        Install-FreefallEnvironment '.venv-uia' '3.14' 'requirements-uia.txt'
        & .\.venv-uia\Scripts\python.exe -I -B -c 'from windows_mcp import uia; print(uia.CacheRequest)'
        if ($LASTEXITCODE) { throw 'Windows UIA worker import failed.' }
    }
    & .\.venv\Scripts\python.exe -I -B -X utf8 scripts\smoke.py
    if ($LASTEXITCODE) { throw 'Offline MCP test failed.' }
    if (-not (Test-Path -LiteralPath 'adapter/freefall-enhanced.exe')) {
        Write-Warning 'Native client missing. Build with scripts/build.ps1 before using window capture.'
    }
    if (-not $Standalone) {
        & .\.venv\Scripts\python.exe -I -B -X utf8 fieldlink\configure.py --mcp-config
        if ($LASTEXITCODE) { throw 'Cannot generate Skydive MCP configuration.' }
        return
    }
    $path = $root.Replace('\','/')
    Write-Output @"

[mcp_servers.freefall]
command = "$path/.venv/Scripts/python.exe"
args = ["-I", "-B", "-X", "utf8", "$path/adapter/codex_freefall.py"]
cwd = "$path"
startup_timeout_sec = 45
tool_timeout_sec = 90

[mcp_servers.freefall.env]
FREEFALL_DECIDER = "local"
"@
} finally {
    Pop-Location
}
