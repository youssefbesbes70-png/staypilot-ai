# Deploy the synthetic StayPilot demo on Vercel Hobby and Neon Free

Deploy the sanitized repository only. This deployment is for one judging browser at a time. The operator and guests in that browser share synthetic state. The local Windows launcher remains available.

## 1. Create the database in Neon

1. Sign in to [Neon Console](https://console.neon.tech/) and keep the **Free** plan.
2. Select **New Project**. Name it `staypilot-demo`, choose a region near the Vercel function, and use the default PostgreSQL version.
3. In **Project Dashboard â†’ Connect**, select the new branch, database and role. Turn on **Connection pooling**. Copy the URI for the pooled host. Keep `sslmode=require` or stricter TLS settings and preserve any other settings Neon supplies. Treat the entire URI as a secret. Do not use a database with existing or private reservations.
4. Do not import a SQL dump or run the local seed script against Neon. At startup the app creates its current tables and inserts the two authored synthetic stays under transaction locks. Concurrent cold starts reuse the same rows.

[Neon connection setup](https://neon.com/docs/connect/connect-from-any-app) Â· [Neon connection pooling](https://neon.com/docs/connect/connection-pooling) Â· [Neon plans](https://neon.com/docs/introduction/plans)

## 2. Import the project into Vercel

1. After approving and pushing the deployment commit, sign in to [Vercel](https://vercel.com/) under your personal Hobby account.
2. Choose **Add New â†’ Project â†’ Import Git Repository** and select `youssefbesbes70-png/staypilot-ai`.
3. Set **Root Directory** to the repository root. Select **FastAPI** if it is not detected. Keep the default install, build and output settings. The root `app.py` exposes the app and `.python-version` selects Python 3.14. Use `vercel.json` from this tree.
4. Under **Project → Settings → Functions → Fluid Compute**, confirm it is enabled and save if needed. The repository also sets "fluid": true. The configured function cap is 90 seconds. If setting a region, choose one near Neon. Do not add a second Uvicorn server or an `/api` rewrite.
5. Before clicking **Deploy**, add the Production environment variables below. Set Preview variables only if using a separate disposable Neon database and separate judge password for previews. Do not share a production database between previews and the judging deployment.

[Vercel FastAPI setup](https://vercel.com/docs/frameworks/backend/fastapi) Â· [Python runtime](https://vercel.com/docs/functions/runtimes/python) Â· [Function limits](https://vercel.com/docs/functions/limitations) · [Fluid Compute settings](https://vercel.com/docs/fluid-compute)

## 3. Set server-side environment variables

Use **Configure Project â†’ Environment Variables** during import, or **Project â†’ Settings â†’ Environment Variables** before redeploying. Keep provider switches off until the protected core demo works. Keep the database URI and password encrypted/server-only. Never use a public frontend prefix for them.

| Variable | Set to |
| --- | --- |
| `DATABASE_URL` | Pooled Neon URI from Connect, with TLS required |
| `STAYPILOT_DEMO_PASSWORD` | Random password, at least 32 characters. Generate one in your password manager and share it with the judge privately. |
| `STAYPILOT_DEMO_CLOCK` | `2026-12-12T12:00:00+00:00` for the in-stay demo and analytics |
| `STAYPILOT_SYNTHETIC_ANALYTICS` | `true` only when testing ClickHouse with the synthetic clock |
| `LLM_ENABLED`, `GEMINI_API_KEY` | Enable Gemini and set its server-side key. Optionally set `LLM_PROVIDER=gemini`, `LLM_MODEL` to an available validated model, and `LLM_TIMEOUT_SECONDS`. |
| `GRADIUM_ENABLED`, `GRADIUM_API_KEY` | Enable voice and supply its key. `GRADIUM_VOICE_ID` is optional. |
| `TAVILY_ENABLED`, `TAVILY_API_KEY` | Enable public lookup and supply its key. Optional `TAVILY_DEMO_ISP` or `TAVILY_DEMO_EQUIPMENT` accept allowlisted fixture labels only. |
| `CLICKHOUSE_ENABLED`, `CLICKHOUSE_HOST`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD` | Enable export and use a scoped demo account. Optional `CLICKHOUSE_PORT` defaults to 8443 and `CLICKHOUSE_DATABASE` defaults to `default`. Leave `CLICKHOUSE_SECURE=true`. |

Stay within the provider quotas. Set provider-side hard usage caps where offered. Vercel and Neon free plans do not cover third-party API usage. Use a separate free or capped partner account, or leave the partner disabled.

## 4. Deploy and protect access

1. Click **Deploy**. After success, visit the Vercel HTTPS URL at `/api/health`. It exercises startup and reports app availability independently of partner availability.
2. Open the production root URL and enter the demo password on the StayPilot sign-in page. Guest and Operations tabs in the same browser profile share the two-hour session. Use **Sign out** on the demo landing page to release the session for another browser.
3. If you must switch browser immediately, rotate the password in Vercel and redeploy. Access and staff/guest cookies from the previous password cease to work on the new deployment. If Vercel platform protection prompts first, sign in there if enabled, then use the appâ€™s judging credentials.
4. Confirm that an incognito request to `/operations` or `/api/tickets` without a session returns **401**. Use a single dedicated Neon database per deployment. Do not enter actual guest data. End the demo by disabling partner flags and redeploying or removing public routing.

The app enforces one Neon-backed judging lease, same-origin HTTPS checks for writes and WebSockets, a shared 12/minute and 80/day budget for provider-capable endpoints, and a separate 120/minute API allowance for ordinary traffic. The budget counts attempts, including failed or cached requests, and resets on UTC boundaries. Credentials are required for all operational routes. Public health probes and platform-served static assets contain no guest or operational data.

## 5. Verify all four integrations

1. **Gemini:** In the guest concierge, submit a synthetic Wi-Fi fault. Check the Agent decision or partner panel for live mode. Type that the connection works now and verify no unnecessary maintenance ticket.
2. **Gradium:** Open your browserâ€™s network panel and start the microphone. Confirm a **101** upgrade on `/api/guest/voice/stream`, partial text before Stop, and editable draft text afterward. Submit the voice-originated draft and wait for the validated reply to play. A typed reply should stay quiet. If autoplay is blocked, click Play once. If the socket fails, try **Record without live transcription** or a valid 24 kHz mono PCM WAV.
3. **Tavily:** Create a synthetic cleaning case. In Operations open Cases and use the public laundry research action. Verify source links and unverified labels.
4. **ClickHouse:** With the synthetic clock and export flag set, open Analytics and sync twice after the last event. The totals should match. Keep the export scoped to the supplied synthetic fixtures.
5. **Persistence:** Create a ticket and advance a Scenario Lab run. Reopen the original browser after a cold start or redeploy with the same database and password. Check the ticket, replay and idempotent retries. Scenario Lab keeps commands in PostgreSQL for up to 24 hours. Synthetic replay views are rebuilt from those commands in temporary SQLite, with a cap of 12 retained runs.

## Persistence and compatibility checks

PostgreSQL uses psycopg and the Neon transaction pooler, with client-side pooling and prepared statements disabled. SQLAlchemy creates the complete PostgreSQL schema for a new database. The original additive SQLite migration still runs for local SQLite. Application timestamps are stored as naive UTC in both engines. Authorization deadlines and request quotas use the real UTC clock, separate from the simulated operations clock.

PostgreSQL transaction-scoped advisory locks serialize work deduplication and seeding. Replay commands, provider observations and the analytics cursor survive worker changes. A short database lease prevents simultaneous microphone streams across workers. PostgreSQL schema upgrades for future releases should use an explicit staged migration. Existing SQLite files are not converted or uploaded by this deployment.

Run the local suite with the public dependencies on Python 3.14. For the cross-instance regression, set `STAYPILOT_TEST_DATABASE_URL` to a fresh disposable TLS-enabled PostgreSQL database. The test creates schema and synthetic work, verifies sessions and request limits, and exercises the ASGI WebSocket with a synthetic provider. The hosted Vercel, Neon pooler and live partner connections still require the deployment smoke tests.

## 6. Troubleshooting

| Symptom | Check |
| --- | --- |
| Startup/import fails | Set the database URI and password before the first build. Check pooled host, TLS parameters, role permissions, and that no unrelated reservations are present. |
| 401, 403 or 409 | Sign in at `/demo` in the same HTTPS browser. Check that the request has the expected origin. A 409 at login means a different browser holds the lease. |
| 429 | Wait until the next minute or the next UTC day if the daily allowance is spent. Avoid rapidly polling provider-capable actions. |
| 404 assets | Verify the repository root, the FastAPI framework preset, and the frontend bundle include pattern. Test both `/guest-assets/` and `/operations-assets/` with a named file. |
| 413 or audio upload error | Use a short 24 kHz mono PCM WAV. The app caps upload at 1.5 MB and capture at 15 seconds for WAV and 30 seconds for streaming. |
| Socket closes or never upgrades | Check Fluid Compute, same-origin HTTPS, microphone permission, and the Vercel request log. Current Vercel docs describe Python ASGI support on Fluid Compute, with the connection pinned and bounded by function duration. The hosted upgrade itself requires the smoke test above. The Gradium relay has its own shorter limit and retains the buffered fallback. |
| Slow first request | Neon Free and Vercel can go idle. Warm the protected demo before judging. Keep the database and function regions close. |
| Partner is offline | Check key, switch, quota, and provider status. Core workflows still run with deterministic fallback. ClickHouse can be retried. |

No cloud deployment or Neon provisioning has been performed. Local Uvicorn remains the backup where the hosting feature, quotas, or partner availability are insufficient. In PowerShell from the sanitized root, run `.\scripts\start-demo.ps1 -InStayDemo`. That launcher explicitly uses its own SQLite file.

[Vercel WebSockets and limits](https://vercel.com/docs/functions/websockets) Â· [Gradium streaming protocol](https://docs.gradium.ai/guides/speech-to-text)

## Public portfolio mode

Use the production project alias `https://staypilotai.vercel.app`. Set Production
`STAYPILOT_PUBLIC_DEMO=1` and keep the existing TLS Neon URL and deployment secret in Vercel.
The secret stays server-side for session hashing. Visitors never type it. Disabling the flag
restores the protected judge mode on the next deployment.

Each visitor gets two hours, up to 150 mutable requests and up to 10 live provider-capable
requests per UTC day. The defaults also cap each IP at 20 new sessions and 24 provider-capable
requests per day, with 75 daily provider-capable requests and three concurrent live slots
across the project. Individual provider calls may be retried by their clients. These are
application budgets and are separate from hosting and provider quotas. When the live budget
is exhausted, the guest and agent text endpoints use deterministic support. Public
requests are capped at 32 KiB for non-audio bodies and 600 KB for WAV uploads. The
existing message validation, audio duration bounds and provider timeouts still apply. Voice, research
and sync return a bounded unavailable response.

The database admits at most 40 active or pending-cleanup visitor schemas. Expired schemas and
counter buckets are cleaned opportunistically on new arrivals, with a two-minute grace period
for requests already in progress. This bounds concurrent schema storage but does not estimate
provider credits, Neon compute or Vercel memory consumption. Monitor the free-tier dashboards
following public sharing. Deployment-specific Vercel preview URLs can still require Vercel SSO.

Every limit below is an optional environment variable with the prefix `STAYPILOT_PUBLIC_`.
Values must be positive integers.

| Suffix | Default |
| --- | ---: |
| `TTL_SECONDS` | 7200 |
| `SESSIONS_MAX` | 40 |
| `CREATES_IP_DAY` | 20 |
| `REQUESTS_SESSION_MIN` | 100 |
| `REQUESTS_IP_MIN` | 180 |
| `REQUESTS_GLOBAL_MIN` | 450 |
| `WRITES_SESSION_LIFETIME` | 150 |
| `REPLAY_SESSION_MIN` | 12 |
| `RESETS_SESSION_MIN` | 3 |
| `PAID_SESSION_DAY` | 10 |
| `PAID_IP_DAY` | 24 |
| `PAID_GLOBAL_DAY` | 75 |
| `PAID_GLOBAL_CONCURRENT` | 3 |
