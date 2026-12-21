# EOD Digest hosted deployment and operations

The deployed application is https://eod-digest.onrender.com, from private repository Com-sci-hendrix98/eod-digest, commit `0c7c12231e60fc9ae90ec50e974b9ef920facc4b`. This is a **synthetic-data demonstration**, not an approved environment for private contractor information. Render Free services can sleep and lose local files, and Supabase Free projects can pause and do not include automatic backups. Free-tier hosting is not a production availability or recovery plan.

## Architecture

Render runs a Free Docker web service. The multi-stage image builds React/Vite and serves its static files from FastAPI under the same HTTPS origin as `/api`, `/auth` and `/healthz`. FastAPI binds to Render's dynamic `PORT`. Application and session data use Supabase Free PostgreSQL through the shared Session pooler. The application uses the restricted `eod_digest_runtime` role with the official CA and `sslmode=verify-full`. Production startup does not run migrations or use the database-owner credential.

The Render service is pinned to Frankfurt and the Supabase project is in Ireland. Region selection is not a compliance determination. Neither provider lists a South African region.

## Auth0 configuration

The deployed app uses Auth0 on the standard tenant domain and a **Regular Web Application**. The backend uses Authorization Code, PKCE S256, `client_secret_basic`, and scopes `openid email profile`. Auth0 Database self-registration is enabled for this synthetic demonstration. Registration alone does not grant app access: the callback requires a verified email and an exact match in `OIDC_ALLOWED_EMAILS`.

The exact Allowed Callback URL and `OIDC_REDIRECT_URI` are:

```text
https://eod-digest.onrender.com/auth/callback
```

Allowed Logout URLs, Allowed Web Origins and Allowed Origins (CORS) remain blank for the current implementation. `/auth/logout` clears the EOD Digest local session and reloads the page; it does not sign the user out of the Auth0 session. The owner's registration, email verification and authenticated dashboard access were confirmed. `gabe@reworkssolutions.com` is in the application email allowlist, but Gabe's actual login has not been tested. Reviewer labels on manual corrections are unauthenticated attribution, separate from OIDC identity.

