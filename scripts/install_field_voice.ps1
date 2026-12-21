# Optional, application-local Windows x64 runtime for live field calls.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$target = Join-Path $root 'local/fieldcall/qwen'
$source = Join-Path $PSScriptRoot 'field-voice'
$node = Join-Path $target 'node_modules/node-win-x64/bin/node.exe'
$gateway = Join-Path $target 'node_modules/qwen-audio-agent/server/src/index.mjs'
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required.' }
New-Item -ItemType Directory -Force -Path $target | Out-Null
$locked = (Test-Path -LiteralPath (Join-Path $target 'package-lock.json')) -and
    ((Get-FileHash -LiteralPath (Join-Path $target 'package-lock.json')).Hash -eq
    (Get-FileHash -LiteralPath (Join-Path $source 'package-lock.json')).Hash)
if (-not ($locked -and (Test-Path -LiteralPath $node) -and (Test-Path -LiteralPath $gateway))) {
    if (Get-Process -Name 'node' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $node }) {
        throw 'End the active Freefall voice call before updating.'
    }
    $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
    foreach ($file in 'package.json','package-lock.json') {
        Copy-Item -LiteralPath (Join-Path $source $file) -Destination $target
    }
    & $npm ci --prefix $target --ignore-scripts --no-audit --no-fund --prefer-offline --loglevel=error
    if ($LASTEXITCODE -ne 0) { throw 'Local voice dependency installation failed.' }
}
& $node --check $gateway
if ($LASTEXITCODE -ne 0) { throw 'Gateway validation failed.' }
Write-Output 'Freefall field voice installed in local/fieldcall/qwen.'
