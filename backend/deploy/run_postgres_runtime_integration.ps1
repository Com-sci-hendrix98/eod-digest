[CmdletBinding()]
param(
    [switch]$OfflineTest,
    [string]$ToolDirectory
)
$ErrorActionPreference = 'Stop'

function Test-IntegrationResult {
    param([int]$ExitCode, [string]$Output)
    return ($ExitCode -eq 0 -and
        $Output -match '(?m)^RUNTIME_POSTGRES_INTEGRATION=PASS$' -and
        $Output -match '(?m)^MIGRATIONS_INVOKED=FALSE LLM_CALLS=0$' -and
        $Output -match '(?m)^RUNTIME_INTEGRATION_CREDENTIAL_ENV_CLEARED=True$')
}

if ($OfflineTest) {
    $pass = "RUNTIME_POSTGRES_INTEGRATION=PASS`nMIGRATIONS_INVOKED=FALSE LLM_CALLS=0`nRUNTIME_INTEGRATION_CREDENTIAL_ENV_CLEARED=True"
    $fail = "RUNTIME_POSTGRES_INTEGRATION=STOP ID=INTEGRATION_TEST_FAILED`nRUNTIME_INTEGRATION_CREDENTIAL_ENV_CLEARED=True"
    if (-not (Test-IntegrationResult 0 $pass)) { throw 'OFFLINE_INTEGRATION_PASS_CASE_FAILED' }
    if (Test-IntegrationResult 1 $fail) { throw 'OFFLINE_INTEGRATION_FAILURE_ACCEPTED' }
    if (Test-IntegrationResult 0 ($pass -replace 'MIGRATIONS_INVOKED=FALSE','MIGRATIONS_INVOKED=TRUE')) {
        throw 'OFFLINE_INTEGRATION_MIGRATION_MARKER_IGNORED'
    }
    Write-Output 'POWERSHELL_RUNTIME_INTEGRATION_GATE=PASS CASES=3 LIVE_CALLS=0'
    exit 0
}

$toolRoot = if ($ToolDirectory) { (Resolve-Path -LiteralPath $ToolDirectory).Path } else { $PSScriptRoot }
$python = Join-Path $env:TEMP 'eod-phase4i-final-backend-py31210\Scripts\python.exe'
$runner = Join-Path $toolRoot 'run_postgres_runtime_integration.py'
$test = Join-Path (Split-Path -Parent $toolRoot) 'tests\test_postgres_optional.py'
$ca = Join-Path $env:LOCALAPPDATA 'EODDigest\supabase-ca.crt'
$secureRuntime = $null
$runtimeBstr = [IntPtr]::Zero
$runtimePassword = $null
$json = $null
$previous = @{}
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'PYTHON_31210_TEST_ENV_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) { throw 'INTEGRATION_RUNNER_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $test -PathType Leaf)) { throw 'INTEGRATION_TEST_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $ca -PathType Leaf)) { throw 'SUPABASE_CA_NOT_FOUND' }
    $version = & $python -c "import sys;print('.'.join(map(str,sys.version_info[:3])))"
    if ($LASTEXITCODE -ne 0 -or $version.Trim() -ne '3.12.10') { throw 'PYTHON_VERSION_MISMATCH' }
    $psycopgVersion = & $python -c "import psycopg;print(psycopg.__version__)"
    if ($LASTEXITCODE -ne 0 -or $psycopgVersion.Trim() -ne '3.3.10') { throw 'LOCKED_PSYCOPG_VERSION_MISMATCH' }

    foreach ($name in @('PYTHON_DOTENV_DISABLED','EOD_DATABASE_CA_FILE','PYTHONPATH')) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name,'Process')
    }
    $env:PYTHON_DOTENV_DISABLED = '1'
    $env:EOD_DATABASE_CA_FILE = $ca
    $env:PYTHONPATH = Split-Path -Parent $toolRoot

    # Local interpreter, locked dependency and CA checks are complete before prompting.
    $secureRuntime = Read-Host 'Restricted eod_digest_runtime password' -AsSecureString
    $runtimeBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureRuntime)
    $runtimePassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($runtimeBstr)
    if ($runtimePassword.Length -lt 32) { throw 'RUNTIME_PASSWORD_TOO_WEAK' }
    $json = ConvertTo-Json -InputObject @{runtime_password=$runtimePassword} -Compress
    $output = @($json | & $python $runner 2>&1)
    $exitCode = $LASTEXITCODE
    $runtimePassword = $null
    $json = $null
    $safeOutput = $output -join "`n"
    if (-not (Test-IntegrationResult $exitCode $safeOutput)) {
        $safeFailure = [regex]::Match($safeOutput,'(?m)^RUNTIME_POSTGRES_INTEGRATION=STOP ID=[A-Z0-9_]+(?: STAGE=[A-Za-z0-9_]+)? ERROR_CLASS=[A-Za-z0-9_]+ LINE=[0-9]+$')
        if ($safeFailure.Success) { Write-Output $safeFailure.Value }
        else { Write-Output 'RUNTIME_POSTGRES_INTEGRATION=STOP ID=INTEGRATION_RUNNER_FAILED' }
        throw 'RUNTIME_POSTGRES_INTEGRATION_FAILED'
    }
    Write-Output $safeOutput
} catch {
    Write-Output ('RUNTIME_POSTGRES_INTEGRATION=STOP ID=' + $_.Exception.Message)
    exit 1
} finally {
    if ($runtimeBstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($runtimeBstr) }
    if ($secureRuntime) { $secureRuntime.Dispose() }
    $runtimePassword = $null
    $json = $null
    foreach ($name in @('PYTHON_DOTENV_DISABLED','EOD_DATABASE_CA_FILE','PYTHONPATH')) {
        if ($previous.ContainsKey($name) -and $null -ne $previous[$name]) {
            [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process')
        } else {
            [Environment]::SetEnvironmentVariable($name,$null,'Process')
        }
    }
}