Auth0 Free advertises $0 signup without a payment card and includes Database connections. The current pricing table does not include Email Workflow or Pro MFA on Free. Owner verification worked, but reviewer email delivery and login have not been tested. Do not add a payment method, choose a paid plan or enable paid features; a custom domain requires card verification. Recheck current terms in the Auth0 dashboard. [Auth0 pricing](https://auth0.com/pricing)

## Render and Supabase configuration

The service uses the `render.yaml` Blueprint with the Free plan. Render supplies `PORT` and `RENDER_EXTERNAL_HOSTNAME`; the app validates the exact production host and HTTPS callback. `EOD_CORS_ORIGINS` is empty for same-origin access. `render.yaml` and the environment table below list the required variables; secrets belong only in Render's server-side environment settings, never in Git, build arguments or browser variables.
## Required Render environment variables

`render.yaml` sets non-secret production mode, provider selection and request limits. Render provides `PORT` and `RENDER_EXTERNAL_HOSTNAME` at runtime. The application uses the latter for exact host validation unless `EOD_ALLOWED_HOSTS` is explicitly set.

Set these values in Render's environment UI. Do not put their values in Git, build arguments, logs or browser variables:

| Name | Purpose |
| --- | --- |
| `EOD_DATABASE_URL` | Restricted runtime role's Supabase Session pooler URL; secret |
| `EOD_DATABASE_CA_FILE` | Absolute path to the downloaded Supabase root CA. Upload a Render secret file named `supabase-ca.crt`; the Blueprint path is `/etc/secrets/supabase-ca.crt`. |
| `GEMINI_MODEL` | The model explicitly selected for this deployment |
| `GEMINI_API_KEY` | Gemini server-side credential; secret |
| `OIDC_ISSUER` | HTTPS issuer with OIDC discovery metadata |
| `OIDC_CLIENT_ID` | OIDC client identifier |
| `OIDC_CLIENT_SECRET` | OIDC client secret; secret |
| `OIDC_REDIRECT_URI` | Exact assigned HTTPS callback ending `/auth/callback` |
| `OIDC_ALLOWED_EMAILS` | Comma-separated, verified reviewer email allowlist |
| `EOD_SESSION_SECRET` | Cryptographically random value of at least 32 bytes; secret |
| `EOD_ALLOWED_HOSTS` | Optional exact hostname list, needed to add a custom domain |

`EOD_LLM_PROVIDER=gemini`, `GEMINI_PRICING_TIER=free`, `APP_ENV=production`, `EOD_AUTH_MODE=oidc`, and `EOD_EXTRACTION_MODE=live` are configured by the Blueprint. There is no mock fallback. If Gemini is unavailable or the key is rejected, extraction fails into review; the application does not switch providers.

## Hosted smoke and functional verification

The owner confirmed the following hosted results; they were not rerun during this documentation update:

- Docker build and application startup succeeded. `GET /healthz` returned HTTP 200. An unauthenticated `GET /api/batches` returned HTTP 401.
- Owner registration, email verification and authenticated dashboard access succeeded. The allowlisted reviewer login has not been tested.
- A batch with the six official synthetic updates was submitted on December 21, 2026. Five Gemini extractions succeeded. Naledi's extraction returned HTTP 503 `UNAVAILABLE` (`provider_availability_error`) after three attempts. The failure was isolated and the other five results were retained.
- Naledi was manually corrected to `Blocked`, and the correction remained after refreshing the webpage. This is a human correction, **not** a successful live AI extraction. The 503 demonstrates retries, row-level failure isolation and human review safeguards operating correctly.
- Corvale and Corvale Billing grouping, blocked-first ordering, Lerato's prompt-injection handling, and all four client summaries were verified. The Bright ABA summary was copied and checked. Batch and correction persistence were confirmed after refresh.
- Hosted AI usage was **1,206 input tokens**, **400 output tokens**, and **1,606 total reported tokens**, across **10 extraction attempts**. Reasoning-token usage was unavailable, provider usage was partial, and estimated cost was unavailable. The configured Free-tier display is not independent verification of Google billing.

Do not repeatedly submit the six samples during review: that makes live Gemini requests and can consume quota. The hosted database retains the synthetic demonstration data.

## PostgreSQL migration and runtime role

Production and development PostgreSQL application startup never runs migrations. It uses only `EOD_DATABASE_URL` and the restricted runtime role. The owner credential belongs only in a trusted migration shell as `EOD_MIGRATION_DATABASE_URL`; it is not configured in Render. `EOD_DATABASE_CA_FILE` is required by both processes.

1. In Supabase Dashboard → Database Settings → SSL Configuration, download the official root CA certificate. On Windows, save it outside the repository, for example `%LOCALAPPDATA%\EODDigest\supabase-ca.crt`, then set the process variable:

   ```powershell
   $env:EOD_DATABASE_CA_FILE = Join-Path $env:LOCALAPPDATA 'EODDigest\supabase-ca.crt'
   ```

   On Render, upload the same CA as a runtime Secret File named `supabase-ca.crt`; the Blueprint sets `EOD_DATABASE_CA_FILE=/etc/secrets/supabase-ca.crt`. The runtime container uses UID `65532` with group `1000` so it can read Render's secret-file group without running as root. The URL builder applies both `sslmode=verify-full` and `sslrootcert`; the CA file is mandatory.
2. Privately inject the owner Session pooler URL into `EOD_MIGRATION_DATABASE_URL` and run this from the deployment-copy root:

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
# EOD_MIGRATION_DATABASE_URL and EOD_DATABASE_CA_FILE must already be injected
# into this process by a secret manager; do not put their values in this file.
uv run --project backend --extra postgres -- python -m app.migrate
```

The migration is transactional, idempotent and serialized with a transaction-scoped PostgreSQL advisory lock. It creates/adds the application tables and append-only correction triggers. It does not read or migrate the local SQLite database. A missing owner URL or CA certificate is a hard error; there is no fallback to the runtime URL.

3. Runtime-role setup is guarded by the persistent tooling in `backend/deploy/`. The read-only `-PreflightOnly` mode checks the exact target, verified TLS, the approved empty-data application schema fingerprint, migration metadata, row counts, role absence, conflicting `PUBLIC` privileges, and a fingerprint of the observed PUBLIC ACLs. It never creates or alters a role. `-CreateRoleOnly` repeats those checks before opening a transaction, stops if `eod_digest_runtime` already exists, creates only the new role and grants listed in `postgres_runtime_role.sql`, and verifies privileges plus application/schema state before commit. It then authenticates through the runtime pooler login and checks actual TLS, database identity, `current_user`, effective search path, effective table/sequence rights, memberships and ownership. It prompts separately and securely for the owner and runtime passwords. It does not reset existing passwords or revoke privileges from `PUBLIC` or unrelated roles. Do not run creation until a separate hosted-operation approval is given.

The owner pooler username is `postgres.<project-ref>`. The application pooler username is `eod_digest_runtime.<project-ref>`. The runtime password must be at least 32 characters; the runner transfers passwords to its child process through standard input, not command arguments, environment variables, or files. The verifier uses libpq `PQchangePassword` through psycopg's existing `PGconn.change_password` wrapper. It first requires server `password_encryption` to be `scram-sha-256` and libpq version 17 or newer. libpq derives the SCRAM verifier client-side; the cleartext password is not sent to PostgreSQL. The installed approved test environment is psycopg 3.3.10 with libpq 18.0.4, and the runner fails closed if the native API is unavailable. Reserved URL characters are percent-encoded in memory by the verifier.

The runner never prints the password or verifier. The verifier is still sensitive: libpq sends it in the password-assignment statement, and PostgreSQL statement/audit logging could capture that verifier depending on server settings. Cleartext does not reach the server through this method, but the deployment tooling cannot inspect or control Supabase's database-side logging configuration. Do not treat the verifier as public or include it in client logs, diagnostics, or support tickets. This logging limitation must be accepted before hosted role creation.

`-VerifyRuntimeOnly` is a separate read-only mode for an existing runtime role. It prompts only for the runtime password and verifies the live login and effective privileges; it cannot create a role, set a password, or run migrations. For pre-commit failures, the verifier explicitly requests rollback and reports `TRANSACTION_ROLLBACK=CONFIRMED` only when the client rollback call succeeds; if it fails, it reports `TRANSACTION_ROLLBACK=UNVERIFIED ROLE_MAY_EXIST=CHECK_REQUIRED`. This is client-side confirmation that rollback completed, not independent post-failure proof from the server. If the commit response is lost, the runner reports an uncertain outcome and the role may exist. If creation commits but runtime authentication or a final integrity check fails, the runner reports that the role may exist and does not delete it or reset its password. In any uncertain/unverified/committed failure case, stop and run a read-only role inventory/verification for manual review; do not rerun creation. SQL assertion failures are reported only through fixed allowlisted identifiers, never raw server messages. A successful run verifies schema, migration metadata, zero application rows, append-only guards, and unchanged PUBLIC ACL fingerprint before and after creation.

4. Set only the runtime URL in Render. It must use the runtime role and CA path; keep `EOD_MIGRATION_DATABASE_URL` out of the hosted service. After a schema change, run the explicit owner migration and reapply the grants script before deploying application code that depends on the new schema. Update the grants script when adding tables or sequences.

The reviewed grants script is create-only: it must stop if the intended role exists and does not normalize or reset an existing role. It grants `SELECT`/`INSERT` to batches, updates and correction history; session-table CRUD; sequence `USAGE`; schema `USAGE`; and database `CONNECT`. It grants no schema/database `CREATE`, correction `UPDATE`/`DELETE`/`TRUNCATE`/`TRIGGER`, ownership or migration-table privileges. The application cannot disable triggers or bypass append-only correction enforcement with these grants. The runner also checks role memberships, inherited and `PUBLIC` effective privileges, object ownership, and effective access after setup. If unsafe privileges are present, it stops and reports them; it does not revoke unrelated grants.

### Phase 4L live privilege inventory and narrowly scoped exceptions

The live read-only inventory completed with zero writes and did not create a role. It confirmed that `eod_digest_runtime` did not exist, all application tables were empty, and the schema and migration metadata fingerprints remained `04a75fccabf93a89f0d9fd96be2043fe119fccb357dccb03b3c6e6dff784796d` and `70e6d23ed6ba537e339376f74c47f3907e9ec43952b7ec26746497ca5d16a705`. No PUBLIC application table or sequence grants were found. The two observed strict conflicts were explicit ACLs: PUBLIC `TEMPORARY` on database `postgres`, and PUBLIC `EXECUTE` on `public.eod_reject_correction_mutation()`.

The revised offline policy permits only these observed exceptions:

* The existing explicit PUBLIC `TEMPORARY` ACL on database `postgres`. The runtime role receives no direct TEMPORARY grant. PostgreSQL privileges are additive, so this existing PUBLIC grant is effective for the role. TEMPORARY creates session-local objects and may consume temporary storage; it does not grant permanent schema CREATE, ownership, migration access, or table rights. Do not revoke or change the PUBLIC ACL: that could affect other users and Supabase-managed roles.
* Explicit PUBLIC `EXECUTE` on exactly the zero-argument `public.eod_reject_correction_mutation()` function, only while its schema, signature, `trigger` return type, `plpgsql` language, exact append-only exception body, invoker-security mode, and association with the two enabled BEFORE UPDATE/DELETE correction-history triggers all match the migration. SQL and Python validation both collapse ASCII whitespace, trim its edges, and compare the lowercased function body; internal statements and the exception message must still match exactly. Trigger functions cannot be called as ordinary functions. The runtime role receives no direct function grants and no TRIGGER or DDL privilege. The exception is rejected if the function changes, becomes SECURITY DEFINER, gains another overload, or any other public function grant appears.

All database/schema CREATE, role membership, object ownership, extra table/sequence rights, migration-table access, correction-history UPDATE/DELETE/TRUNCATE/TRIGGER, direct runtime function rights, and other PUBLIC function/application-object privileges remain rejected. The grants SQL verifies the same policy and configures `search_path=pg_catalog,public,pg_temp`. PostgreSQL normally checks an implicitly searched temporary schema before ordinary schemas for relation/type names; listing `pg_temp` last keeps it from shadowing the unqualified application table names used by the current PostgreSQL adapter. The adapter uses static SQL, no dynamic SQL, and has no temporary-table workflow. A future change that adds temporary objects or relies on search-path-sensitive names must revisit this review. No application source change was made.

At the time of the preceding inventory, the read-only command was non-mutating and the role was absent. The guarded creation command was subsequently approved and completed successfully; see the Phase 4L completion record below. Offline tests still do not establish hosted SQL execution.

The later approved revised live preflight reported `RUNTIME_ROLE_PREFLIGHT=PASS ROLE_EXISTS=FALSE`, the same schema and migration metadata fingerprints listed above, `APPLICATION_ROWS=0`, `PUBLIC_EXCEPTIONS=TEMPORARY_POSTGRES_PUBLIC,APPEND_ONLY_TRIGGER_FUNCTION_EXECUTE`, `PUBLIC_PRIVILEGE_CONFLICTS=0`, and `ROLE_CREATION_INVOKED=FALSE`. Credential environment cleanup was reported successful. This was a read-only preflight; role creation occurred afterward.

### Phase 4L runtime role completion

The approved guarded creation completed with `RUNTIME_ROLE_CREATION=PASS`, `EFFECTIVE_PRIVILEGES=PASS`, runtime login `TLS=VERIFY_FULL`, `SEARCH_PATH=PASS`, and `PUBLIC_ACL=UNCHANGED`. The schema and migration metadata fingerprints remained `04a75fccabf93a89f0d9fd96be2043fe119fccb357dccb03b3c6e6dff784796d` and `70e6d23ed6ba537e339376f74c47f3907e9ec43952b7ec26746497ca5d16a705`; all application data tables were empty. The child process exited zero and credential environment cleanup was confirmed. Phase 4L is complete.

### Phase 4M restricted runtime integration completion

The approved one-shot live integration test completed successfully using only `eod_digest_runtime.<project-ref>` through the shared session pooler, with the downloaded CA and `verify-full`. It explicitly set `initialize=False`; the test replaced `PostgresDatabase.migrate` with a failure sentinel, injected a deterministic extractor, disabled dotenv, and made no LLM or provider calls. Reported results were `RUNTIME_POSTGRES_INTEGRATION=PASS`, `RUNTIME_LOGIN_TLS=VERIFY_FULL`, `CA_HOSTNAME_VALIDATION=PASS`, `MIGRATIONS_INVOKED=FALSE`, `LLM_CALLS=0`, `FOREIGN_KEY_ENFORCEMENT=PASS`, `RUNTIME_UPDATE_DELETE=PERMISSION_DENIED SQLSTATE=42501`, `MIGRATION_METADATA_ACCESS=DENIED`, `SCHEMA_CREATE=DENIED`, and child exit code 0. Credential environment cleanup was confirmed.

The test first requires zero rows in `batches`, `updates`, `manual_corrections`, and `eod_sessions`. Its only retained application records are one batch, one update and one append-only manual correction with source text marked `EOD_RUNTIME_PG_TEST::<unique-id>`. It creates, reads, updates and deletes one synthetic session, leaving zero sessions. The FK-rejection probe may consume a sequence value, and failed PostgreSQL transactions do not roll sequence values back; expect sequence gaps. The test does not delete or update correction history.

It attempts correction UPDATE and DELETE using the runtime role and expects SQLSTATE `42501` permission denial. These statements are rejected before trigger execution, so the test does not claim that those attempts prove trigger enforcement. Separately, it reads catalog metadata and verifies both append-only triggers are enabled and attached to the expected function. It also expects SELECT from `eod_schema_migrations` and CREATE TABLE in `public` to be denied, then checks no probe relation exists. If the initial application tables are nonempty, it stops before writing. This live integration test is complete and is strictly one-shot because the correction remains in the database. It left exactly one identifiable synthetic batch, one update and one manual correction, with zero session rows; those three application records are retained and are not eligible for test cleanup. The foreign-key rejection probe may leave a sequence gap.

### Phase 4K hosted migration evidence

The approved hosted schema idempotency check completed. The existing application migration was invoked once against the already-migrated, empty Supabase schema. The before/after schema fingerprints were both `04a75fccabf93a89f0d9fd96be2043fe119fccb357dccb03b3c6e6dff784796d`; migration metadata fingerprints were both `70e6d23ed6ba537e339376f74c47f3907e9ec43952b7ec26746497ca5d16a705`. Credential and temporary-file cleanup were confirmed. The restricted runtime role was created later, as recorded in Phase 4L above.

Before changing the schema, export the hosted database with `pg_dump` from a trusted machine. Store backups encrypted and outside the repository. Verify a restore into a disposable PostgreSQL target before relying on the backup. Supabase Free has no automatic backups or point-in-time recovery; if manual recovery cannot meet the data-loss tolerance, do not use this Free plan for contractor records.

## Verification sequence

1. Confirm the migration ran with the owner URL, then start the app with only the restricted runtime URL and CA-file path. `/healthz` must be green.
2. Open the root URL and a nested frontend path; both should serve the compiled React app. Check `/docs`, `/healthz`, `/api/*` and `/auth/*` remain backend routes and are not replaced by the SPA fallback.
3. Confirm an unauthenticated API call returns 401, sign in with an allowlisted account, and verify a state-changing call without the session CSRF token returns 403.
4. Inspect browser network responses and built frontend files for absence of Gemini/OIDC/database secrets. Confirm cookies have `Secure`, `HttpOnly` and `SameSite=Lax`.
5. Check the database connection uses the exact shared **Session** pooler and supplied CA certificate with `verify-full`. The runtime URL format is `postgresql://eod_digest_runtime.<project-ref>:<percent-encoded-password>@<copied-session-pooler-host>:5432/postgres`; do not log or print it. Re-run health after a Render restart and confirm sessions and a previously created synthetic record still exist.
6. The restricted-role PostgreSQL integration test has already run once. It left one synthetic batch, one update and one manual correction in the dedicated project. Do not run it again against that project. A repeat requires a separate fresh, empty disposable database and approval; the test does not clean up append-only correction history.

## Rollback

Render's recent deploy rollback restores application code, not database state. Migrations must remain additive and compatible with both the previous and new application versions. Do not reverse a migration by dropping columns or tables. If a schema/data rollback is genuinely needed, restore a verified encrypted backup into a separate database, validate it, then deliberately switch the service's `EOD_DATABASE_URL`.

## Free-tier limits and data handling

- Render Free can sleep after inactivity, restart and lose all local filesystem changes. Do not put SQLite or session files on Render storage.
- Supabase Free has a 500 MB database limit, can pause projects after a week of low activity, and does not include automatic backups. Verify current limits before service creation.
- The providers do not list a South African region; Frankfurt is a latency choice, not legal/compliance approval.
- Gemini Free-tier use has privacy and quota limitations. The application cannot independently attest to billing state. Use synthetic data only unless the provider's terms and an appropriate paid/private data arrangement are separately approved.
- The application caps production batches at six updates, request bodies at 120,000 bytes and concurrent ingestion requests at one. Authentication, CSRF and email allowlisting remain required.

## Local container verification

Docker is required to build this container. The deployment preparation workspace pins the build runtimes and uses `uv.lock` and `package-lock.json`. Run locally only after Docker is installed and approved:

```powershell
docker build -t eod-digest:local .
```

Do not run the production container with local `.env` files mounted. For isolated local tests, use a disposable SQLite path and mock extraction, as the permanent Playwright suite does.
