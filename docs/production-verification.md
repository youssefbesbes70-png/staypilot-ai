# StayPilot AI production verification

## Public portfolio release (2 December 2026)

The permanent public URL is [staypilotai.vercel.app](https://staypilotai.vercel.app).
The HTTPS root automatically opens the synthetic demo landing. A new Chrome context
has no Vercel login, StayPilot credentials, or account creation step. The previous
production hostname remains assigned as a working alias. The preferred
`staypilot-ai.vercel.app` and `staypilot-demo.vercel.app` were already serving deployments.
Deployment-specific URLs remain unsuitable for portfolio links and may require Vercel SSO.

The anonymous application was deployed and verified on Vercel Production from `428d0ed`. Application commit `a44d620` fixed the concurrency handoff from completed voice streams to HTTP message submission. Two fresh Chrome contexts
started simultaneously, established different secure HTTP-only cookies, and each processed
a different synthetic guest request. Their tickets, conversations, and cases stayed separate.
The same browser retained its state on reload and in another tab. Scenario Lab loaded
its synthetic data and one visitor could not access the other's replay ID. Reset Demo cleared
the first visitor's tickets, cases and replay while preserving the second visitor's ticket.
A foreign-origin reset returned 403. API docs and the restricted source-data route returned 404.

| Production check | Result |
| --- | --- |
| Gemini | Actual guest replies returned Gemini mode with `gemini-3.5-flash-lite`. |
| Gradium | An actual WebSocket produced a transcript before finish, buffered WAV produced text, and synthesis returned valid nonempty WAV audio. On `a44d620`, a clean production Chromium run also verified synthetic microphone input, text before Stop, completed transcript submission, and automatic playback. Physical microphone behavior and autoplay in other browsers were outside this test. |
| Tavily | An actual noncached research request returned three usable public sources. |
| ClickHouse | Actual sync created nonzero metrics and an immediate repeat returned identical totals. A second production check proved that a fresh visitor's empty metrics stayed empty while a separately populated visitor had nonzero metrics. |
| Neon | Browser reload and a new tab retained the correct visitor state. Separate local app instances also passed shared TLS PostgreSQL persistence and isolation. A forced Vercel cold-start test was outside this run. |

Automated release regression passed 121 Python tests, including the TLS PostgreSQL
judge and portfolio suites, and four Node voice tests. The portfolio regression covers
anonymous entry, cross-instance state, expiry, reset, and provider-budget fallback.
The defaults cap two-hour sessions at 40 concurrently retained schemas and 150 writes per
session, with 10 provider-capable requests per visitor and 75 project-wide per UTC day.
These count eligible requests, with separate provider token and service quotas.
Public data contains fictional fixtures only, and ClickHouse exports allowlisted event fields.
No credentials or service plans were changed.

## Historical protected-judge checks

The material below documents the earlier single-session judge deployment. Its password
instructions apply to judge mode only. Use the permanent public hostname above for the
portfolio release.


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
| Authenticated production guest reservation and Operations | Verified. Both returned HTTP 200. Sign-out returned HTTP 303. |
| Gemini | Verified. A fresh authenticated guest turn returned an assistant reply in Gemini mode using `gemini-3.5-flash-lite`. |
| Gradium | Live WebSocket transcript arrived before finish. Buffered WAV transcription returned text. Speech synthesis returned nonempty WAV audio. Browser microphone capture and autoplay remain unverified. |
| Tavily | Fresh production research returned four usable sources. |
| ClickHouse | Two successive production syncs returned identical nonzero aggregates with no queued rows. This verifies repeat-sync behavior for the tested run. |
| Neon | A new synthetic guest turn was read over a fresh client connection. A cold-start production test was not performed. |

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

## Permanent domain and deployment URLs

A fresh HTTP comparison on 30 November 2026 showed that the permanent domain and the
current individual deployment URL resolve to the same Ready deployment in Vercel.
The permanent domain serves the app (`/` 307 to `/demo`, sign-in 200, health 200,
unauthenticated partner API 401). The individual URL redirects the equivalent requests
to Vercel SSO with HTTP 302 before the app handles them. The preceding individual URL
showed the same SSO redirect. The app's secure session cookie is scoped to the host
that issued it. Start at the permanent domain and use that host throughout a demo session.
Deployment Protection remains enabled.

The project owner confirmed that all four integrations showed **Configured** and ran the
authenticated smoke test on the permanent domain. The live results are recorded above.
The original Gemini key was rejected by Google's API during a separate synthetic probe.
The production guest response does not expose the provider's error reason, so the
provider error was observed directly rather than inferred from the smoke test assertion.
The project owner replaced the Production key. Vercel reports the resulting deployment
as Ready on the permanent alias and the public health check returns HTTP 200. The repeat authenticated guest turn returned deterministic mode. The replacement key's
provider call reported `provider_unavailable`. That code groups multiple failure causes.
Production now uses `gemini-3.5-flash-lite`, which Google lists for standard Free Tier
input and output. The JSON schema, low thinking setting, validation and deterministic
fallback stay in place. Future audits distinguish HTTP 503 from other upstream server
and transport errors. An authenticated `--gemini-only` run on the permanent domain
verified that `gemini-3.5-flash-lite` returned a reply in Gemini mode after deployment
of application commit `0d090d8`.
[Gemini Developer API pricing](https://ai.google.dev/gemini-api/docs/pricing)
[Vercel environment variable types](https://vercel.com/changelog/environment-variables-now-use-config-and-secret-types)

## Run the authenticated HTTP checks

From the publication repository in a terminal, run the command below. It prompts for
the existing password without echoing it, or uses an environment variable supplied by
your secret manager. Sign out in other browsers first to release the single demo session.
Use only synthetic speech in the file and supply a mono 24 kHz, 16-bit PCM WAV lasting
up to ten seconds.

```powershell
.\.venv\Scripts\python.exe scripts/verify-production.py --wav C:\path\to\synthetic-speech.wav
```

The script sends a synthetic Wi-Fi message, checks its returned Gemini mode, reads the
stored turn through a fresh client, tests Gradium's WebSocket and buffered endpoints,
checks the generated WAV, requests a fresh Tavily search, and compares two successive
ClickHouse aggregates. It prints check names and results. A fresh client connection
demonstrates persistence across requests. Identifying a different Vercel worker or forcing
a cold start requires separate infrastructure evidence.

## Verify browser microphone and automatic playback

1. Use a desktop Chrome or Edge tab on [the permanent domain](https://staypilot-ai-six.vercel.app).
   Sign in and choose **Guest Concierge**. Open developer tools, select **Network** and filter
   for **WS**. In the concierge, click the microphone and allow access for this site.
2. Say "The Wi-Fi is slow in the apartment. Can you help?" Pause briefly before clicking
   **Stop**. Confirm that transcript text appears before stopping and that the browser shows
   an HTTP 101 upgrade for `/api/guest/voice/stream` with text frames while the microphone is active.
3. Review the transcript and click **Send**. Wait for the reply and listen for audio to start
   automatically, without clicking Play. Check that `POST /api/guest/voice/speak/<message-id>`
   returned HTTP 200 with `audio/wav`. If browser autoplay is blocked, check that the offered
   Play control plays the same reply once and record autoplay as blocked in that browser.
4. Attach the synthetic WAV in the concierge and confirm that the buffered `/transcribe`
   request produces editable text. Sign out at the end.
