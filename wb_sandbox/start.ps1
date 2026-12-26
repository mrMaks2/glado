# Start only the local WB sandbox. No production credentials or services required.
[CmdletBinding()]
param([switch]$Connect, [switch]$ResetPassword)
$ErrorActionPreference = 'Stop'
if ($env:GLADO_PRODUCTION -eq '1' -or $env:WB_SIMULATOR_URL) {
    throw 'Open a separate PowerShell session without production or simulator settings.'
}
$backend = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$frontend = (Resolve-Path (Join-Path $backend '../glado-frontend')).Path
$tools = Join-Path $backend '../.audit-tools'
$python = Join-Path $tools 'commercial-venv/Scripts/python.exe'
$node = Join-Path $tools 'node.exe'
if (!(Test-Path -LiteralPath $python)) { $python = (Get-Command python).Source }
if (!(Test-Path -LiteralPath $node)) { $node = (Get-Command node).Source }
if (!(Test-Path -LiteralPath (Join-Path $frontend 'node_modules/vite/bin/vite.js'))) {
    throw 'Install frontend dependencies with npm ci in glado-frontend.'
}

function Test-GladoSandboxPort([int]$Port) {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Wait-GladoSandbox([int]$Port) {
    for ($i = 0; $i -lt 50; $i++) {
        try {
            $data = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/frontend/bootstrap/" -TimeoutSec 3 -MaximumRedirection 0
            if ($data.availability.official_sandbox -eq $true) { return }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    throw "Cannot verify WB sandbox on local port $Port."
}

$oldTarget = $env:VITE_DEV_PROXY_TARGET
$oldBase = $env:VITE_API_BASE_URL
$oldUtf = $env:PYTHONUTF8
Push-Location $backend
try {
    $env:PYTHONUTF8 = '1'
    $backRunning = Test-GladoSandboxPort 8020
    $frontRunning = Test-GladoSandboxPort 4186
    if ($backRunning) { Wait-GladoSandbox 8020 }
    if ($frontRunning -and !$backRunning) {
        throw 'Port 4186 is busy. Check the existing listener before starting the sandbox.'
    }
    if (!$backRunning) {
        & $python manage.py migrate --noinput --settings=wb_sandbox.settings
        if ($LASTEXITCODE) { throw 'Sandbox migration failed.' }
    }
    $options = @('manage.py', 'setup_wb_sandbox', '--settings=wb_sandbox.settings', '--ensure')
    if ($Connect) { $options += '--connect' }
    if ($ResetPassword) { $options += '--reset-password' }
    & $python @options
    if ($LASTEXITCODE) { throw 'Cannot prepare local account.' }
    if (!$backRunning) {
        Start-Process -FilePath $python -WorkingDirectory $backend -WindowStyle Hidden -ArgumentList 'manage.py runserver 127.0.0.1:8020 --noreload --settings=wb_sandbox.settings'
        Wait-GladoSandbox 8020
    }
    if (!$frontRunning) {
        $env:VITE_DEV_PROXY_TARGET = 'http://127.0.0.1:8020'
        $env:VITE_API_BASE_URL = ''
        Start-Process -FilePath $node -WorkingDirectory $frontend -WindowStyle Hidden -ArgumentList 'node_modules/vite/bin/vite.js --host 127.0.0.1 --port 4186 --strictPort'
    }
    Wait-GladoSandbox 4186
    Write-Output 'GlaDO WB sandbox is ready at http://127.0.0.1:4186/'
} finally {
    $env:VITE_DEV_PROXY_TARGET = $oldTarget
    $env:VITE_API_BASE_URL = $oldBase
    $env:PYTHONUTF8 = $oldUtf
    Pop-Location
}
