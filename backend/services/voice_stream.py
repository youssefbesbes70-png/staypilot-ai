"""Relay bounded PCM and Gradium's ordered transcript events."""
import asyncio
import base64
import json

from websockets.asyncio.client import connect


CHUNK_BYTES = 3840
MAX_FRAMES = 375  # 30 seconds at 80 ms per frame.
ENDPOINT = "wss://api.gradium.ai/api/speech/asr"


async def relay_voice(browser, api_key, *, open_stream=connect):
    async with asyncio.timeout(42):
        async with open_stream(ENDPOINT, additional_headers={"x-api-key": api_key},
                               open_timeout=5, close_timeout=1, max_size=65536) as upstream:
            await upstream.send(json.dumps({"type": "setup", "model_name": "default", "input_format": "pcm",
                                            "json_config": {"language": "any", "delay_in_frames": 10}}))
            ready = json.loads(await asyncio.wait_for(upstream.recv(), 6))
            if ready.get("type") != "ready":
                raise ValueError("Recognition could not start.")
            await browser.send_json({"type": "ready"})
            finished = asyncio.Event()

            async def upload():
                count = 0
                while True:
                    event = await browser.receive()
                    if event["type"] == "websocket.disconnect":
                        return
                    if event.get("text") == "finish":
                        if not finished.is_set():
                            finished.set()
                            await upstream.send('{"type":"end_of_stream"}')
                        continue
                    audio = event.get("bytes")
                    if finished.is_set() or audio is None or len(audio) != CHUNK_BYTES or count >= MAX_FRAMES:
                        raise ValueError("Invalid or oversized recording.")
                    count += 1
                    await upstream.send(json.dumps({"type": "audio", "audio": base64.b64encode(audio).decode("ascii")}))
                    if count == MAX_FRAMES:
                        finished.set()
                        await browser.send_json({"type": "limit"})
                        await upstream.send('{"type":"end_of_stream"}')

            async def download():
                seen = set()
                received = False
                async for raw in upstream:
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "text":
                        text = event.get("text", "")
                        key = (event.get("start_s"), text)
                        if isinstance(text, str) and text.strip() and key not in seen:
                            seen.add(key)
                            received = True
                            await browser.send_json({"type": "text", "text": text[:2000]})
                    elif kind == "end_text":
                        await browser.send_json({"type": "end_text"})
                    elif kind == "end_of_stream":
                        if not finished.is_set():
                            raise ValueError("Recognition ended early.")
                        await browser.send_json({"type": "complete", "has_text": received})
                        return received
                    elif kind == "error":
                        raise ValueError("Recognition failed.")
                raise ValueError("Recognition connection closed.")

            sender = asyncio.create_task(upload())
            receiver = asyncio.create_task(download())
            finalizing = asyncio.create_task(finished.wait())
            tasks = (sender, receiver, finalizing)
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if receiver in done:
                    return receiver.result()
                if sender in done:
                    sender.result()
                    return False
                if finalizing in done:
                    async with asyncio.timeout(8):
                        done, _ = await asyncio.wait((receiver, sender), return_when=asyncio.FIRST_COMPLETED)
                        if receiver in done:
                            return receiver.result()
                        sender.result()
                return False
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
