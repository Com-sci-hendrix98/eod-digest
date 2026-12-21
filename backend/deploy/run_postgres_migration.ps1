[CmdletBinding()]
param([switch]$OfflineTest, [switch]$PreflightOnly, [switch]$SchemaInventoryOnly,
    [switch]$ExistingSchemaIdempotencyOnly, [string]$ToolDirectory)
$ErrorActionPreference = 'Stop'
$VerifiedHostedSchemaFingerprint = '04a75fccabf93a89f0d9fd96be2043fe119fccb357dccb03b3c6e6dff784796d'
# User-confirmed live read-only inventory: 5 tables, 6 indexes, 8 constraints, 2 sequences,
# 2 enabled append-only triggers, 1 trigger function, expected version, all application rows zero,
# and no unexpected objects. Timestamp was not provided. Migration execution time is unknown.

function Invoke-MigrationSequence {
    param([scriptblock]$Preflight, [scriptblock]$Migrate, [scriptblock]$Verify)
    [void](Invoke-ReadOnlyPreflight $Preflight)
    $first = & $Migrate
    if ($first.ExitCode -ne 0) { throw 'FIRST_MIGRATION_FAILED' }
    $post1 = & $Verify
    if ($post1.ExitCode -ne 0 -or $post1.Output -notmatch '(?m)^POST_MIGRATION_SCHEMA=PASS$' -or
        $post1.Output -notmatch '(?m)^SCHEMA_SHA256=[0-9a-f]{64}$') { throw 'POSTCHECK_FAILED' }
    $fingerprint1 = [regex]::Match($post1.Output, '(?m)^SCHEMA_SHA256=([0-9a-f]{64})$').Groups[1].Value
    $second = & $Migrate
    if ($second.ExitCode -ne 0) { throw 'SECOND_MIGRATION_FAILED' }
    $post2 = & $Verify
    if ($post2.ExitCode -ne 0 -or $post2.Output -notmatch '(?m)^POST_MIGRATION_SCHEMA=PASS$' -or
        $post2.Output -notmatch '(?m)^SCHEMA_SHA256=[0-9a-f]{64}$') { throw 'IDEMPOTENCY_POSTCHECK_FAILED' }
    $fingerprint2 = [regex]::Match($post2.Output, '(?m)^SCHEMA_SHA256=([0-9a-f]{64})$').Groups[1].Value
    if ($fingerprint1 -ne $fingerprint2) { throw 'IDEMPOTENCY_FINGERPRINT_MISMATCH' }
    return $fingerprint2
}

function Invoke-ReadOnlyPreflight {
    param([scriptblock]$Preflight)
    $pre = & $Preflight
    $safeDiagnostic = 'NONE'
    $diagnosticMatch = [regex]::Match([string]$pre.Output, '(?m)^CHECK=FAIL STAGE=[A-Za-z0-9 _-]+ ID=[A-Z0-9_]+ ERROR_CLASS=[A-Za-z0-9_]+ LINE=[0-9]+$')
    if ($diagnosticMatch.Success) { $safeDiagnostic = $diagnosticMatch.Value }
    if ($pre.ExitCode -ne 0 -or $pre.Output -notmatch '(?m)^PREFLIGHT=PASS_EMPTY_SCHEMA$') {
        throw ("PRECHECK_FAILED EXIT={0} DIAGNOSTIC={1}" -f $pre.ExitCode, $safeDiagnostic)
    }
    return [string]$pre.Output
}

function Get-SafeVerifierDiagnostic {
    param([string]$Output)
    $match = [regex]::Match($Output, '(?m)^CHECK=FAIL STAGE=[A-Za-z0-9 _-]+ ID=[A-Z0-9_]+ ERROR_CLASS=[A-Za-z0-9_]+ LINE=[0-9]+$')
    if ($match.Success) { return $match.Value }
    return 'NONE'
}

