"""Run bounded authenticated checks against the permanent StayPilot demo."""
import argparse
from getpass import getpass
import io
import json
import os
import sys
from pathlib import Path
from time import monotonic
from uuid import uuid4
import wave

import httpx2
from websockets.sync.client import connect

ORIGIN = "https://staypilot-ai-six.vercel.app"


def check(label, operation):
    try:
        detail = operation()
    except AssertionError as error:
        detail = str(error) or "result did not match the expected value"
        print(f"{label}: FAIL ({detail})")
        return False
    except httpx2.HTTPStatusError as error:
        print(f"{label}: FAIL (HTTP {error.response.status_code})")
        return False
    except Exception as error:
        print(f"{label}: FAIL ({type(error).__name__})")
        return False
    print(f"{label}: PASS ({detail})")
    return True


def stream(wav_path, client):
    with wave.open(str(wav_path), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24000)
        assert 0 < audio.getnframes() <= 240000
        pcm = audio.readframes(audio.getnframes())
    url = ORIGIN.replace("https://", "wss://") + "/api/guest/voice/stream"
    request = client.build_request("GET", url.replace("wss://", "https://"))
    with connect(url, origin=ORIGIN, additional_headers={"Cookie": request.headers["cookie"]},
                 open_timeout=12, close_timeout=3) as socket:
        assert json.loads(socket.recv(timeout=12))["type"] == "ready"
        partial = False
        for start in range(0, len(pcm), 3840):
            socket.send(pcm[start:start + 3840].ljust(3840, b"\0"))
            try:
                result = json.loads(socket.recv(timeout=0.08))
                partial |= result["type"] == "text" and bool(result.get("text"))
            except TimeoutError:
                continue

        socket.send("finish")
        deadline = monotonic() + 15
        while monotonic() < deadline:
            result = json.loads(socket.recv(timeout=max(0, deadline - monotonic())))
            if result["type"] == "complete":
                assert result["has_text"]
                return partial
            assert result["type"] != "error"
        raise TimeoutError


def gemini_audit_status(client, message_id):
    events = client.get("/api/audit", params={"limit": 100}).raise_for_status().json()
    received = next((event for event in events if event["event_type"] == "guest_message_received"
                     and event["details"].get("message_id") == message_id), None)
    if received is None:
        return "audit entry unavailable"
    decision = next((event for event in reversed(events) if event["id"] > received["id"]
                     and event["conversation_id"] == received["conversation_id"]
                     and event["event_type"] in {"agent_decision", "guest_message_received"}), None)
    if decision is None or decision["event_type"] != "agent_decision":
        return "decision unavailable"
    status = decision["details"].get("status")
    allowed = {"validated", "disabled", "missing_key", "sdk_unavailable", "invalid_request_or_key",
               "authentication", "permission", "model_unavailable", "quota", "timeout",
               "malformed_output", "provider_unavailable", "provider_http_503",
               "provider_server_error", "provider_transport_error", "emergency_fast_path",
               "untrusted_instruction", "private_input_withheld"}
    return status if status in allowed else "unrecognized decision status"


