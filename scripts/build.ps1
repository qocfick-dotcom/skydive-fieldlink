# Build only the two Windows targets used by this distribution.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location (Join-Path $root 'clients')
try {
    cargo build --locked --release -p freefall-windows --bin freefall-windows --bin freefall-fixture
    if ($LASTEXITCODE) { throw 'Rust build failed.' }
    $target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { 'target' }
    Copy-Item -LiteralPath (Join-Path $target 'release/freefall-windows.exe') -Destination "$root/adapter/freefall-enhanced.exe"
    Copy-Item -LiteralPath (Join-Path $target 'release/freefall-fixture.exe') -Destination "$root/adapter/freefall-fixture.exe"
} finally {
    Pop-Location
}