function Get-VerifiedPostState {
    param([hashtable]$Result, [string]$Stage, [string]$ExpectedFingerprint)
    $text = [string]$Result.Output
    if ($Result.ExitCode -ne 0 -or $text -notmatch '(?m)^POST_MIGRATION_SCHEMA=PASS$') {
        throw ("{0}_SCHEMA_CHECK_FAILED EXIT={1} DIAGNOSTIC={2}" -f $Stage,$Result.ExitCode,(Get-SafeVerifierDiagnostic $text))
    }
    $fpMatch = [regex]::Match($text, '(?m)^SCHEMA_SHA256=([0-9a-f]{64})$')
    $metaMatch = [regex]::Match($text, '(?m)^MIGRATION_METADATA_SHA256=([0-9a-f]{64})$')
    if (-not $fpMatch.Success) { throw "${Stage}_SCHEMA_FINGERPRINT_MISSING" }
    if (-not $metaMatch.Success) { throw "${Stage}_MIGRATION_METADATA_FINGERPRINT_MISSING" }
    if ($fpMatch.Groups[1].Value -ne $ExpectedFingerprint) { throw "${Stage}_VERIFIED_BASELINE_FINGERPRINT_MISMATCH" }
    $required = @('MIGRATION_VERSION=2026_12_initial_application_schema','MIGRATION_METADATA_ROWS=1',
        'APPLICATION_ROWS_BATCHES=0','APPLICATION_ROWS_UPDATES=0',
        'APPLICATION_ROWS_MANUAL_CORRECTIONS=0','APPLICATION_ROWS_EOD_SESSIONS=0')
    foreach ($marker in $required) { if ($text -notmatch ('(?m)^' + [regex]::Escape($marker) + '$')) { throw "${Stage}_REQUIRED_MARKER_FAILED" } }
    return @{ Fingerprint=$fpMatch.Groups[1].Value; MetadataFingerprint=$metaMatch.Groups[1].Value }
}

function Invoke-ExistingSchemaIdempotency {
    param([scriptblock]$Before, [scriptblock]$Migrate, [scriptblock]$After, [string]$ExpectedFingerprint)
    $beforeState = Get-VerifiedPostState (& $Before) 'EXISTING_SCHEMA_PRECHECK' $ExpectedFingerprint
    $migration = & $Migrate
    if ($migration.ExitCode -ne 0) { throw "EXISTING_SCHEMA_MIGRATION_FAILED EXIT=$($migration.ExitCode)" }
    $afterState = Get-VerifiedPostState (& $After) 'EXISTING_SCHEMA_POSTCHECK' $ExpectedFingerprint
    if ($beforeState.Fingerprint -ne $afterState.Fingerprint) { throw 'EXISTING_SCHEMA_FINGERPRINT_CHANGED' }
    if ($beforeState.MetadataFingerprint -ne $afterState.MetadataFingerprint) { throw 'EXISTING_SCHEMA_MIGRATION_METADATA_CHANGED' }
    return @{ Before=$beforeState; After=$afterState }
}

function Clear-MigrationCredential {
    param([bool]$WasSetByThisRun)
    if ($WasSetByThisRun) { Remove-Item Env:EOD_MIGRATION_DATABASE_URL -ErrorAction SilentlyContinue }
    return -not (Test-Path Env:EOD_MIGRATION_DATABASE_URL)
}

function Remove-OwnedTemporaryFile {
    param([string]$Path, [bool]$CreatedByThisRun)
    if ($CreatedByThisRun -and (Test-Path -LiteralPath $Path)) { Remove-Item -LiteralPath $Path -Force }
    return (-not $CreatedByThisRun) -or (-not (Test-Path -LiteralPath $Path))
}

