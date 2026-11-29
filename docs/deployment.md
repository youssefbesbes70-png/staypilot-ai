# Deployment preparation

The entry point is `backend.main:app`. Use a tested Python version, such as 3.14.3, and build with `python -m pip install -r requirements.txt`. Initialize an empty, dedicated synthetic DB with `python -m backend.seed`. The bundled replay needs no import. Provision one process with a writable persistent volume for SQLite and with writable temporary space for replay. Local replay runs and demo session tokens reset on process restart.

```bash
export STAYPILOT_DB_PATH=/srv/staypilot-data/demo.sqlite
python -m backend.seed
python -m uvicorn backend.main:app --host 127.0.0.1 --port "${PORT:-8000}" --ws-max-size 65536
```

Use an HTTPS gateway in front of the local service to support remote browser microphone permissions. Preserve the public Host, forward the external scheme from a trusted proxy, and support WebSocket upgrades. Verify same-origin audio access after proxy termination. Probe `GET /api/health`. It measures app health, not paid-provider health. The example binds to loopback for a same-host gateway. A container setup should bind only to a private network accessible by its gateway.

## Access and budget controls

The local implementation shares one guest stay and process-scoped demo tokens. Visiting the staff page issues demo cookies. Those cookies do not implement production authentication or tenant separation. Keep the entire service behind a login or invitation gateway, including API routes and WebSocket upgrades. Use independent synthetic instances or periodic resets for separate groups. Keep the public-facing video and screenshots accessible without opening writable Operations routes.

Apply request and connection limits at the edge for authenticated guests and IPs, especially guest submission, Agent, voice TTS/STT, research, analytics sync and scenario creation. Set provider quotas and cost budgets. Begin with paid integrations disabled and enable them only for controlled sessions. Store secrets in the host secret manager and scope ClickHouse credentials to a dedicated demonstration account and table. Keep original recordings, transcripts and secrets out of proxy logging. Never mount a production or private challenge database.

Guest messages are capped at 2,000 characters. WAV upload accepts up to 1.5 MB and 15 seconds of supported 24 kHz mono PCM. The streaming relay caps recordings at 30 seconds and validates frame size. Configure gateway body, socket, concurrency and time limits as defense in depth.

An unattended anonymous service still needs tenant isolation, staff role enforcement, anti-abuse controls and production persistence design. This document is a proposed runbook. No cloud rollout was performed.
