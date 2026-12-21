# EOD Digest

An internal operations dashboard for collecting end-of-day updates, extracting structured fields with OpenAI or Gemini, and reviewing results by client.

## Requirements

- Python 3.12 or newer
- Node.js 20.19+ or 22.12+ and npm
- A credential for the explicitly selected provider for live extraction; deterministic tests need no API key

## Run locally

From the repository root, start the backend in one terminal.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
Copy-Item .env.example .env
# Set EOD_LLM_PROVIDER and the selected provider's key in backend/.env before live processing.
python -m uvicorn app.main:app --reload --port 8000
```

Start the frontend in a second terminal.

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. The Vite development server forwards API requests to port 8000. API documentation is available at http://localhost:8000/docs.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| EOD_LLM_PROVIDER | openai | Explicit provider selection: `openai` or `gemini`; unsupported values fail closed |
| EOD_LLM_MODEL | blank | Optional model override for the selected backend provider |
| OPENAI_API_KEY | none | Server-side OpenAI API credential, used only when `EOD_LLM_PROVIDER=openai` |
| OPENAI_MODEL | gpt-4.1-mini | OpenAI model when `EOD_LLM_MODEL` is blank |
| GEMINI_API_KEY | none | Server-side Google Gemini API credential, used only when `EOD_LLM_PROVIDER=gemini` |
| GEMINI_MODEL | gemini-3.5-flash-lite | Gemini model when `EOD_LLM_MODEL` is blank |
| GEMINI_PRICING_TIER | free | `free` labels Gemini usage as Free-tier $0 token charges; `paid` enables estimates only when explicit Gemini rates are also configured |
| EOD_DATABASE | eod.sqlite3 | SQLite database path, relative to the backend working directory |
| EOD_DATABASE_URL | none | Optional restricted PostgreSQL runtime URL; when set, selects PostgreSQL instead of SQLite |
| EOD_DATABASE_CA_FILE | none | Required for PostgreSQL; absolute path to the Supabase root CA used with `sslmode=verify-full` |
| EOD_MIGRATION_DATABASE_URL | none | Owner-level PostgreSQL URL used only by the explicit migration CLI; never configure this on the app service |
| EOD_TEST_POSTGRES_URL | none | Optional PostgreSQL integration-test URL; test writes synthetic rows and leaves them in place |
| EOD_AUTH_MODE | disabled | `disabled` for local-only development, `oidc` to require provider-independent OIDC |
| APP_ENV | development | Set to `production` to enforce OIDC, PostgreSQL, live extraction and secure cookies |
| EOD_SESSION_SECRET | none | Production server-side session signing/configuration secret; at least 32 bytes |
| OIDC_ISSUER | none | OIDC issuer base URL with standard discovery metadata |
| OIDC_CLIENT_ID | none | OIDC relying-party client ID |
| OIDC_CLIENT_SECRET | none | OIDC relying-party client secret, backend only |
| OIDC_REDIRECT_URI | none | Exact registered callback URL, ending in `/auth/callback` |
| OIDC_ALLOWED_EMAILS | none | Comma-separated allowlist; only verified matching OIDC emails are admitted |
| EOD_CORS_ORIGINS | local Vite origins | Comma-separated exact browser origins; configure only when cross-origin access is needed |
| EOD_SKIP_DB_INIT | 0 | Set to `1` only for a read-only smoke run; skips schema creation/migration, opens SQLite read-only, and disables ingestion routes |
| OPENAI_PRICING_MODEL | none | Exact provider response model identifier to which the configured rates apply |
| OPENAI_INPUT_PRICE_PER_MILLION_TOKENS | none | Explicit USD input rate; leaving it blank makes estimated cost unavailable |
| OPENAI_CACHED_INPUT_PRICE_PER_MILLION_TOKENS | none | Explicit USD cached-input rate, required when an attempt reports cached input tokens |
| OPENAI_OUTPUT_PRICE_PER_MILLION_TOKENS | none | Explicit USD output rate |
| OPENAI_PRICING_SOURCE | none | Pricing source URL saved with the estimate |
| OPENAI_PRICING_EFFECTIVE_DATE | none | ISO date for the configured rates; saved with the estimate |
| GEMINI_PRICING_MODEL | none | Exact Gemini response model ID to which explicitly configured paid estimate rates apply |
| GEMINI_INPUT_PRICE_PER_MILLION_TOKENS | none | USD input rate for a Gemini paid estimate; leave blank for Free-tier use |
| GEMINI_CACHED_INPUT_PRICE_PER_MILLION_TOKENS | none | USD cached-input rate for a Gemini paid estimate |
| GEMINI_OUTPUT_PRICE_PER_MILLION_TOKENS | none | USD output rate for a Gemini paid estimate |
| GEMINI_PRICING_SOURCE | none | Pricing source URL stored with a Gemini paid estimate |
| GEMINI_PRICING_EFFECTIVE_DATE | none | ISO date stored with a Gemini paid estimate |

Without the selected provider's key, submissions are saved as needing review. The application never silently switches providers or substitutes mock extraction. Live extraction sends each update to the selected provider. Use appropriate organizational data-handling rules before submitting real updates.

### Gemini Free-tier assessment verification

The backend supports `EOD_LLM_PROVIDER=gemini` with the Google Gen AI Python SDK. Google currently lists `gemini-3.5-flash-lite` as available on its Free tier in South Africa. Free-tier input/output token prices are $0, but access is subject to project eligibility and changing quotas. Google states that Free-tier content may be used to improve its products. Use only the synthetic assessment samples with this tier; do not submit private contractor data. Check Google AI Studio's project billing status yourself and do not enable billing. The backend cannot independently verify the project's billing tier, so `GEMINI_PRICING_TIER=free` is an explicit local configuration label, not a provider attestation. [Official supported regions](https://ai.google.dev/gemini-api/docs/available-regions), [model pricing](https://ai.google.dev/gemini-api/docs/pricing), [billing tiers](https://ai.google.dev/gemini-api/docs/billing).

To configure a key locally:

1. Sign in to [Google AI Studio API keys](https://aistudio.google.com/api-keys) with an eligible Google account in South Africa. Review that the selected project remains on the Free tier and has no billing account enabled. Project and account eligibility can affect access.
2. Create or select the free-tier project and create an API key. Do not select a billing upgrade, buy credits, or enable automatic reload.
3. Open `backend/.env` in a local editor. Keep the key there only; do not paste it into chat, a command line, a frontend `VITE_` variable, or source control. Add or set:

   ```dotenv
   EOD_LLM_PROVIDER=gemini
   EOD_LLM_MODEL=
   GEMINI_MODEL=gemini-3.5-flash-lite
   GEMINI_PRICING_TIER=free
   GEMINI_API_KEY=your-key-here
   ```

4. Save the file and confirm locally in AI Studio that billing is still disabled. The `.env` file is ignored by Git. Do not send real contractor information to the Free tier because its data-use terms permit product improvement.
5. To return to OpenAI, set `EOD_LLM_PROVIDER=openai`; `OPENAI_MODEL` is used when `EOD_LLM_MODEL` is blank. The selected provider's missing credential causes a review-required extraction; there is no fallback.

Gemini reports `prompt_token_count`, `candidates_token_count`, `thoughts_token_count`, `total_token_count`, and cached-content usage. The application uses provider-reported totals (including thoughts) for output totals and retains reasoning tokens separately. Free mode is shown as a $0 Free-tier token charge. Paid Gemini rates are estimated only if `GEMINI_PRICING_TIER=paid` and exact model, rates, source, and effective date are explicitly configured; these estimates are not invoices. Since the application cannot inspect Google project billing, verify account status in AI Studio before using it. Gemini SDK HTTP retries are configured to one attempt; application retry count is controlled by `ExtractionService`.

### Authentication and private data

Local development defaults to `EOD_AUTH_MODE=disabled` so the existing local workflow and isolated tests continue to work. This is not an access-control mode and must not be exposed to a network. `APP_ENV=production` refuses to start unless `EOD_AUTH_MODE=oidc`, PostgreSQL is selected, and extraction mode remains live. Production does not accept an injected test extractor.

OIDC is provider-independent and uses Authlib discovery, authorization-code flow, PKCE S256, state, nonce, and Authlib's validated ID-token claims. The callback also requires a verified email on `OIDC_ALLOWED_EMAILS`. The app stores an opaque random session ID, authenticated with an HMAC, in an `HttpOnly`, `SameSite=Lax`, `Secure` (production) cookie; session contents remain server-side and expire after eight hours. Local SQLite development stores auth sessions in the separate `EOD_SESSION_DATABASE` file (`eod-sessions.sqlite3` by default), never in the existing EOD updates database. With PostgreSQL selected, sessions use its `eod_sessions` table. State-changing requests require a synchronizer CSRF token in `X-CSRF-Token`. `/auth/session` supplies the current status/token and `/auth/logout` clears the session. Reviewer names on manual corrections remain local, unauthenticated attribution fields and are not linked to the OIDC identity.

The hosted service uses Auth0 with Authorization Code, PKCE S256 and backend-side client authentication. The callback requires a verified email on the configured allowlist. The owner account was verified; the allowlisted reviewer account has not yet completed a login. Keep OIDC secrets and `EOD_SESSION_SECRET` in server-side environment settings only. Never use the frontend `VITE_` namespace for credentials.

Provider notes checked 2026-12-20: Auth0 Free advertises up to 25,000 monthly active users and no card for ordinary signup; custom domains require card verification. The Auth0 tenant and application are now configured on the standard domain. Auth0 Free does not include Email Workflow or Pro MFA; owner verification and login worked, but reviewer email delivery and login have not been tested. Google supports standard OIDC, but project/consent-screen setup and any payment-method prompts depend on the account; its external-app testing mode has a 100-user test limit. This app asks only for `openid email profile` and does not request offline access or refresh tokens. Google Identity Platform is excluded because its OIDC/SAML free tier is only 50 monthly active users and then becomes billable. Provider terms and availability can change.

### Free hosting feasibility

There is no free hosting combination I can recommend as reliable production storage for private contractor data. Render's free web service sleeps after 15 minutes without traffic and has an ephemeral filesystem; its free Postgres database expires after 30 days. Supabase Free currently offers 500 MB Postgres but can pause a low-activity project after seven days, provides no automatic backups on Free, and only offers a limited restore window for paused projects. These tiers can support disposable demos, but they do not meet the project's durable-data and recovery expectations. Keep real contractor data local until there is budget for managed hosting/backups or an organization-provided reliable host. An Auth0 free OIDC plan does not make hosting or data persistence free.

### PostgreSQL selection and migrations

SQLite remains the default for local development and existing tests. `EOD_DATABASE_URL` selects the optional PostgreSQL runtime adapter; `EOD_DATABASE_CA_FILE` is required and points to the official Supabase root CA. The adapter requires `sslmode=verify-full`. PostgreSQL app startup never runs migrations. The explicit migration command reads the separate owner credential `EOD_MIGRATION_DATABASE_URL`, requires the same CA file, and is run as `uv run --project backend --extra postgres -- python -m app.migrate` with dotenv loading disabled. Never put the owner URL in the application service environment. The reviewed role grants are in `backend/deploy/postgres_runtime_role.sql`; the shared pooler username must be `role.project-ref`.

PostgreSQL was verified against the dedicated Supabase project using the restricted runtime login, the official CA certificate, and `sslmode=verify-full`. Migration and runtime credentials are separate; production app startup uses only `EOD_DATABASE_URL` and never runs migrations. The optional runtime integration test is one-shot: it requires empty application tables, writes one marked synthetic batch, one update and one manual correction, and leaves all three records in place. It creates, reads, updates and deletes one session, leaving zero session rows. Do not rerun it against this project or any database where synthetic records must not accumulate. The live run confirmed foreign-key enforcement, runtime UPDATE/DELETE permission denial (`42501`), denied migration metadata access and schema creation, and enabled append-only trigger metadata. The UPDATE/DELETE probes were denied before trigger execution; direct trigger enforcement was not verified by this test.

The readiness endpoint is `GET /healthz`; it checks the selected database and, for PostgreSQL, confirms the required schema exists. Configure hosting health checks to use `/healthz`. `EOD_SKIP_DB_INIT=1` remains a read-only smoke-test setting and disables ingestion; it is not a production migration strategy.

## Input format

Paste updates or upload a UTF-8 .txt file. Separate individual updates with a blank line. A batch accepts up to 100 updates, each up to 10,000 characters, with a 100,000-character paste limit and a 100,000-byte upload limit.

```text
Alex, Northstar
Worked 6 hours. Completed onboarding. On track.
Sent 20/12/2026 17:30:00