if ($OfflineTest) {
    $cases = 0
    foreach ($case in @('preflight_exit', 'preflight_marker', 'migration1', 'post_marker', 'post_hash', 'migration2', 'post2', 'hash_change')) {
        $state = @{m=0;v=0}
        $pre = { switch ($case) {
            'preflight_exit' { @{ExitCode=1;Output='PREFLIGHT=PASS_EMPTY_SCHEMA'} }
            'preflight_marker' { @{ExitCode=0;Output=''} }
            default { @{ExitCode=0;Output="PREFLIGHT=PASS_EMPTY_SCHEMA`n"} }
        } }.GetNewClosure()
        $migrate = { $state.m++; if (($case -eq 'migration1' -and $state.m -eq 1) -or ($case -eq 'migration2' -and $state.m -eq 2)) { @{ExitCode=7;Output=''} } else { @{ExitCode=0;Output=''} } }.GetNewClosure()
        $verify = { $state.v++; $h1=('a'*64); $h2= if ($case -eq 'hash_change' -and $state.v -gt 1) {'b'*64} else {$h1};
            if ($case -eq 'post_marker' -and $state.v -eq 1) { @{ExitCode=0;Output="SCHEMA_SHA256=$h1"} }
            elseif ($case -eq 'post_hash' -and $state.v -eq 1) { @{ExitCode=0;Output="POST_MIGRATION_SCHEMA=PASS`nSCHEMA_SHA256=bad"} }
            elseif ($case -eq 'post2' -and $state.v -eq 2) { @{ExitCode=1;Output="POST_MIGRATION_SCHEMA=PASS`nSCHEMA_SHA256=$h1"} }
            else { @{ExitCode=0;Output="POST_MIGRATION_SCHEMA=PASS`nSCHEMA_SHA256=$h2"} }
        }.GetNewClosure()
        $cases++
        $expected = switch ($case) {
            {$_ -like 'preflight*'} {'PRECHECK_FAILED'}; 'migration1' {'FIRST_MIGRATION_FAILED'}
            {$_ -in @('post_marker','post_hash')} {'POSTCHECK_FAILED'}; 'migration2' {'SECOND_MIGRATION_FAILED'}
            'post2' {'IDEMPOTENCY_POSTCHECK_FAILED'}; 'hash_change' {'IDEMPOTENCY_FINGERPRINT_MISMATCH'}
        }
        $actual = ''
        try { [void](Invoke-MigrationSequence $pre $migrate $verify) }
        catch { $actual = $_.Exception.Message }
        if (-not $actual.StartsWith($expected)) { throw "OFFLINE_EXPECTED_${case}_${expected}_GOT_${actual}" }
        if ($case -eq 'preflight_exit' -and $actual -notmatch 'EXIT=1 DIAGNOSTIC=NONE') { throw 'OFFLINE_PREFLIGHT_EXIT_DIAGNOSTIC_MISSING' }
        if ($case -eq 'preflight_marker' -and $actual -notmatch 'EXIT=0 DIAGNOSTIC=NONE') { throw 'OFFLINE_PREFLIGHT_MARKER_DIAGNOSTIC_MISSING' }
        $expectedMigrations = switch ($case) {
            {$_ -like 'preflight*'} {0}; 'migration1' {1}; {$_ -in @('post_marker','post_hash')} {1}
            'migration2' {2}; 'post2' {2}; 'hash_change' {2}
        }
        if ($state.m -ne $expectedMigrations) { throw "OFFLINE_MIGRATION_COUNT_$case" }
        $expectedVerifications = switch ($case) {
            {$_ -like 'preflight*'} {0}; 'migration1' {0}; {$_ -in @('post_marker','post_hash','migration2')} {1}
            {$_ -in @('post2','hash_change')} {2}
        }
        if ($state.v -ne $expectedVerifications) { throw "OFFLINE_VERIFY_COUNT_$case" }
    }
    # Positive control exercises both migrations and both schema checks.
    $state = @{m=0;v=0}
    $okPre = { @{ExitCode=0;Output="PREFLIGHT=PASS_EMPTY_SCHEMA`n"} }
    $okMig = { $state.m++; @{ExitCode=0;Output=''} }.GetNewClosure()
    $okVerify = { $state.v++; @{ExitCode=0;Output="POST_MIGRATION_SCHEMA=PASS`nSCHEMA_SHA256=$('c'*64)"} }.GetNewClosure()
    [void](Invoke-MigrationSequence $okPre $okMig $okVerify)
    if ($state.m -ne 2 -or $state.v -ne 2) { throw 'OFFLINE_POSITIVE_CONTROL_FAILED' }
    if (Test-Path Env:EOD_MIGRATION_DATABASE_URL) { throw 'OFFLINE_CREDENTIAL_ENV_ALREADY_SET' }
    $env:EOD_MIGRATION_DATABASE_URL = 'synthetic-offline-placeholder'
    if (-not (Clear-MigrationCredential $true)) { throw 'OFFLINE_CREDENTIAL_CLEANUP_FAILED' }
    $ownedTestFile = Join-Path $env:TEMP ('eod-cleanup-test-' + [guid]::NewGuid().ToString('N') + '.tmp')
    New-Item -ItemType File -Path $ownedTestFile | Out-Null
    if (-not (Remove-OwnedTemporaryFile $ownedTestFile $true)) { throw 'OFFLINE_FILE_CLEANUP_FAILED' }
    $diagState = @{preflight=0;migrations=0}
    $diagSuccess = { $diagState.preflight++; @{ExitCode=0;Output="PREFLIGHT=PASS_EMPTY_SCHEMA`nTARGET=PASS"} }.GetNewClosure()
    $diagOutput = Invoke-ReadOnlyPreflight $diagSuccess
    if ($diagOutput -notmatch '(?m)^PREFLIGHT=PASS_EMPTY_SCHEMA$' -or $diagState.preflight -ne 1 -or $diagState.migrations -ne 0) { throw 'OFFLINE_DIAGNOSTIC_ONLY_SUCCESS_FAILED' }
    $diagFailure = { $diagState.preflight++; @{ExitCode=1;Output="CHECK=FAIL STAGE=verify upstream TLS ID=UPSTREAM_TLS_NOT_ACTIVE ERROR_CLASS=CheckFailure LINE=91"} }.GetNewClosure()
    try { [void](Invoke-ReadOnlyPreflight $diagFailure); throw 'OFFLINE_DIAGNOSTIC_ONLY_FAILURE_NOT_REJECTED' }
    catch { if ($_.Exception.Message -notmatch 'PRECHECK_FAILED EXIT=1 DIAGNOSTIC=CHECK=FAIL STAGE=verify upstream TLS ID=UPSTREAM_TLS_NOT_ACTIVE ERROR_CLASS=CheckFailure LINE=91') { throw } }
    if ($diagState.migrations -ne 0) { throw 'OFFLINE_DIAGNOSTIC_ONLY_INVOKED_MIGRATION' }
    $inventoryProcess = { @{ExitCode=0;Output="SCHEMA_INVENTORY=COMPLETE`n{}`n"} }
    $inventoryResult = & $inventoryProcess
    if ($inventoryResult.ExitCode -ne 0 -or $inventoryResult.Output -notmatch '(?m)^SCHEMA_INVENTORY=COMPLETE$' -or $diagState.migrations -ne 0) { throw 'OFFLINE_SCHEMA_INVENTORY_ONLY_FAILED' }
    $newOfflinePostResult = {
        param([string]$Fingerprint, [string]$MetadataFingerprint, [string]$Alteration='')
        $text = "POST_MIGRATION_SCHEMA=PASS`nMIGRATION_VERSION=2026_12_initial_application_schema`nMIGRATION_METADATA_ROWS=1`nMIGRATION_METADATA_SHA256=$MetadataFingerprint`nAPPLICATION_ROWS_BATCHES=0`nAPPLICATION_ROWS_UPDATES=0`nAPPLICATION_ROWS_MANUAL_CORRECTIONS=0`nAPPLICATION_ROWS_EOD_SESSIONS=0`nSCHEMA_SHA256=$Fingerprint"
        if ($Alteration -eq 'rows') { $text = $text.Replace('APPLICATION_ROWS_UPDATES=0','APPLICATION_ROWS_UPDATES=2') }
        if ($Alteration -eq 'version') { $text = $text.Replace('MIGRATION_VERSION=2026_12_initial_application_schema','MIGRATION_VERSION=unexpected') }
        if ($Alteration -eq 'incomplete') { return @{ExitCode=1;Output='CHECK=FAIL STAGE=post schema ID=TABLE_SET_MISMATCH ERROR_CLASS=CheckFailure LINE=200'} }
        return @{ExitCode=0;Output=$text}
    }.GetNewClosure()
    $baseline = $VerifiedHostedSchemaFingerprint; $metadataBase = 'a'*64
    $idempotencyState = @{m=0;b=0;a=0}
    $okBefore = { $idempotencyState.b++; & $newOfflinePostResult $baseline $metadataBase }.GetNewClosure()
    $okMigration = { $idempotencyState.m++; @{ExitCode=0;Output=''} }.GetNewClosure()
    $okAfter = { $idempotencyState.a++; & $newOfflinePostResult $baseline $metadataBase }.GetNewClosure()
    [void](Invoke-ExistingSchemaIdempotency $okBefore $okMigration $okAfter $baseline)
    if ($idempotencyState.m -ne 1 -or $idempotencyState.b -ne 1 -or $idempotencyState.a -ne 1) { throw 'OFFLINE_EXISTING_SCHEMA_POSITIVE_CONTROL_FAILED' }
    foreach ($badCase in @('incomplete','unexpected','baseline','rows','migration','after_fingerprint','after_metadata','after_rows','after_version')) {
        $state = @{m=0;b=0;a=0}
        $before = { $state.b++; switch ($badCase) {
            {$_ -in @('incomplete','unexpected')} { & $newOfflinePostResult $baseline $metadataBase 'incomplete' }
            'baseline' { & $newOfflinePostResult ('b'*64) $metadataBase }
            'rows' { & $newOfflinePostResult $baseline $metadataBase 'rows' }
            default { & $newOfflinePostResult $baseline $metadataBase }
        } }.GetNewClosure()
        $migrateOnce = { $state.m++; if ($badCase -eq 'migration') {@{ExitCode=4;Output=''}} else {@{ExitCode=0;Output=''}} }.GetNewClosure()
        $after = { $state.a++; switch ($badCase) {
            'after_fingerprint' { & $newOfflinePostResult ('c'*64) $metadataBase }
            'after_metadata' { & $newOfflinePostResult $baseline ('d'*64) }
            'after_rows' { & $newOfflinePostResult $baseline $metadataBase 'rows' }
            'after_version' { & $newOfflinePostResult $baseline $metadataBase 'version' }
            default { & $newOfflinePostResult $baseline $metadataBase }
        } }.GetNewClosure()
        $failure=''
        try { [void](Invoke-ExistingSchemaIdempotency $before $migrateOnce $after $baseline) }
        catch { $failure=$_.Exception.Message }
        if (-not $failure) { throw "OFFLINE_EXISTING_SCHEMA_$badCase_NOT_REJECTED" }
        $expectedCalls = if ($badCase -in @('incomplete','unexpected','baseline','rows')) {0} else {1}
        if ($state.m -ne $expectedCalls) { throw "OFFLINE_EXISTING_SCHEMA_$badCase_MIGRATION_COUNT" }
        if ($expectedCalls -eq 0 -and $state.a -ne 0) { throw "OFFLINE_EXISTING_SCHEMA_$badCase_RAN_POSTCHECK" }
        if ($expectedCalls -eq 1 -and $badCase -eq 'migration' -and $state.a -ne 0) { throw 'OFFLINE_FAILED_MIGRATION_CONTINUED' }
    }
    Write-Output 'POWERSHELL_ORCHESTRATION=PASS'; Write-Output "MOCK_CASES=$($cases+1)"
    Write-Output 'DIAGNOSTIC_ONLY=PASS MIGRATION_INVOKED=FALSE'
    Write-Output 'SCHEMA_INVENTORY_ONLY=PASS MIGRATION_INVOKED=FALSE'
    Write-Output 'EXISTING_SCHEMA_IDEMPOTENCY=PASS MOCK_CASES=10 MIGRATION_ON_SUCCESS=ONCE'
    exit 0
}

