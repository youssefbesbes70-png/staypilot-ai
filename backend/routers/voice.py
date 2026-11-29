import io
import json
import re
import wave
from time import time
from uuid import uuid4

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from websockets.exceptions import WebSocketException
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..agents.grounding import PRIVATE
from ..models import DeploymentState, Message
from ..database import lock_writes
from ..services.audit_service import record
from ..services.operations_errors import OperationError
from .support import guest_reservation, latest
from ..services.voice_stream import relay_voice


router = APIRouter(prefix="/api/guest/voice", tags=["Guest voice"])
MAX_WAV = 1_500_000
BASE = "https://api.gradium.ai/api/speech"
active_streams = set()


def clean_wav(payload):
    try:
        with wave.open(io.BytesIO(payload), "rb") as incoming:
            channels, width, rate, frames, encoding, _ = incoming.getparams()
            if channels != 1 or width != 2 or rate != 24000 or encoding != "NONE" or not 0 < frames <= rate * 15:
                raise ValueError
            samples = incoming.readframes(frames)
            if len(samples) != frames * 2:
                raise ValueError
        target = io.BytesIO()
        with wave.open(target, "wb") as output:
            output.setparams((channels, width, rate, frames, "NONE", ""))
            output.writeframes(samples)
        return target.getvalue()
    except (wave.Error, EOFError, ValueError):
        raise OperationError("Use a 24 kHz mono PCM WAV recording of up to 15 seconds.", 422) from None


def transcribe(partners, audio):
    response = partners.post("gradium", BASE + "/asr",
                             headers={"x-api-key": partners.settings["GRADIUM_API_KEY"], "Content-Type": "audio/wav"},
                             params={"json_config": json.dumps({"language": "any"})}, content=audio)
    try:
        transcript = []
        for line in response.text.splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("type") == "error":
                raise ValueError
            if entry.get("type") == "text":
                transcript.append(entry["text"])
        result = " ".join(transcript).strip()[:2000]
    except (ValueError, KeyError, TypeError):
        partners.observed("gradium", "temporarily_unavailable")
        raise OperationError("The transcription could not be read. Try again or type your message.", 503) from None
    if not result:
        raise OperationError("No speech was recognized. Try again or type your message.", 422)
    partners.observed("gradium_stt", "verified")
    partners.observed("gradium", "verified")
    return result


def speak(partners, body):
    partners.require("gradium")
    response = partners.post("gradium", BASE + "/tts",
                             headers={"x-api-key": partners.settings["GRADIUM_API_KEY"]},
                             json={"voice_id": partners.settings.get("GRADIUM_VOICE_ID") or "Bla6SbVMczYnOhfK",
                                   "text": body, "output_format": "wav", "only_audio": True})
    if not response.content.startswith(b"RIFF") or response.content[8:12] != b"WAVE":
        partners.observed("gradium", "temporarily_unavailable")
        raise OperationError("Audio could not be played. The written response is still available.", 503)
    partners.observed("gradium_tts", "verified")
    partners.observed("gradium", "verified")
    return response.content


@router.get("/status")
def voice_status(request: Request):
    return {"available": request.app.state.partners.configuration_status("gradium") == "configured"}


def voice_lease(factory, key, owner, *, release=False):
    with factory.begin() as session:
        lock_writes(session)
        row = session.get(DeploymentState, key)
        if release:
            if row and row.value["owner"] == owner:
                session.delete(row)
            return
        if row and row.value["until"] > time():
            return False
        value = {"owner": owner, "until": time() + 60}
        if row:
            row.value = value
        else:
            session.add(DeploymentState(key=key, value=value))
        return True


def voice_stay_id(socket):
    with socket.app.state.session_factory() as session:
        return guest_reservation(socket, session).id


@router.websocket("/stream")
async def voice_stream(socket: WebSocket):
    scheme = "https" if socket.url.scheme == "wss" or socket.app.state.hosted else "http"
    if socket.headers.get("origin") != f"{scheme}://{socket.headers.get('host')}":
        await socket.close(code=1008)
        return
    partners = socket.app.state.partners
    try:
        reservation_id = await run_in_threadpool(voice_stay_id, socket)
        partners.require("gradium")
    except OperationError:
        await socket.close(code=1008)
        return
    factory = socket.app.state.session_factory
    persistent = factory.kw["bind"].dialect.name == "postgresql"
    key = (id(socket.app), reservation_id)
    lease = f"voice:{reservation_id}"
    owner = uuid4().hex
    if persistent:
        acquired = await run_in_threadpool(voice_lease, factory, lease, owner)
    else:
        acquired = key not in active_streams
        if acquired:
            active_streams.add(key)
    if not acquired:
        await socket.close(code=1008)
        return
    try:
        await socket.accept()
        if await relay_voice(socket, partners.settings["GRADIUM_API_KEY"]):
            await run_in_threadpool(partners.observed, "gradium", "verified")
            await run_in_threadpool(partners.observed, "gradium_stt", "verified")
            await run_in_threadpool(store_voice_event, socket, "voice_transcribed")
        await socket.close()
    except WebSocketDisconnect:
        pass
    except (OSError, ValueError, WebSocketException):
        try:
            await socket.send_json({"type": "error"})
            await socket.close(code=1011)
        except (WebSocketDisconnect, OSError):
            pass
    finally:
        if persistent:
            await run_in_threadpool(voice_lease, factory, lease, owner, release=True)
        else:
            active_streams.discard(key)


def store_voice_event(request, kind):
    with request.app.state.session_factory.begin() as session:
        reservation = guest_reservation(request, session)
        record(session, kind, "Completed the requested guest voice operation.", reservation_id=reservation.id)


@router.post("/transcribe")
async def voice_transcribe(request: Request):
    with request.app.state.session_factory() as session:
        guest_reservation(request, session)
    request.app.state.partners.require("gradium")
    if request.headers.get("content-type", "").partition(";")[0] != "audio/wav":
        raise OperationError("Expected an audio/wav upload.", 415)
    buffer = bytearray()
    async for chunk in request.stream():
        if len(buffer) + len(chunk) > MAX_WAV:
            raise OperationError("The recording exceeds the upload limit.", 413)
        buffer.extend(chunk)
    result = await run_in_threadpool(transcribe, request.app.state.partners, clean_wav(buffer))
    store_voice_event(request, "voice_transcribed")
    return {"transcript": result}


@router.post("/speak/{message_id}")
def voice_speak(message_id: int, request: Request):
    with request.app.state.session_factory() as session:
        reservation = guest_reservation(request, session)
        thread = latest(session, reservation)
        row = session.scalar(select(Message).where(Message.id == message_id, Message.conversation_id == thread.id,
                                                   Message.role.in_(["assistant", "safety"]))) if thread else None
        if row is None:
            raise OperationError("This response is not available for playback.", 404)
        body = row.body
        # Local ticket and offer references are expected, but private-looking content is never exported.
        inspected = re.sub(r"\b(?:SP|RO)-\d+\b", "", body)
        if len(body) > 2400 or PRIVATE.search(inspected):
            raise OperationError("This response is available as text only.", 422)
    sound = speak(request.app.state.partners, body)
    store_voice_event(request, "voice_synthesized")
    return Response(sound, media_type="audio/wav", headers={"Cache-Control": "no-store"})