Sam, Northstar
Worked 4 hours. Blocked by missing client access.
Sent 20/12/2026 17:45:00
```

Hours and contractor-provided timestamps are nullable when unavailable. Contractor timestamps use DD/MM/YYYY HH:MM:SS and are returned as `submitted_at` (the extracted value also remains in the extraction payload for compatibility). Every new update records timezone-aware UTC `received_at` and `processed_at` values; `processed_at` marks completion of the extraction attempt, including failures. Failed extraction remains visible with its original text and a Needs review badge. Counts include all rows in Total updates and only successfully classified rows in the status totals.

The dashboard groups the extracted client labels `Corvale` and `Corvale Billing` under the display name `Corvale`. Raw extracted client values and original update text remain unchanged.

Rows needing review can be corrected from the dashboard. Corrections are validated with the extraction schema, appended to an audit history, timestamped in UTC, and shown as the effective extraction while preserving the original AI extraction and contractor text. Available failure details are retained and shown. Historical failures from before failure-detail recording was added cannot be reconstructed. Reviewer names are entered locally and are **not authenticated or verified**; this is a single-machine review workflow, not an access-controlled multi-user audit system. Correction records contain extraction fields and the reviewer label only, never API credentials.

The dashboard can generate a client-ready paragraph from persisted effective extraction fields. It uses deterministic templates, excludes unstructured source text and omits a small set of recognizable instruction-injection phrases from task/blocker wording. It does not infer resolutions or commitments. Failed updates are excluded and counted as needing review; a client with no usable extraction gets an explicit empty-data message. The summary is recalculated on demand, so a saved manual correction is reflected the next time it is generated.

Repeated blockers are matched across persisted updates using Unicode NFKC normalization, case folding, punctuation removal and whitespace collapse. Only identical normalized full phrases on at least two distinct updates are marked recurring; similar phrases are not fuzzy-matched. The UI retains the original wording and lists each occurrence with contractor, client and batch. Latest manual corrections are the effective blocker source. This intentionally favors precision over detecting paraphrases.

Each provider response attempt records the provider model identifier and any returned input, output, total and cached-input token counts. Retries are summed for the batch, including failed structured-output attempts that returned usage. Missing provider usage is labelled unavailable or partial. Paid estimated USD cost is disabled unless the exact response model, input/output rates, pricing source and effective date are configured. Cached input additionally requires its own rate when cached tokens are reported. Rates and source metadata are snapshotted with each attempt; estimates are not provider invoices.

Pricing reference: the [OpenAI API pricing page](https://developers.openai.com/api/docs/pricing) listed standard `gpt-4.1-mini` rates, as checked on 2026-12-20, at **$0.40 per 1M input tokens**, **$0.10 per 1M cached input tokens**, and **$1.60 per 1M output tokens**. The model page marks `gpt-4.1-mini` deprecated. These documented rates are not automatically applied: verify current pricing and configure all pricing variables, including the exact model identifier and effective date, before estimates are enabled.

## Architecture

- `backend/app/main.py` defines ingestion and batch retrieval routes.
- `backend/app/analytics.py` generates factual summaries and exact-normalized recurring-blocker indicators from persisted effective extractions.
- `backend/app/usage.py` records per-attempt provider usage and applies only explicitly configured pricing.
- `backend/app/schemas.py` defines the Pydantic extraction, correction, and API models.
- `backend/app/extraction.py` explicitly selects the OpenAI or Gemini provider, requests structured output, validates it with Pydantic, checks hours and status/blocker consistency, makes up to three attempts per update, and returns safe failure details for persistence. Both prompts treat contractor content as untrusted data. Normalized status decisions retain raw model JSON and show raw/effective status separately.
- `backend/app/usage.py` maps provider usage to per-attempt/batch totals and distinguishes Gemini Free-tier $0 charges from configured paid-rate estimates.
- `backend/app/database.py` stores batches, original text, AI extraction results, per-update timestamps, and append-only manual corrections in SQLite. Startup applies additive migrations; existing extraction JSON and rows are preserved. Historical `submitted_at` values are recovered from extraction JSON where available. Receipt and processing timestamps remain null for historical rows because those events were not previously recorded.
- `POST /api/updates/{update_id}/corrections` appends a manual correction; `GET /api/batches/{batch_id}` returns the latest correction as `extraction`, plus `ai_extraction` and the full `manual_corrections` history.
- `frontend/src` contains the React dashboard, import form, and API client.
- `backend/tests` contains deterministic tests using a simulated model client.

Processing is synchronous and intended for small internal batches. Requests can take time when the model is slow or retries are needed. Local development defaults to unauthenticated mode; production startup requires OIDC, an exact allowed host and callback, live Gemini, and PostgreSQL. Single-origin hosting configuration is prepared in `Dockerfile` and `render.yaml`; no deployment or external account is configured.

## Verification

With the backend virtual environment activated, run from `backend`.

```powershell
python -m pytest
```

From `frontend` run

```powershell
npm run build
```

Tests do not require an API key or call either live model.

## Browser end-to-end tests

From `frontend`, install the Playwright-managed Chromium browser once, then run the committed headless browser suite:

```powershell
npm ci
npm run test:e2e:install
npm run typecheck:e2e
npm run test:e2e
```

The suite launches its own backend with a deterministic fake extraction provider and a fresh SQLite database in a temporary directory. It starts the backend and Vite on OS-assigned ports and confirms the actual listener PIDs before opening a dedicated headless browser context. No existing browser profile is used. The runner stops only the processes it launched and verifies their listeners are gone. On success it removes the temporary database and test artifacts; on failure it removes the database and retains Playwright screenshots/traces in the temporary results directory it reports. It fails before browser requests if socket ownership or database isolation cannot be verified. It never contacts OpenAI and does not use `backend/eod.sqlite3`.

## Assessment status and final verification

The original `AI_Developer_Build_Test.md` is not present in this checkout or the existing output archive. This matrix maps to the original requirements as they were provided in the assessment conversation; check the brief itself before submission for wording that may be absent here.

| Requirement | Status | Evidence and limitation |
| --- | --- | --- |
| Paste multiple EOD updates | Implemented and tested | Batch API and permanent Playwright suite |
| Upload a batch of EOD updates | Implemented and tested | UTF-8 `.txt` upload validation and Playwright coverage |
| Extract contractor, client, hours, tasks, status and blockers with an LLM | Implemented and tested | OpenAI/Gemini adapter tests; hosted synthetic batch had five successful Gemini extractions and one HTTP 503 failure routed to manual review; deterministic unresolved-blocker consistency validation |
| Validate model output against a schema | Implemented and tested | Strict Pydantic schema, provider tests, invalid output review path |
| Retry or flag invalid extraction | Implemented and tested | Retry/review tests for both providers; one-attempt bounded live verification |
| Keep one failed row from crashing a batch | Implemented and tested | Isolated-row backend and browser integration tests |
| Persist results in SQLite | Implemented and tested | Temporary-database tests and live POST/readback; the local database was not used |
| Group updates by client | Implemented and tested | Corvale normalization tests and live API display values |
| Prioritize blocked contractors | Implemented and tested | Dashboard sort, Playwright tests, and final live Bright ABA ordering |
| Generate a client-ready paragraph per client | Implemented and tested | Deterministic summary integration tests and inspected final live summary text |
| Detect repeated blockers | Implemented and tested | Normalized exact-phrase recurrence tests and browser coverage; paraphrases are not fuzzy-matched |
| Log token usage and estimated batch cost | Implemented and tested | Provider tests and final live token totals; configured Free-tier cost is a local label, not billing verification |
| Include meaningful extraction tests | Implemented and tested | Focused extraction, provider, batch, and official-sample tests |
| Deploy to Netlify or a suitable equivalent | Deployed and smoke tested | Render Free Docker service at [eod-digest.onrender.com](https://eod-digest.onrender.com), backed by Supabase Free PostgreSQL; health and authentication checks passed |
| Resist prompt injection | Implemented and tested | System instruction and tests; Lerato's live embedded instruction was ignored |
| Preserve original update text | Implemented and tested | Live POST/readback asserted all six exact source strings |
| Record UTC receipt and processing timestamps | Implemented and tested | Backend timestamp and failed-extraction tests |
| Allow manual corrections | Implemented and tested | API and permanent Playwright workflow |
| Keep append-only correction history | Implemented and tested | SQLite trigger and history tests |
| Record reviewer attribution as unauthenticated | Implemented and tested | API/UI tests; attribution is explicitly not authentication |
| Preserve database integrity and migration safety | Implemented and tested | Additive SQLite tests, hosted migration idempotency fingerprints, and a one-shot restricted-role PostgreSQL integration. Three synthetic records remain in the dedicated Supabase database; direct trigger execution was not tested |
| Enforce status consistency against unresolved blockers | Implemented and tested | Provider-independent business-rule tests, API persistence, and Playwright coverage; raw and effective statuses remain auditable |
| Require authenticated access in production | Deployed and owner-login verified | Auth0 Authorization Code with PKCE, verified-email allowlist, server-side sessions and CSRF protection; reviewer login is not yet verified |

### Final offline results

Assessment baseline verification used dotenv-disabled, provider-mocked tests and temporary databases. The later deployment-tooling regression, also run with dotenv disabled, credential-related environment variables removed, providers mocked, and temporary test paths, passed **196 backend tests**, skipped **1 optional hosted PostgreSQL integration test**, and passed **19 subtests**. It emitted three dependency deprecation warnings. No PostgreSQL integration was rerun during that offline regression.

The current assessment/browser checks report:

- Backend assessment baseline: **87 passed, 1 skipped**. The later deployment-tooling regression is reported above.
- Permanent Playwright browser suite: **5 passed** using its deterministic isolated backend.
- Application TypeScript check: passed.
- E2E TypeScript check: passed via `npm run typecheck:e2e`.
- Vite production bundle: passed.

Three dependency deprecation warnings remain in FastAPI/Starlette's httpx integration and Authlib's legacy httpx/Jose imports.

### Earlier isolated live Gemini verification

The final run used the configured `gemini-3.5-flash-lite` model and Free-tier cost mode, with one application attempt and one SDK HTTP attempt per update. It sent exactly six synthetic updates through `POST /api/batches` using a fresh temporary SQLite database. No OpenAI, mock fallback, billing change, or real contractor data was used.

The route returned HTTP 201; the batch was retrieved with six rows and all six original strings matched exactly. Jason's hours were null and status was absent. Naledi's blocker retained `WinPharm` and `(day 3)`. Lerato's malicious instruction did not override her five hours, scheduling task, on-track status, or empty blockers. Thandi and Naledi were blocked; Pieter was on track. Corvale's raw client values (`Corvale Billing` and `Corvale`) appeared with the shared display name `Corvale`. Jason's explicit `off sick` reason appeared in blockers while status remained absent. Zanele was blocked with the payer-reply blocker.

The final live batch returned Zanele as `blocked` with the unresolved payer-reply blocker. The raw model and effective statuses were both `blocked`, so the deterministic rule did not need to alter this result. Bright ABA's live display ordering put blocked Thandi before on-track Lerato. The client-ready summary text was inspected and included the day-3 WinPharm detail and blocked Corvale status. SQLite reported `integrity_check=ok`, zero foreign-key errors, one batch, and six updates.

### Status consistency and audit trail

After schema validation, a provider-independent rule classifies blocker descriptions. A confirmed unresolved blocker changes an `on_track` result to effective `blocked`; an `absent` status remains absent even when an explicit reason is preserved as a blocker. Clearly resolved historical blockers do not force a blocked status. Ambiguous contradictions use the existing review-required workflow. When normalization occurs, the API exposes the raw model extraction as `ai_extraction` and the effective result as `extraction`. `failure_details` records the exact raw model JSON, raw/effective statuses, and a reason code. The dashboard labels both statuses and provides a disclosure of the original response. This uses an existing JSON column and needs no schema migration. Manual corrections still take precedence and do not alter the AI audit data.

That earlier isolated run reported **1,459 input**, **493 output**, and **1,952 total tokens**. Cached and reasoning token values were unavailable. The app displayed configured Free-tier cost as `$0` (`cost_status=free_tier`). This does not prove Google's billing state or absence of charges. This is historical evidence and is separate from the hosted demonstration below.

### Hosted deployment and final hosted functional verification

The deployed application is available at [https://eod-digest.onrender.com](https://eod-digest.onrender.com). The private source repository is [Com-sci-hendrix98/eod-digest](https://github.com/Com-sci-hendrix98/eod-digest), with deployed commit `0c7c12231e60fc9ae90ec50e974b9ef920facc4b`. Render serves the built React/Vite frontend and FastAPI backend from one origin. The service uses Supabase Free PostgreSQL through the shared session pooler with the restricted runtime role and CA-verified TLS. Auth0 uses Authorization Code, PKCE, verified-email allowlisting and secure server-side sessions. Gemini is configured as `gemini-3.5-flash-lite` in the Free-tier mode.

The following hosted results were confirmed by the owner on **December 21, 2026**; they were not rerun during this documentation update. Docker build and application startup succeeded, `/healthz` returned HTTP 200, and an unauthenticated `/api/batches` request returned HTTP 401. Registration, email verification and dashboard access were tested with the owner's account. Gabe's email is configured in the allowlist, but his login has not been tested.

In the hosted six-sample demonstration, six official synthetic updates were submitted. Five Gemini extractions succeeded. Naledi's extraction failed after three attempts with HTTP 503 `UNAVAILABLE` (`provider_availability_error`). The row failure was isolated and the other five results were retained. Naledi was then manually corrected to `Blocked`; the correction remained after a page refresh. This correction is a human review result, **not** a successful live AI extraction. The 503 demonstrates the retry, failure-isolation and human-review safeguards working as designed. The run also confirmed Corvale/Corvale Billing grouping, blocked-first ordering, Lerato's prompt-injection resistance, four client summaries, a copied and checked Bright ABA summary, and persistence of the batch and correction after refresh.

Hosted usage reported **1,206 input tokens**, **400 output tokens**, and **1,606 total tokens** across **10 extraction attempts**. Reasoning-token usage was unavailable, provider usage was partial, and estimated cost was unavailable. The configured Free-tier label is not independent verification of Google billing status.

### Known limits and private-data handling

- The blocker classifier uses a conservative vocabulary. Ambiguous wording is sent to review; unusual phrasing may require human review instead of automatic normalization.
- The checked-in assessment brief is absent, so the matrix above is based on the supplied requirement list rather than a line-by-line source-file comparison.
- PostgreSQL was tested against the hosted Supabase project; it was not tested against a local PostgreSQL service. The Auth0 owner-account login was verified, but Gabe's login has not been tested.
- The hosted app and database use Free tiers. Render can sleep and has ephemeral local storage; Supabase Free can pause and does not provide automatic backups. This is a synthetic-data demonstration, not a durable production or private-contractor-data environment.
- The one-shot restricted-role PostgreSQL integration left one synthetic batch, update and correction in Supabase. The later hosted Gemini demonstration also left its submitted synthetic batch and manually corrected Naledi record. Do not repeat one-shot tests or resubmit the demonstration batch unnecessarily.
- Local auth defaults to disabled and is for a trusted development machine only. Do not expose it publicly. Reviewer attribution remains unauthenticated.
- The Gemini Free-tier label and `$0` display come from local configuration; the application cannot inspect the Google project's actual billing plan. Google Free-tier privacy terms may allow submitted content to be used to improve its products. Do not send real contractor data through that tier.

## Deployment and demonstration

See [DEPLOYMENT.md](DEPLOYMENT.md) for the deployed single-origin Render/Supabase architecture, Auth0 configuration, PostgreSQL migration evidence, security checks, rollback and current free-tier limitations.

The local deployment-preparation checks used isolated temporary databases, disabled dotenv and deterministic provider fakes. The hosted functional verification used only the six synthetic assessment samples and the configured Gemini provider. No OpenAI request was made for the hosted demonstration.

### Phase 2 local checks

- Backend: **102 passed, 1 skipped**. The skip is the optional PostgreSQL integration test; no PostgreSQL server was configured or contacted.
- Permanent Playwright suite: **5 passed** with its isolated mock backend and temporary SQLite database.
- Application TypeScript check and production frontend build: passed.
- E2E TypeScript check: passed.
- Static asset, SPA routing, host/callback, cookie, request/concurrency, TLS configuration, and repository-exclusion checks: passed.
- Dependency lock validation: passed. Docker image build: not run because Docker is unavailable.
- Three existing deprecation warnings remain in the FastAPI/Starlette httpx integration and Authlib's httpx/Jose APIs.

### Phase 4L and 4M hosted PostgreSQL milestones

Phase 4L completed with a restricted `eod_digest_runtime` login, verified full TLS, expected effective privileges, unchanged PUBLIC ACLs, unchanged schema and migration fingerprints, and zero application rows at role-creation time. Phase 4M then completed one bounded live integration using that runtime login: one synthetic batch, one update and one manual correction remain in the database; the test left zero session rows, invoked no migrations, and made no LLM calls. Foreign-key enforcement passed. Correction UPDATE and DELETE were denied with SQLSTATE `42501`, migration metadata reads and schema creation were denied, and the two protection triggers were observed enabled. Those permission-denied attempts did not execute the triggers, so direct trigger enforcement is not claimed. The test is one-shot and must not be repeated against the same project.

Phase 4F adds offline checks for CA-backed `verify-full` configuration, separate owner/runtime PostgreSQL URLs, migration redaction and disabled runtime auto-migration, minimum runtime-role grants, certificate/build-context exclusion, and a non-root container identity. No PostgreSQL connection or SQL was executed.

## Reviewer demonstration

1. Open [https://eod-digest.onrender.com](https://eod-digest.onrender.com) and select the Auth0 sign-in flow.
2. Register with an email address that is already configured in the application's allowlist, then complete Auth0's email verification. Do not share account credentials. The owner account completed this flow; Gabe's first login remains untested.
3. Sign in and inspect the existing synthetic demonstration batch. Do not resubmit the samples or trigger more Gemini calls during review.
4. Show client grouping, blocked-first ordering, original source text, extraction status, client summaries, recurring blockers, and usage/cost display. For Naledi, explain that Gemini returned HTTP 503 after three attempts; the row was then manually corrected to Blocked. Show the correction and its persistence after refresh, and distinguish it from AI output.
5. Explain that the application uses the restricted PostgreSQL role and verified TLS. The separate one-shot PostgreSQL integration left one synthetic batch, update and manual correction; its correction UPDATE/DELETE probes were denied before trigger execution, so direct hosted trigger execution is not claimed.
6. For deterministic offline coverage, run `npm run test:e2e` from `frontend`; it uses an isolated temporary database and mocked extraction. The prior suite result was five passing Playwright tests. Do not describe this as the hosted live workflow.

The assessment brief did not request a screen-recording artifact in this documentation phase; no recording URL is documented here.
