# Architecture and operational engine

FastAPI owns the request lifecycle, SQLite session factory, schema migration, provider clients, and isolated replay service. The guest and Operations pages use same-origin HTTP and WebSockets. The API exchanges structured interpretation with Gemini only for eligible messages. Deterministic evidence, reservation scope and the playbook control actual actions. The opening response is grounded in the work that was actually created, updated or withheld.

| Layer | Main modules |
| --- | --- |
| Intent and grounding | `backend/agents`, `services/issue_classifier.py` |
| Guest decision and work | `services/conversation_service.py`, `guest_workflows.py`, `action_executor.py`, `ticket_service.py` |
| Priorities and options | `services/operational_priority.py`, `operational_cases.py`, `alternative_apartments.py` |
| Voice | `routers/voice.py`, `services/voice_stream.py`, `frontend/guest/voice-pcm.js` |
| Research and export | `services/external_research.py`, `partner_analytics.py` |
| Replay | `data/public-replay.json`, `services/scenario_replay.py`, `routers/arbio.py` |

SQLite stores submitted messages, tickets, cases, evidence and audit records. Resolution evidence is scoped to the relevant stay. Confirmed guest recovery can close eligible isolated pending work. Shared system restoration needs independent evidence. Relocation is a simulated path and requires staff review and consent to a specific offer.

Scenario Lab uses a separate temporary database for each run. Time advances on recorded events. Conditions can block events. A dated synthetic notice and the shared-loop mapping link matching front-building cases, and the rear boiler stays independent.

## Partner boundaries

- Gemini interprets eligible messages and can assist staff review. It cannot grant access, dispatch or approve spending.
- Gradium processes user-initiated audio with server credentials. The relay checks the existing seeded guest session and origin. The TTS endpoint derives audio from an eligible stored reply.
- Tavily uses staff-triggered constrained public queries. Source material stays unverified and does not become policy.
- ClickHouse receives allowlisted fields from the synthetic demo scope. Stable event identifiers and a persisted cursor support retries.

## Public portfolio isolation

Vercel Production can opt in with `STAYPILOT_PUBLIC_DEMO=1`. Every browser receives a random
host-bound HTTPS cookie and an independently seeded PostgreSQL schema. The secret for hashing
visitor identities and IP limits is the existing server-side deployment secret. The middleware
requires a registered, unexpired cookie before opening a schema and routes only allowlisted
synthetic endpoints. PostgreSQL applies a transaction-local search path with no fallback to
the hosted judge schema. Session factories, replay data and partner observations use the same
request-local tenant selection across workers.

Reset truncates mutable tables only inside the current schema and preserves synthetic units and
reservations. Transaction advisory locks keep it from racing an in-flight write or voice session.
Independent HTTP and WebSocket provider slots let a browser submit a finished transcript
while the socket completes its audit. Both use the same global concurrency cap.
ClickHouse projection emits synthetic aggregates with a separate run ID per visitor and per reset.
Reset does not delete already exported anonymous aggregate rows from ClickHouse. The
existing ClickHouse table has no application-managed TTL.