def sign_out(client):
    response = client.post('/demo/logout')
    assert response.status_code == 303 and not client.cookies.get('__Host-staypilot_access')
    return response.status_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", type=Path, help="Optional synthetic speech WAV, mono 24 kHz PCM16, up to 10 seconds")
    parser.add_argument("--gemini-only", action="store_true", help="Retest one live Gemini turn and sign out")
    args = parser.parse_args()
    password = os.getenv("STAYPILOT_DEMO_PASSWORD")
    if not password:
        if not sys.stdin.isatty():
            parser.error("Use an interactive terminal or inject the password through your secret manager.")
        password = getpass("Production demo password: ")
    if not password:
        parser.error("A demo password is required.")

    results = []
    with httpx2.Client(base_url=ORIGIN, headers={"Origin": ORIGIN}, timeout=30) as client:
        response = client.post("/demo/login", data={"password": password})
        del password
        if response.status_code != 303 or not client.cookies.get("__Host-staypilot_access"):
            print(f"Authentication: FAIL (HTTP {response.status_code})")
            return 1
        print("Authentication: PASS")
        try:
            for path in ("/guest/demo", "/operations"):
                results.append(check(path, lambda: client.get(path).raise_for_status().status_code))
            marker = uuid4().hex[:10].translate(str.maketrans("0123456789", "ghijklmnop"))
            message = f"The Wi-Fi is slow in my apartment. Could you help? Demo check {marker}."
            turn = client.post("/api/guest/support/messages", json={"message": message, "request_id": marker})

            def gemini():
                result = turn.raise_for_status().json()
                mode = result.get("mode")
                if mode not in {"gemini", "deterministic", "human_queue"}:
                    mode = "unknown"
                if mode != "gemini":
                    guest = next((row for row in result["state"]["messages"] if row["body"] == message), None)
                    reason = gemini_audit_status(client, guest["id"]) if guest else "guest message unavailable"
                    raise AssertionError(f"turn mode was {mode}, audit status: {reason}")
                assert result.get("assistant_message_id"), "no assistant message returned"
                model = client.get("/api/agent/status").raise_for_status().json()["model"]
                return f"{model} returned a reply in Gemini mode"

            results.append(check("Gemini", gemini))
            if args.gemini_only:
                return 0 if all(results) else 1

            def persistence():
                with httpx2.Client(base_url=ORIGIN, cookies=client.cookies, timeout=20) as fresh:
                    history = fresh.get("/api/guest/support").raise_for_status().json()
                assert any(message in row["body"] for row in history["messages"])
                return "new synthetic turn read over a fresh client connection"

            def audio():
                message_id = turn.raise_for_status().json()["assistant_message_id"]
                response = client.post(f"/api/guest/voice/speak/{message_id}").raise_for_status()
                assert response.headers["content-type"].startswith("audio/wav")
                with wave.open(io.BytesIO(response.content), "rb") as sound:
                    assert sound.getnframes() > 0
                return "nonempty WAV returned"

            def research():
                cases = client.get("/api/operations/cases").raise_for_status().json()
                assert cases
                result = client.post(f"/api/operations/cases/{cases[0]['id']}/research",
                                     json={"purpose": "laundry"}).raise_for_status().json()
                assert result["cached"] is False
                return f"fresh Tavily response, {len(result['sources'])} usable sources"

            def analytics():
                path = "/api/operations/analytics/sync"
                first = client.post(path, json={}).raise_for_status().json()
                second = client.post(path, json={}).raise_for_status().json()
                assert first["source"] == second["source"] == "ClickHouse"
                assert not first["queued_audit_rows_to_review"] and not second["queued_audit_rows_to_review"]
                assert all(first[key] == second[key] for key in ("metrics", "departments", "paths"))
                assert any(row["value"] > 0 for row in second["metrics"])
                return "nonzero totals unchanged on immediate repeat"

            for label, operation in (("Neon persistence", persistence),
                                     ("Gradium audio", audio), ("Tavily", research)):
                results.append(check(label, operation))
            if args.wav:
                def buffered():
                    response = client.post("/api/guest/voice/transcribe", content=args.wav.read_bytes(),
                                           headers={"Content-Type": "audio/wav"}).raise_for_status()
                    assert response.json()["transcript"].strip()
                    return "nonempty transcript returned"

                def streaming():
                    assert stream(args.wav, client), "No transcript arrived before finish"
                    return "transcript arrived before finish and stream completed"

                results.append(check("Gradium streaming", streaming))
                results.append(check("Gradium buffered", buffered))
            else:
                print("Gradium streaming and buffered: SKIPPED (supply --wav)")
                results.append(False)
            results.append(check("ClickHouse repeat sync", analytics))
        finally:
            results.append(check("Sign-out", lambda: sign_out(client)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
