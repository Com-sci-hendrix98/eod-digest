# Deployment preparation (Render + Supabase)

This configuration is for a private, synthetic-data demonstration. Do not put real contractor information into the zero-cost deployment described here. Render Free services can sleep and lose local files, and Supabase Free projects can pause and do not include automated backups. A free-tier deployment is not a production availability or recovery plan.

## Architecture

One Render Free Docker web service builds the React/Vite frontend and serves it from FastAPI under one HTTPS origin. API and OIDC paths are same-origin. The service uses Supabase PostgreSQL through the IPv4 shared session pooler with hostname-verified TLS. Session records and application data are stored in PostgreSQL. The application process never selects SQLite in production and never runs migrations at startup.

The Render service is pinned to Frankfurt to pair with a Supabase Frankfurt project. Region choice is not a compliance determination. Neither provider currently lists a South African region.

## Before creating any service

1. Review the private source tree and repository exclusions. Never include `.env`, database files, archives, credentials or temporary demonstration configs.
2. Create a private GitHub repository and push only a reviewed commit. Do not include the verified assessment ZIP in Git.
3. Create a Supabase Free project in Frankfurt. Do not add billing. Save the database password in a password manager.
4. In Supabase's Connect dialog choose the **Session pooler** connection string. Keep the generated hostname and username. Set `sslmode=verify-full`; use Supabase's root certificate with `sslrootcert` if your client does not trust the server chain through its system CA store. Never use a plaintext connection.
5. Create a Render Web Service from the private repository and select the Blueprint `render.yaml`. Confirm the service plan is **Free** before creating it. Do not add a payment method or enable a paid plan.

## OIDC provider

The application needs an OIDC provider; it does not create or manage one. Auth0 Free is one provider-independent-compatible option. A custom Auth0 domain requires card verification, so use the standard provider hostname if no card may be supplied. Confirm the provider's current Free limits and terms in its dashboard before proceeding.

After Render assigns the service hostname, configure an OIDC application and register exactly:

```text
https://<render-host>/auth/callback
```

Set the same HTTPS host in the provider's allowed callback list. Restrict access to the specific verified emails in `OIDC_ALLOWED_EMAILS`. The application rejects unverified or unlisted emails. Do not use broad signup or treat the reviewer-name field as authentication.

## Required Render environment variables

`render.yaml` sets non-secret production mode, provider selection and request limits. Render provides `PORT` and `RENDER_EXTERNAL_HOSTNAME` at runtime. The application uses the latter for exact host validation unless `EOD_ALLOWED_HOSTS` is explicitly set.

Set these values in Render's environment UI. Do not put their values in Git, build arguments, logs or browser variables:

| Name | Purpose |
| --- | --- |
| `EOD_DATABASE_URL` | Supabase Session pooler URL with `sslmode=verify-full`; secret |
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

## Database migration and recovery

Production startup is configured not to run migrations. It fails the readiness check until the PostgreSQL schema exists. Run the explicit migration from a trusted administrative environment, with `EOD_DATABASE_URL` injected privately and dotenv loading disabled:

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
# Supply EOD_DATABASE_URL from a secure secret manager/environment injection.
uv run --project backend --extra postgres -- python -m app.migrate
```

The migration is transactional, idempotent and serialized with a PostgreSQL advisory transaction lock. It creates the application tables and append-only correction triggers. It does not read or migrate the local SQLite database.

Before changing the schema, export the hosted database with `pg_dump` from a trusted machine. Store backups encrypted and outside the repository. Verify a restore into a disposable PostgreSQL target before relying on the backup. Supabase Free has no automatic backups or point-in-time recovery; if manual recovery cannot meet the data-loss tolerance, do not use this Free plan for contractor records.

## Verification sequence

1. Confirm the app starts in production mode and the Render health check `/healthz` is green after the migration.
2. Open the root URL and a nested frontend path; both should serve the compiled React app. Check `/docs`, `/healthz`, `/api/*` and `/auth/*` remain backend routes and are not replaced by the SPA fallback.
3. Confirm an unauthenticated API call returns 401, sign in with an allowlisted account, and verify a state-changing call without the session CSRF token returns 403.
4. Inspect browser network responses and built frontend files for absence of Gemini/OIDC/database secrets. Confirm cookies have `Secure`, `HttpOnly` and `SameSite=Lax`.
5. Check the database connection uses verified TLS and the shared **Session** pooler. Re-run health after a Render restart and confirm sessions and a previously created synthetic record still exist.
6. For extraction testing, use a disposable hosted database and only synthetic assessment text. Each successful batch is persistent and has no delete endpoint; do not use a shared demonstration database for repeated test submissions.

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
