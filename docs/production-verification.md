# StayPilot AI production verification

## Production deployment

On 30 November 2026 Vercel reported a Ready Production deployment for application commit
`373bb2b` with [the public domain](https://staypilot-ai-six.vercel.app) assigned to it.
The root redirects to `/demo`, which serves the StayPilot sign-in form as HTTP 200 HTML.
The live health endpoint returned HTTP 200. Direct browser navigation to the guest and Operations
pages redirects to sign-in while anonymous API requests receive HTTP 401 JSON. A same-origin
incorrect password returned HTTP 401 HTML and a cross-origin login attempt returned HTTP 403.

The previous release returned raw HTTP 401 JSON and a Basic challenge on the second request
in the root redirect chain. The new browser form uses the existing PostgreSQL-backed lease.
Tabs sharing the same browser profile share a secure two-hour cookie. Signing out releases the
lease immediately. A competing browser sees a message explaining when it can sign in.
Sign-in attempts have a shared limit alongside the existing authenticated API budgets.

## Production configuration

Before the change, the Production environment list contained the four enable flags but omitted
the credentials that the runtime requires. The app reads Vercel process values ahead of any
local configuration. The Gradium controls depend on the resulting configuration status.

The verified allowlist was copied into Production using CLI stdin. Sensitive inputs were stored
as Vercel Secrets. The existing Neon URL and demo password were preserved.

- Gemini requires `GEMINI_API_KEY` and `LLM_ENABLED`. The working `LLM_PROVIDER` and `LLM_MODEL` settings were copied too.
- Gradium requires `GRADIUM_API_KEY` and `GRADIUM_ENABLED`.
- Tavily requires `TAVILY_API_KEY` and `TAVILY_ENABLED`.
- ClickHouse requires `CLICKHOUSE_HOST`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD` and `CLICKHOUSE_ENABLED`. The working port, database and TLS settings were copied too.
- Production sets `STAYPILOT_DEMO_CLOCK=2026-12-12T12:00:00+00:00` and
  `STAYPILOT_SYNTHETIC_ANALYTICS=true`. Hosted defaults match those settings.
  Analytics export remains scoped to the synthetic reservations.

## Verification

| Area | Status |
| --- | --- |
| Public production entry, health and access boundary | Verified live |
| Sign-in, browser conflict, logout, PostgreSQL state across app instances, rate limits, Scenario Lab | Passed against disposable local PostgreSQL |
| Authenticated production guest reservation, concierge and Operations | Requires the existing demo password |
| Gemini response and Tavily search | Production configuration confirmed. Authenticated smoke tests pending. |
| Gradium controls, genuine live transcription, automatic playback and buffered fallback | Production configuration confirmed. Synthetic ASGI relay and Node voice tests passed. Live browser checks pending. |
| ClickHouse sync, repeat sync without duplicates, Neon persistence after a fresh invocation | Authenticated production checks pending. |

The suite passed 120 Python tests including the TLS PostgreSQL regression and all four Node voice tests.
Vercel documents Python WebSockets with Fluid compute, which this project enables. The deployed
function has a 90-second invocation limit. Production success requires a browser WebSocket
upgrade followed by a real Gradium partial transcript and a completed turn. The buffered HTTP
fallback remains available when streaming fails.
[Vercel Python ASGI and WebSockets](https://vercel.com/i/wsgi-vs-asgi)
[Vercel WebSocket availability](https://vercel.com/changelog/websocket-support-is-now-generally-available)

## Authenticated production smoke test

1. Open the public domain and enter the existing demo password in the browser. Keep Guest and
   Operations in the same browser profile. Refresh both pages and confirm the simulated in-stay time.
2. In Guest Concierge, send a benign synthetic support message and check the Gemini result in
   Operations. Record a short browser microphone turn and check for a partial transcript while
   speaking and automatic playback of the resulting reply. Upload a short synthetic WAV to exercise
   the buffered path separately.
3. In Operations, use public research for the synthetic incident and verify the Tavily results.
   Sync synthetic analytics twice and check that the second run adds no duplicate events.
4. Reload both views and confirm that the same operations records are still present.
   Sign out on the demo landing page, then check that protected pages require a fresh sign-in.

No additional dashboard changes are required for the configuration above. Credential rotation
belongs in Vercel Project Settings under **Environment Variables** and requires a fresh Production
deployment. [Vercel environment variable management](https://vercel.com/docs/cli/env)