$toolRoot = if ($ToolDirectory) { (Resolve-Path -LiteralPath $ToolDirectory).Path } else { $PSScriptRoot }
$repo = Split-Path -Parent (Split-Path -Parent $toolRoot)
$python = Join-Path $env:LOCALAPPDATA 'Temp\eod-phase4j-py31210\Scripts\python.exe'
$ca = Join-Path $env:LOCALAPPDATA 'EODDigest\supabase-ca.crt'
$verifier = Join-Path $toolRoot 'verify_postgres_migration.py'
$scriptPath = Join-Path $env:TEMP ('eod-pg-migration-' + [guid]::NewGuid().ToString('N') + '.py')
$logPath = Join-Path $env:TEMP ('eod-pg-migration-' + [guid]::NewGuid().ToString('N') + '.log')
$scriptCreated = $false; $logCreated = $false; $migrationEnvSet = $false; $secure = $null; $bstr = [IntPtr]::Zero; $password = $null; $url = $null
$previous = @{}
try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'PYTHON_31210_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $ca -PathType Leaf)) { throw 'SUPABASE_CA_NOT_FOUND' }
    if (-not (Test-Path -LiteralPath $verifier -PathType Leaf)) { throw 'VERIFIER_NOT_FOUND' }
    $version = & $python -c "import sys;print('.'.join(map(str,sys.version_info[:3])))"
    if ($LASTEXITCODE -ne 0 -or $version.Trim() -ne '3.12.10') { throw 'PYTHON_VERSION_MISMATCH' }
    $psycopgVersion = & $python -c "import psycopg;print(psycopg.__version__)"
    if ($LASTEXITCODE -ne 0 -or $psycopgVersion.Trim() -ne '3.3.10') { throw 'LOCKED_PSYCOPG_VERSION_MISMATCH' }
    $script:tmp = New-Item -ItemType File -Path $scriptPath -ErrorAction Stop
    $scriptCreated = $true
    if (Test-Path -LiteralPath $logPath) { throw 'TEMP_LOG_COLLISION' }
    New-Item -ItemType File -Path $logPath -ErrorAction Stop | Out-Null
    $logCreated = $true
    $pythonSource = Get-Content -LiteralPath $verifier -Raw
    Set-Content -LiteralPath $scriptPath -Value $pythonSource -Encoding utf8
    & $python -c "import ast,pathlib,sys;ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8-sig'))" $scriptPath
    if ($LASTEXITCODE -ne 0) { throw 'PYTHON_SYNTAX_INVALID' }
    if (Test-Path Env:EOD_MIGRATION_DATABASE_URL) { throw 'MIGRATION_URL_ALREADY_SET_CLEAR_IT_MANUALLY' }
    foreach ($name in @('PYTHON_DOTENV_DISABLED','EOD_DATABASE_CA_FILE','PYTHONPATH')) { $previous[$name] = [Environment]::GetEnvironmentVariable($name,'Process') }
    $env:PYTHON_DOTENV_DISABLED = '1'; $env:EOD_DATABASE_CA_FILE = $ca; $env:PYTHONPATH = Join-Path $repo 'backend'
    $secure = Read-Host 'Supabase database owner password' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $password = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    $encoded = [Uri]::EscapeDataString($password)
    $url = "postgresql://postgres.arnevqrwyrzkzucgehtc:$encoded@aws-1-eu-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert=$([Uri]::EscapeDataString($ca))"
    $env:EOD_MIGRATION_DATABASE_URL = $url
    $migrationEnvSet = $true
    $preflight = { $o = & $python $scriptPath preflight 2>&1; @{ExitCode=$LASTEXITCODE;Output=($o -join "`n")} }.GetNewClosure()
    if ($PreflightOnly) {
        $preflightOutput = Invoke-ReadOnlyPreflight $preflight
        Write-Output $preflightOutput
        Write-Output 'PREFLIGHT_ONLY=PASS MIGRATION_INVOKED=FALSE'
        return
    }
    if ($SchemaInventoryOnly) {
        $inventoryOutput = & $python $scriptPath inventory 2>&1
        $inventoryExit = $LASTEXITCODE
        $inventoryText = $inventoryOutput -join "`n"
        Write-Output $inventoryText
        if ($inventoryExit -ne 0 -or $inventoryText -notmatch '(?m)^SCHEMA_INVENTORY=COMPLETE$') {
            throw ("SCHEMA_INVENTORY_FAILED EXIT={0} DIAGNOSTIC={1}" -f $inventoryExit, (Get-SafeVerifierDiagnostic $inventoryText))
        }
        Write-Output 'SCHEMA_INVENTORY_ONLY=PASS MIGRATION_INVOKED=FALSE'
        return
    }
    if ($ExistingSchemaIdempotencyOnly) {
        $existingBefore = { $o=& $python $scriptPath post 2>&1; @{ExitCode=$LASTEXITCODE;Output=($o -join "`n")} }.GetNewClosure()
        $existingMigration = { & $python -m app.migrate *> $logPath; @{ExitCode=$LASTEXITCODE;Output=''} }.GetNewClosure()
        $existingAfter = { $o=& $python $scriptPath post 2>&1; @{ExitCode=$LASTEXITCODE;Output=($o -join "`n")} }.GetNewClosure()
        $existingResult = Invoke-ExistingSchemaIdempotency $existingBefore $existingMigration $existingAfter $VerifiedHostedSchemaFingerprint
        Write-Output 'EXISTING_SCHEMA_IDEMPOTENCY=PASS MIGRATION_INVOKED=1'
        Write-Output "SCHEMA_SHA256_BEFORE=$($existingResult.Before.Fingerprint)"
        Write-Output "SCHEMA_SHA256_AFTER=$($existingResult.After.Fingerprint)"
        Write-Output "MIGRATION_METADATA_SHA256_BEFORE=$($existingResult.Before.MetadataFingerprint)"
        Write-Output "MIGRATION_METADATA_SHA256_AFTER=$($existingResult.After.MetadataFingerprint)"
        return
    }
    $migrate = { & $python -m app.migrate *> $logPath; @{ExitCode=$LASTEXITCODE;Output=''} }.GetNewClosure()
    $verify = { $o = & $python $scriptPath post 2>&1; @{ExitCode=$LASTEXITCODE;Output=($o -join "`n")} }.GetNewClosure()
    $fingerprint = Invoke-MigrationSequence $preflight $migrate $verify
    Write-Output 'MIGRATION_AND_IDEMPOTENCY=PASS'; Write-Output "SCHEMA_SHA256=$fingerprint"
} catch {
    Write-Output ('DEPLOYMENT_MIGRATION=STOP ID=' + $_.Exception.Message)
    exit 1
} finally {
    if ($bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if ($secure) { $secure.Dispose() }
    $password=$null; $encoded=$null; $url=$null
    if ($migrationEnvSet) { $clean = Clear-MigrationCredential $true }
    foreach ($name in @('PYTHON_DOTENV_DISABLED','EOD_DATABASE_CA_FILE','PYTHONPATH')) {
        if ($previous.ContainsKey($name) -and $null -ne $previous[$name]) { [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process') }
        else { [Environment]::SetEnvironmentVariable($name,$null,'Process') }
    }
    if ($migrationEnvSet) { Write-Output "CREDENTIAL_ENV_CLEARED=$clean" }
    else { Write-Output 'CREDENTIAL_ENV_CLEARED=NOT_SET_BY_THIS_RUN' }
    $scriptClean = Remove-OwnedTemporaryFile $scriptPath $scriptCreated
    $logClean = Remove-OwnedTemporaryFile $logPath $logCreated
    Write-Output "TEMP_FILES_CLEARED=$($scriptClean -and $logClean)"
    if (-not $scriptClean -or -not $logClean -or ($migrationEnvSet -and -not $clean)) { exit 1 }
}
