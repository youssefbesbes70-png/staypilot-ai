# StayPilot AI

**Autonomous Hospitality Operations Intelligence**

StayPilot turns guest messages into validated troubleshooting, prioritized work, and clear handoffs across hospitality teams.

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![SQLite](https://img.shields.io/badge/Storage-SQLite-003B57)
![WebSocket](https://img.shields.io/badge/Voice-WebSocket-4E5E39)

Built for **Big Berlin Hack 2026 — Arbio Challenge**. This edition runs entirely on fictional stays and operational records.

**[Live Demo](https://staypilotai.vercel.app/) | [Watch Demo Video](https://drive.google.com/file/d/1ou9JttH-9p2BCZkgpr6yymkusZwukH4V/view?usp=sharing)**

[![Watch the StayPilot AI demo video](docs/screenshots/landing.jpg)](https://drive.google.com/file/d/1ou9JttH-9p2BCZkgpr6yymkusZwukH4V/view?usp=sharing)

[Application screenshots](#application-screenshots) · [Demo walkthrough](docs/demo.md)

## Contents

- [The problem](#the-problem)
- [Our solution](#our-solution)
- [Key features](#key-features)
- [System architecture](#system-architecture)
- [Operational decision pipeline](#operational-decision-pipeline)
- [Demonstrated workflows](#demonstrated-workflows)
- [Partner technologies](#partner-technologies)
- [Technology stack](#technology-stack)
- [Repository structure](#repository-structure)
- [Installation](#installation)
- [Environment variables](#environment-variables)
- [Routes and API](#routes-and-api)
- [Testing and verification](#testing-and-verification)
- [Privacy and security](#privacy-and-security)
- [Current limitations](#current-limitations)
- [Developer](#developer)
- [License](#license)

## The problem

Hospitality teams handle repeated connectivity questions, housekeeping requests, maintenance faults, urgent access issues, and guest changes at the same time. Treating each message as independent can produce duplicate work, bury urgent cases, and obscure whether several stays share one infrastructure fault. Teams need a reliable account of what happened, the current owner, and what still needs verification.

## Our solution

The concierge interprets messages in reservation and conversation context. Backend rules validate each proposed action, then persist scoped work, decisions, evidence, and a reply. Staff get a shared queue, a human inbox, and operational cases that evolve as evidence and guest needs change.

## Key features

| Area | Implemented behavior |
| --- | --- |
| Guest concierge | Answers scoped text questions, identifies multiple independent issues, reuses active work, offers bounded troubleshooting, and records guest-confirmed recovery. |
| Voice | Streams microphone frames to Gradium, renders partial words in an editable draft, and submits only on Send. Voice replies play automatically where the browser allows it. Typed replies have optional playback. Buffered capture and WAV upload are available. |
| Operations | Creates or reuses tickets, maintains a cross-reservation queue, and assesses guest urgency separately from repair priority. Polling refreshes assessments without making additional model calls. |
| Safety and staff | Detects urgent hazards during human ownership, gives immediate safety guidance, records work for internal review, and keeps ownership with staff. Copilot presents grounded context and suggested replies. |
| Resolution and replanning | Central cases link evidence and departmental work. Staff can review repair and relocation paths, evaluate candidates, record and withdraw proposals, and require consent for a specific authorized simulated offer. Guest withdrawal clears obsolete requirements without losing previous evidence. |
| Shared infrastructure | The replay correlates matching symptoms, infrastructure mappings, and dated evidence. Independent boilers and reservation-specific access faults remain separate. |
| Research and analytics | Tavily retrieves public evidence with provenance and verification status. ClickHouse syncs synthetic audit-derived metrics with retry and duplicate protection. |
| Scenario Lab | A dated, isolated replay exercises conditional events, private versus shared equipment, and staff decisions. Reset clears the replay state without altering ordinary operations. Optional partner outages leave core workflows available. |

## System architecture

```mermaid
flowchart LR
    G[Guest concierge] -->|Explicit submit| API[FastAPI]
    O[Operations dashboard] -->|Work, inbox, cases and replay| API
    API --> I[Structured interpretation]
    I <-->|Scoped context and validated JSON| GEM[Gemini]
    I --> A[Deterministic playbook and action validation]
    C[Reservation context and policy] --> A
    A --> T[Ticket, incident and case services]
    T --> P[Guest and repair priority]
    T --> R[Resolution and relocation assessment]
    T --> DB[(SQLite work and audit)]
    DB --> H[Human copilot]
    H --> O
    G -->|Same-origin PCM WebSocket| V[Server voice relay]
    V <-->|Server credentials| GR[Gradium STT]
    V -->|Partial words| G
    API -->|Authorized stored reply| TTS[Gradium TTS]
    TTS --> G
    API -->|Staff-authorized public lookup| TV[Tavily]
    TV --> O
    DB -->|Allowlisted synthetic counters| CH[ClickHouse]
    CH --> O
```

[Architecture, persistence and authorization boundaries](docs/architecture.md)

## Operational decision pipeline

1. The guest submits a message against a selected stay. Dictation drafts never create work.
2. Deterministic safety detection handles urgent hazards. Gemini can supply structured interpretation for ordinary messages. A fallback is available.
3. The backend validates issue evidence, scoping, policy and authorization, and selects the permissible action.
4. Services persist work, priority, case decisions, and evidence. Staff approval and offer-specific consent gate relocation simulation.
5. The app builds a grounded reply from actual results. TTS uses the exact authorized stored reply.
6. The audit trail feeds staff context and optional synthetic-only analytics. Model wording cannot authorize dispatch, disclosure, relocation, or financial action.

## Demonstrated workflows

### Dynamic prioritization

A no-hot-water report starts at **High guest / High repair**. A guest travelling with an infant raises guest-assistance urgency to **Urgent**, under a configured demo assistance policy. Repair remains **High**. Staff see both values, the criteria, and the next action.

### Autonomous troubleshooting

The concierge suggests reconnecting to Wi-Fi. When the guest confirms a consistent recovery, the app records that evidence and avoids a maintenance ticket. Partial recovery, ongoing issues, and contradictory evidence do not count as confirmed recovery.

### Voice architecture

Browser microphone → authenticated same-origin WebSocket → Gradium streaming STT → progressive transcript → editable draft → explicit Send. One synthetic browser test observed the first text at **1.587 seconds** while recording was still active. This was an observation, with latency depending on speech, network, and provider conditions. The written reply is shown while voice synthesis runs. Browser autoplay policies can require a Play click.

### Operational replanning

**Repair now → relocation request → candidate assessment → guest withdrawal → Repair now.** The original maintenance case and its priority survive the withdrawal. Prior assessments and the withdrawn offer remain in the evidence history. A historical replay or synthetic candidate cannot establish live booking availability.

### Safety and human oversight

A gas report during staff ownership can trigger deterministic safety guidance and a separate urgent entry in the internal duty queue. Staff remain in control. The app records the recommended duty action. It does not contact emergency services, vendors, or booking platforms.

### Shared infrastructure intelligence

The fictional Juniper Court replay links matching symptoms on a shared heating loop when dated evidence supports it. An independent rear apartment boiler remains a separate incident. A keypad fault stays scoped to its reservation. Simulated actions are explicit prerequisites, and restoration remains unverified.

## Partner technologies

### Google Gemini

Structured issue interpretation, scoped guest context, response framing, and staff copilot suggestions. Deterministic validation and policy decide which actions can run.

### Gradium

Live WebSocket STT and end-of-stream finalization feed the editable composer. REST STT supports buffered audio. Authorized stored text feeds TTS and voice-originated autoplay.

### Tavily

Staff-triggered public lookup for an authorized case, with source, retrieval time, and verification caveats. Results remain unverified until staff review them.

### ClickHouse

Scoped counts for work, guest-confirmed recovery, priority changes and relocation events. Stable event identifiers and a persisted cursor support repeat syncs without double-counting.

## Technology stack

Python, FastAPI, Uvicorn, Pydantic, SQLAlchemy, SQLite, plain HTML/CSS/JavaScript, Web Audio, WebSockets, Google Gen AI SDK, HTTPX2, ClickHouse Connect, pytest and Node's built-in test runner.

## Repository structure

```text
backend/
  agents/              Model interpretation and grounding
  routers/             FastAPI endpoints and schemas
  services/            Guest workflows, work, evidence, replay and partners
  main.py              FastAPI app and lifecycle
  seed.py              Synthetic stay seeding
data/                  Authored local stay fixtures, policies and replay
frontend/
  guest/               Guest concierge, voice capture and playback
  operations/          Judge landing page, queue, inbox, cases and replay
scripts/
  start-demo.ps1       Isolated Windows launch
tests/                 Python regression and Node voice tests
docs/                  Architecture, demo, deployment, security and screenshots
.env.example           Optional configuration template
requirements.txt       Python dependencies
```

## Installation

The portfolio demo starts a private synthetic session automatically. Open Guest Concierge,
Operations or Scenario Lab from the landing page. Use **Reset Demo** there to clear your
own activity. Sessions expire after two hours. Avoid entering personal or confidential
information. The live providers have shared daily usage limits, and guest messages can
fall back to standard support mode when those limits are reached.

For controlled cloud hosting, see the [Vercel Hobby and Neon Free walkthrough](docs/vercel-deployment.md). Public production smoke tests verified Gemini 3.5 Flash-Lite, Gradium streaming and buffered transcription and audio generation, Tavily research, ClickHouse repeat sync, and Neon persistence across requests. Two anonymous browser sessions verified isolated workflow and reset behavior. See the [production verification report](docs/production-verification.md) for evidence and browser checks.

Use Python 3.11 or newer for the async voice relay. The Windows verification used Python 3.14.3 and Node 22. Node is needed only for its tests. Obtain the public release directory first. Once the remote exists, use its actual GitHub clone URL.

**Windows PowerShell**

```powershell
Set-Location .\staypilot-ai
Copy-Item .env.example .env
.\scripts\start-demo.ps1 -InstallDependencies -InStayDemo -Fallback
```

Remove `-InstallDependencies` on repeat launches. Remove `-Fallback` to try Gemini after configuring the server-side environment.

**Linux or macOS shell**

```bash
cd staypilot-ai
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
export STAYPILOT_DB_PATH=data/local-public-demo.db
export STAYPILOT_DEMO_CLOCK=2026-12-12T12:00:00+00:00
python -m backend.seed
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open [the local judge demo](http://127.0.0.1:8000/demo). The shell path uses the named SQLite database across runs. Use a fresh filename for a fresh demo. The Windows launcher allocates a fresh database per launch.

## Environment variables

Optional partner keys are read on the server from the process environment or a local ignored `.env`. The database, clock and analytics mode are process variables.

| Variables | Purpose |
| --- | --- |
| `STAYPILOT_DB_PATH` | SQLite path. Defaults to `data/staypilot.db`. Set a dedicated synthetic path. |
| `STAYPILOT_DEMO_CLOCK` | Optional fixed ISO 8601 operational time with offset. Scenario Lab uses its own time. |
| `STAYPILOT_SYNTHETIC_ANALYTICS` | Set to `true` with the simulated clock for synthetic-only analytics export. |
| `LLM_ENABLED`, `LLM_PROVIDER`, `LLM_MODEL`, `LLM_TIMEOUT_SECONDS`, `GEMINI_API_KEY` | Optional Gemini controls, model, timeout and private key. The provider is `gemini`. |
| `GRADIUM_ENABLED`, `GRADIUM_API_KEY`, `GRADIUM_VOICE_ID` | Optional STT/TTS, private key and optional voice override. |
| `TAVILY_ENABLED`, `TAVILY_API_KEY` | Optional public evidence retrieval and private key. |
| `TAVILY_DEMO_ISP`, `TAVILY_DEMO_EQUIPMENT` | Optional allowlisted lookups for a verified synthetic stay. |
| `CLICKHOUSE_ENABLED`, `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_DATABASE`, `CLICKHOUSE_SECURE` | Optional analytics destination and scoped service account. TLS is required. |
| `PORT` | Optional hosting shell variable. Pass it explicitly to Uvicorn's `--port`. |

## Routes and API

| Route | Purpose |
| --- | --- |
| `/demo`, `/guest/demo?support=1`, `/operations` | Judge entry, seeded concierge, and Ops console |
| `/api/health`, `/docs` | Process health and OpenAPI |
| `/api/guest/support`, `POST /api/guest/support/messages` | Reservation-scoped view and explicit guest submission |
| `WS /api/guest/voice/stream` | Same-origin streaming microphone relay |
| `POST /api/guest/voice/transcribe`, `POST /api/guest/voice/speak/{message_id}` | Buffered STT and authorized stored-reply TTS |
| `/api/tickets`, `/api/incidents`, `/api/operations/cases`, `/api/support/inbox` | Operational work and staff views |
| `/api/agent/process`, `/api/arbio/scenarios/runs` | Agent testing and isolated synthetic replay |
| `POST /api/operations/analytics/sync` | Staff-triggered synthetic export |

## Application screenshots

![StayPilot public judge landing](docs/screenshots/landing.jpg)

See [the synthetic screenshot gallery](docs/screenshots.md).

## Testing and verification

Run `python -m pytest -q` and `node --test tests/voice-autoplay.test.cjs` from the project root. Tests use temporary databases and do not require provider keys or the official ZIP.

The private acceptance checkpoint passed **123 Python and four Node tests**. It also exercised all four partners live, physical microphone input, autoplay, Wi-Fi recovery, dynamic priority, emergency during human handoff, relocation withdrawal, and official replay. The public edition replaces archive-specific tests with an authored replay regression. [Public validation results](docs/testing.md)

## Privacy and security

Only synthetic records ship. Partner keys stay server-side. Access instructions, payments, and external bookings require systems and authorization outside this demo. Guest consent is explicit and scoped to a specific offer. Analytics export uses allowlisted data from seeded synthetic stays. The shared local demo session is intended for a trusted operator. Protect the whole service behind a gateway before remote use. [Security and privacy](docs/security.md) · [Deployment guide](docs/deployment.md)

## Current limitations

- Historical replay and fixture-based availability. There is no live booking, smart-lock, technician, or finance connection.
- Simulated actions and synthetic candidate offers. No external dispatch, emergency call or booking is made.
- Optional provider interruptions, including intermittent ClickHouse availability. Browser autoplay can require a manual click.
- Limited cross-browser, multilingual and adversarial-language coverage. Test outcomes do not establish general model accuracy.
- Single-process demo sessions and replay state, and SQLite for local persistence. Open anonymous multi-user hosting requires additional isolation and security controls.
- The proprietary reservation page, original data import, and official record-level scenarios are excluded. The public edition substitutes an original guest page and fictional cases while keeping the scenario engine.

## Developer

Youssef Besbes · [GitHub](https://github.com/youssefbesbes70-png) · [LinkedIn](https://www.linkedin.com/in/youssef-besbes-112913356) · [Portfolio](https://youssef-besbes-portfolio.vercel.app)

## License

A license has not been selected. The developer must confirm the license for original code, documentation and authored fixtures before an open-source grant is added. Third-party dependency licenses continue to apply. Event and partner names are used for factual attribution. Proprietary Arbio documents and assets are excluded.
