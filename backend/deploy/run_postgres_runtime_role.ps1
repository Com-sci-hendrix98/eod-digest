[CmdletBinding()]
param(
    [switch]$PreflightOnly,
    [switch]$CreateRoleOnly,
    [switch]$PrivilegeInventoryOnly,
    [switch]$VerifyRuntimeOnly,
    [switch]$OfflineTest,
    [string]$ToolDirectory
)
$ErrorActionPreference = 'Stop'

function Invoke-RoleVerifier {
    param([string]$Python, [string]$Verifier, [string]$Mode, [hashtable]$InputObject)
    $json = ConvertTo-Json -InputObject $InputObject -Compress
    try {
        $output = @($json | & $Python $Verifier $Mode 2>&1)
        $code = $LASTEXITCODE
        return @{ ExitCode=$code; Output=($output -join "`n") }
    } finally { $json = $null }
}

function Test-PreflightResult {
    param([hashtable]$Result)
    return ($Result.ExitCode -eq 0 -and $Result.Output -match '(?m)^RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE$' -and
        $Result.Output -match '(?m)^SCHEMA_SHA256=[0-9a-f]{64}$' -and
        $Result.Output -match '(?m)^MIGRATION_METADATA_SHA256=[0-9a-f]{64}$' -and
        $Result.Output -match '(?m)^PUBLIC_ACL_SHA256=[0-9a-f]{64}$' -and
        $Result.Output -match '(?m)^APPLICATION_ROWS=0$' -and
        $Result.Output -match '(?m)^PUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE$' -and
        $Result.Output -match '(?m)^PUBLIC_PRIVILEGE_CONFLICTS=0$')
}

function Invoke-RoleCreateAfterPreflight {
    param([hashtable]$Result, [scriptblock]$CreateAction)
    if (-not (Test-PreflightResult $Result)) { throw 'ROLE_PREFLIGHT_REQUIRED' }
    return (& $CreateAction)
}

function Test-InventoryResult {
    param([hashtable]$Result)
    return ($Result.ExitCode -eq 0 -and
        $Result.Output -match '(?m)^RUNTIME_PRIVILEGE_INVENTORY=COMPLETE READ_ONLY=TRUE$' -and
        $Result.Output -match '(?m)^RUNTIME_PRIVILEGE_INVENTORY_WRITES=0 ROLE_CREATION_INVOKED=FALSE$')
}

function Test-RuntimeVerificationResult {
    param([hashtable]$Result)
    return ($Result.ExitCode -eq 0 -and
        $Result.Output -match '(?m)^RUNTIME_ROLE_VERIFICATION=PASS READ_ONLY=TRUE$' -and
        $Result.Output -match '(?m)^RUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS$' -and
        $Result.Output -match '(?m)^RUNTIME_ROLE_VERIFICATION_WRITES=0 ROLE_MODIFIED=FALSE$')
}

function Get-SafeVerifierFailure {
    param([string]$Output)
    $match = [regex]::Match($Output,'(?m)^CHECK=FAIL STAGE=[A-Za-z0-9 ,_-]+ ID=[A-Z0-9_]+ ERROR_CLASS=[A-Za-z0-9_]+ LINE=[0-9]+$')
    if ($match.Success) { return $match.Value }
    return 'ID=VERIFIER_DIAGNOSTIC_UNAVAILABLE'
}

function Get-SafeRoleCreationState {
    param([string]$Output)
    $pattern = '(?m)^ROLE_CREATION_STATE=(?:NOT_COMMITTED TRANSACTION_ROLLBACK=CONFIRMED|NOT_COMMITTED TRANSACTION_ROLLBACK=UNVERIFIED ROLE_MAY_EXIST=CHECK_REQUIRED|NOT_COMMITTED TRANSACTION_STARTED=FALSE|COMMIT_OUTCOME_UNCERTAIN ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE|COMMITTED RUNTIME_VERIFICATION=FAILED ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE)$'
    $match = [regex]::Match($Output, $pattern)
    if ($match.Success) { return $match.Value }
    return 'ROLE_CREATION_STATE=UNREPORTED'
}

if ($OfflineTest) {
    $calls = @{ create=0 }
    foreach ($case in @('pass','nonzero','marker_missing','schema_missing','metadata_missing','rows_nonzero','public_conflict','exception_marker_missing')) {
        $calls.create = 0
        $o = switch ($case) {
            'pass' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nSCHEMA_SHA256=$('a'*64)`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
            'nonzero' { "CHECK=FAIL STAGE=role preflight ID=ROLE_EXISTS ERROR_CLASS=CheckFailure LINE=15" }
            'marker_missing' { "SCHEMA_SHA256=$('a'*64)`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
            'schema_missing' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
            'metadata_missing' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nSCHEMA_SHA256=$('a'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
            'rows_nonzero' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nSCHEMA_SHA256=$('a'*64)`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=2`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
            'public_conflict' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nSCHEMA_SHA256=$('a'*64)`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`nPUBLIC_PRIVILEGE_CONFLICTS=1" }
            'exception_marker_missing' { "RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`nSCHEMA_SHA256=$('a'*64)`nMIGRATION_METADATA_SHA256=$('b'*64)`nPUBLIC_ACL_SHA256=$('c'*64)`nAPPLICATION_ROWS=0`nPUBLIC_PRIVILEGE_CONFLICTS=0" }
        }
        $result = @{ExitCode=$(if ($case -eq 'pass') {0} else {1});Output=$o}
        $createAction = { $calls.create++; @{ExitCode=0;Output='RUNTIME_ROLE_CREATION=PASS'} }.GetNewClosure()
        if ($case -eq 'pass') {
            $created = Invoke-RoleCreateAfterPreflight $result $createAction
            if ($created.ExitCode -ne 0) { throw 'OFFLINE_CREATE_POSITIVE_CONTROL_FAILED' }
        } else {
            try { [void](Invoke-RoleCreateAfterPreflight $result $createAction); throw "OFFLINE_UNSAFE_PREFLIGHT_ACCEPTED_$case" }
            catch { if ($_.Exception.Message -ne 'ROLE_PREFLIGHT_REQUIRED') { throw } }
        }
        $expectedCalls = if ($case -eq 'pass') {1} else {0}
        if ($calls.create -ne $expectedCalls) { throw "OFFLINE_ROLE_CREATE_CALL_COUNT_$case" }
    }
    $inventoryCalls = @{ roleCreate=0 }
    foreach ($case in @('inventory_pass','inventory_missing_marker','inventory_nonzero')) {
        $result = switch ($case) {
            'inventory_pass' { @{ExitCode=0;Output="RUNTIME_PRIVILEGE_INVENTORY=COMPLETE READ_ONLY=TRUE`nRUNTIME_PRIVILEGE_INVENTORY_WRITES=0 ROLE_CREATION_INVOKED=FALSE"} }
            'inventory_missing_marker' { @{ExitCode=0;Output='RUNTIME_PRIVILEGE_INVENTORY_WRITES=0 ROLE_CREATION_INVOKED=FALSE'} }
            'inventory_nonzero' { @{ExitCode=1;Output='CHECK=FAIL STAGE=read-only runtime privilege inventory ID=INVENTORY_Q04_QUERY_FAILED ERROR_CLASS=RuntimeError LINE=211'} }
        }
        $accepted = Test-InventoryResult $result
        if (($case -eq 'inventory_pass') -ne $accepted) { throw "OFFLINE_INVENTORY_RESULT_CASE_FAILED_$case" }
        if ($inventoryCalls.roleCreate -ne 0) { throw "OFFLINE_INVENTORY_REACHED_ROLE_CREATION_$case" }
    }
    $runtimePass = @{ExitCode=0;Output="RUNTIME_ROLE_VERIFICATION=PASS READ_ONLY=TRUE`nRUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS`nRUNTIME_ROLE_VERIFICATION_WRITES=0 ROLE_MODIFIED=FALSE"}
    $runtimeFail = @{ExitCode=1;Output='CHECK=FAIL STAGE=connect through runtime login ID=RUNTIME_LOGIN_IDENTITY_MISMATCH ERROR_CLASS=CheckFailure LINE=149'}
    if (-not (Test-RuntimeVerificationResult $runtimePass) -or (Test-RuntimeVerificationResult $runtimeFail)) {
        throw 'OFFLINE_RUNTIME_VERIFICATION_RESULT_FAILED'
    }
    $commaDiagnostic = Get-SafeVerifierFailure 'CHECK=FAIL STAGE=verify target, schema, data and runtime-role safety ID=PUBLIC_DATABASE_PRIVILEGE_CONFLICT ERROR_CLASS=CheckFailure LINE=231'
    $fallbackDiagnostic = Get-SafeVerifierFailure 'unexpected diagnostic text'
    if ($commaDiagnostic -notmatch 'ID=PUBLIC_DATABASE_PRIVILEGE_CONFLICT' -or
        $fallbackDiagnostic -ne 'ID=VERIFIER_DIAGNOSTIC_UNAVAILABLE') { throw 'OFFLINE_SAFE_DIAGNOSTIC_FAILED' }
    $validStates = @(
        'ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=CONFIRMED',
        'ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK=UNVERIFIED ROLE_MAY_EXIST=CHECK_REQUIRED',
        'ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_STARTED=FALSE',
        'ROLE_CREATION_STATE=COMMIT_OUTCOME_UNCERTAIN ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE',
        'ROLE_CREATION_STATE=COMMITTED RUNTIME_VERIFICATION=FAILED ROLE_MAY_EXIST=TRUE NO_AUTOMATIC_RESET=TRUE'
    )
    foreach ($state in $validStates) {
        if ((Get-SafeRoleCreationState $state) -ne $state) { throw 'OFFLINE_CREATE_STATE_ACCEPTANCE_FAILED' }
    }
    if ((Get-SafeRoleCreationState 'ROLE_CREATION_STATE=NOT_COMMITTED TRANSACTION_ROLLBACK_REQUESTED=TRUE') -ne 'ROLE_CREATION_STATE=UNREPORTED') {
        throw 'OFFLINE_CREATE_STATE_LEGACY_OR_UNKNOWN_ACCEPTED'
    }
    Write-Output 'POWERSHELL_PREFLIGHT_GATE=PASS CASES=8 PUBLIC_EXCEPTIONS_REQUIRED=TRUE FAILED_PREFLIGHT_ROLE_CREATION=0'
    Write-Output 'POWERSHELL_INVENTORY_GATE=PASS CASES=3 ROLE_CREATION_INVOKED=FALSE'
    Write-Output 'POWERSHELL_RUNTIME_VERIFY_GATE=PASS READ_ONLY=TRUE'
    Write-Output 'POWERSHELL_DIAGNOSTICS=PASS COMMA_STAGE=SUPPORTED FALLBACK_ID=VERIFIER_DIAGNOSTIC_UNAVAILABLE'
    Write-Output 'POWERSHELL_CREATE_STATE_DIAGNOSTICS=PASS CASES=6 ROLLBACK_CONFIRMATION_DISTINGUISHED=TRUE'
    exit 0
}

$modeCount = 0
if ($PreflightOnly) { $modeCount++ }
if ($CreateRoleOnly) { $modeCount++ }
if ($PrivilegeInventoryOnly) { $modeCount++ }
if ($VerifyRuntimeOnly) { $modeCount++ }
if ($modeCount -ne 1) {
    Write-Output 'RUNTIME_ROLE_SETUP=STOP ID=SELECT_EXACTLY_ONE_MODE'
    exit 2
}

$toolRoot = if ($ToolDirectory) { (Resolve-Path -LiteralPath $ToolDirectory).Path } else { $PSScriptRoot }
$python = Join-Path $env:TEMP 'eod-phase4i-final-backend-py31210\Scripts\python.exe'
$verifier = Join-Path $toolRoot 'verify_postgres_runtime_role.py'
$ca = Join-Path $env:LOCALAPPDATA 'EODDigest\supabase-ca.crt'
$previous = @{}
$secureOwner = $null; $secureRuntime = $null; $ownerBstr = [IntPtr]::Zero; $runtimeBstr = [IntPtr]::Zero
$ownerPassword = $null; $runtimePassword = $null; $success = $false; $previousOutputEncoding = $OutputEncoding
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'PYTHON_31210_TEST_ENV_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $verifier -PathType Leaf)) { throw 'RUNTIME_ROLE_VERIFIER_NOT_FOUND' }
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
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)

    if ($VerifyRuntimeOnly) {
        $secureRuntime = Read-Host 'Existing eod_digest_runtime password' -AsSecureString
        $runtimeBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureRuntime)
        $runtimePassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($runtimeBstr)
        $verified = Invoke-RoleVerifier $python $verifier 'verify' @{runtime_password=$runtimePassword}
        $runtimePassword = $null
        if (-not (Test-RuntimeVerificationResult $verified)) {
            $diag = Get-SafeVerifierFailure ([string]$verified.Output)
            throw ("RUNTIME_VERIFICATION_FAILED EXIT={0} DIAGNOSTIC={1}" -f $verified.ExitCode,$diag)
        }
        Write-Output $verified.Output
        $success = $true
        return
    }

    # Only SecureString prompting occurs before the read-only preflight.
    $secureOwner = Read-Host 'Supabase database owner password' -AsSecureString
    $ownerBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureOwner)
    $ownerPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ownerBstr)
    if ($PrivilegeInventoryOnly) {
        $inventory = Invoke-RoleVerifier $python $verifier 'inventory' @{owner_password=$ownerPassword}
        $ownerPassword = $null
        if (-not (Test-InventoryResult $inventory)) {
            $diag = Get-SafeVerifierFailure ([string]$inventory.Output)
            $detailMatch = [regex]::Match([string]$inventory.Output,'(?m)^SAFE_DETAIL=[A-Za-z0-9_.,:;=-]{1,900}$')
            $detail = if ($detailMatch.Success) {$detailMatch.Value} else {'SAFE_DETAIL=NONE'}
            throw ("PRIVILEGE_INVENTORY_FAILED EXIT={0} DIAGNOSTIC={1} {2}" -f $inventory.ExitCode,$diag,$detail)
        }
        Write-Output $inventory.Output
        $success = $true
        return
    }
    $pre = Invoke-RoleVerifier $python $verifier 'preflight' @{owner_password=$ownerPassword}
    $ownerPassword = $null
    if (-not (Test-PreflightResult $pre)) {
        $diag = Get-SafeVerifierFailure ([string]$pre.Output)
        $detailMatch = [regex]::Match([string]$pre.Output,'(?m)^SAFE_DETAIL=[A-Za-z0-9_.,:;=-]{1,900}$')
        $detail = if ($detailMatch.Success) {$detailMatch.Value} else {'SAFE_DETAIL=NONE'}
        throw ("ROLE_PREFLIGHT_FAILED EXIT={0} DIAGNOSTIC={1} {2}" -f $pre.ExitCode,$diag,$detail)
    }
    if ($PreflightOnly) {
        Write-Output $pre.Output
        Write-Output 'RUNTIME_ROLE_PREFLIGHT_ONLY=PASS ROLE_CREATION_INVOKED=FALSE'
        $success = $true
        return
    }
    $secureRuntime = Read-Host 'New strong eod_digest_runtime password (minimum 32 characters)' -AsSecureString
    $runtimeBstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureRuntime)
    $runtimePassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($runtimeBstr)
    if ($runtimePassword.Length -lt 32) { throw 'RUNTIME_PASSWORD_TOO_WEAK' }
    $ownerPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ownerBstr)
    $created = Invoke-RoleCreateAfterPreflight $pre { Invoke-RoleVerifier $python $verifier 'create' @{owner_password=$ownerPassword;runtime_password=$runtimePassword} }
    $ownerPassword = $null
    $runtimePassword = $null
    if ($created.ExitCode -ne 0 -or $created.Output -notmatch '(?m)^RUNTIME_ROLE_CREATION=PASS$' -or
        $created.Output -notmatch '(?m)^EFFECTIVE_PRIVILEGES=PASS$' -or
        $created.Output -notmatch '(?m)^RUNTIME_LOGIN=PASS TLS=VERIFY_FULL SEARCH_PATH=PASS$' -or
        $created.Output -notmatch '(?m)^PUBLIC_ACL=UNCHANGED$') {
        $diag = Get-SafeVerifierFailure ([string]$created.Output)
        $detailMatch = [regex]::Match([string]$created.Output,'(?m)^SAFE_DETAIL=[A-Za-z0-9_.,:;=-]{1,900}$')
        $detail = if ($detailMatch.Success) {$detailMatch.Value} else {'SAFE_DETAIL=NONE'}
        $createState = Get-SafeRoleCreationState ([string]$created.Output)
        throw ("ROLE_CREATION_FAILED EXIT={0} DIAGNOSTIC={1} {2} {3}" -f $created.ExitCode,$diag,$createState,$detail)
    }
    Write-Output $created.Output
    $success = $true
} catch {
    Write-Output ('RUNTIME_ROLE_SETUP=STOP ID=' + $_.Exception.Message)
    exit 1
} finally {
    if ($ownerBstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ownerBstr) }
    if ($runtimeBstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($runtimeBstr) }
    if ($secureOwner) { $secureOwner.Dispose() }
    if ($secureRuntime) { $secureRuntime.Dispose() }
    $ownerPassword = $null; $runtimePassword = $null
    foreach ($name in @('PYTHON_DOTENV_DISABLED','EOD_DATABASE_CA_FILE','PYTHONPATH')) {
        if ($previous.ContainsKey($name) -and $null -ne $previous[$name]) { [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process') }
        else { [Environment]::SetEnvironmentVariable($name,$null,'Process') }
    }
    $OutputEncoding = $previousOutputEncoding
    $credentialVarsAbsent = -not (Test-Path Env:EOD_MIGRATION_DATABASE_URL) -and -not (Test-Path Env:EOD_DATABASE_URL)
    Write-Output "CREDENTIAL_ENV_CLEARED=$credentialVarsAbsent"
    if (-not $credentialVarsAbsent) { Write-Output 'RUNTIME_ROLE_SETUP=STOP ID=UNEXPECTED_CREDENTIAL_ENV_PRESENT'; exit 1 }
}
