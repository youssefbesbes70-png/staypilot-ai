"use strict";

const voiceSetup = (() => {
  const get = id => document.getElementById(id);
  const dialog = get("stay-concierge"), composer = get("concierge-message");
  const start = get("voice-start"), stop = get("voice-stop"), cancel = get("voice-cancel");
  const attach = get("voice-attach"), file = get("voice-file"), selection = get("voice-selection");
  const feedback = get("voice-feedback"), activity = get("voice-activity"), timer = get("voice-timer");
  const canvas = activity.querySelector("canvas"), paint = canvas.getContext("2d");
  const controls = new Map(), automatic = new Set();
  const buffered = get("voice-buffered");
  let origin = "typed";
  let available = false, session, playback, attachment, attachmentRequest;
  const show = text => { feedback.textContent = text; };

  fetch("/api/guest/voice/status", {cache:"no-store"}).then(r => r.json()).then(data => {
    available = data.available;
    get("concierge-voice").hidden = !available;
    for (const {button} of controls.values()) button.hidden = !available;
  }).catch(() => {});

  function state(value) {
    get("concierge-voice").dataset.state = value;
    const active = ["connecting", "recording", "finalizing"].includes(value);
    composer.readOnly = active;
    composer.dispatchEvent(new Event("voice:state", {bubbles:true}));
    start.hidden = value === "recording";
    start.disabled = active || Boolean(attachmentRequest);
    attach.disabled = active || Boolean(attachmentRequest);
    buffered.disabled = active || Boolean(attachmentRequest);
    stop.hidden = value !== "recording";
    cancel.hidden = !active;
    activity.hidden = value !== "recording";
  }

  function appendDraft(before, text, modality) {
    if (!text.trim()) return;
    const combined = (before + (before && !/\s$/.test(before) ? " " : "") + text).slice(0, composer.maxLength);
    if (combined.trim() !== before.trim()) origin = modality;
    composer.value = combined;
  }

  async function request(path, options) {
    const response = await fetch("/api/guest/voice/" + path, {method:"POST", cache:"no-store", ...options});
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "Voice is unavailable.");
    return response;
  }

  function release(current) {
    current.media?.getTracks().forEach(track => track.stop());
    clearTimeout(current.deadline);
    cancelAnimationFrame(current.animation);
  }

  function end(current, value, notice) {
    if (session !== current) return;
    session = null;
    release(current);
    current.socket?.close();
    current.upload?.abort();
    if (current.context && current.context.state !== "closed") current.context.close().catch(() => {});
    if (value === "cancelled") {
      composer.value = current.before;
      origin = current.origin;
    }
    if (value === "error" && !current.buffer) buffered.hidden = false;
    state(value);
    show(notice);
  }

  function stopRecording(current, serverLimit = false) {
    if (session !== current || stop.hidden) return;
    state("finalizing");
    show("Finishing transcript…");
    release(current);
    if (!serverLimit) current.node.port.postMessage("flush");
    current.deadline = setTimeout(() => end(current, "error", "Dictation did not finish. You can edit the draft or retry."), 9500);
  }

  function draw(current) {
    const data = new Uint8Array(current.analyser.fftSize);
    const frame = () => {
      if (session !== current || activity.hidden) return;
      const seconds = Math.floor((performance.now() - current.started) / 1000);
      timer.textContent = "0:" + String(seconds).padStart(2, "0");
      current.analyser.getByteTimeDomainData(data);
      paint.clearRect(0, 0, canvas.width, canvas.height);
      paint.strokeStyle = "#657e28";
      paint.lineWidth = 2;
      paint.beginPath();
      data.forEach((sample, i) => {
        const x = i * canvas.width / (data.length - 1), y = sample * canvas.height / 256;
        if (i) paint.lineTo(x, y); else paint.moveTo(x, y);
      });
      paint.stroke();
      current.animation = requestAnimationFrame(frame);
    };
    frame();
  }

  async function begin(useBuffer = false) {
    if (session || attachmentRequest || composer.form.querySelector("[type=submit]").disabled) return;
    stopPlayback();
    const current = {before:composer.value, origin, transcript:"", frames:0, buffer:useBuffer ? [] : null};
    buffered.hidden = true;
    session = current;
    state("connecting");
    show(useBuffer ? "Preparing microphone…" : "Connecting live dictation…");
    current.deadline = setTimeout(() => end(current, "error", "Could not start live dictation. Retry or attach a WAV."), 12000);
    try {
      const media = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1},video:false});
      if (session !== current) { media.getTracks().forEach(track => track.stop()); return; }
      current.media = media;
      const context = current.context = new AudioContext({sampleRate:24000});
      if (context.sampleRate !== 24000) throw new Error("Unsupported capture rate");
      await context.resume();
      await context.audioWorklet.addModule("/guest-assets/voice-pcm.js");
      if (session !== current) return;
      if (useBuffer) {
        capture(current);
        return;
      }
      const socket = current.socket = new WebSocket(
        (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/guest/voice/stream");
      const fail = () => end(current, "error", "Live dictation stopped. Your draft is kept. Retry or attach a WAV.");
      socket.addEventListener("error", fail);
      socket.addEventListener("close", fail);
      socket.addEventListener("message", ({data}) => {
        if (session !== current) return;
        const event = JSON.parse(data);
        if (event.type === "ready") {
          capture(current);
        } else if (event.type === "text") {
          current.transcript += (current.transcript && !/^\s|^[,.!?;:]/.test(event.text) ? " " : "") + event.text;
          appendDraft(current.before, current.transcript.trim(), "streaming_voice");
        } else if (event.type === "limit") {
          stopRecording(current, true);
        } else if (event.type === "complete") {
          end(current, "complete", event.has_text ? "Review or edit your transcript before sending." : "No speech recognized. Try again or type.");
        } else if (event.type === "error") fail();
      });
    } catch (error) {
      end(current, "error", error.name === "NotAllowedError" ? "Microphone permission denied. You can type or attach a WAV." :
        "Live microphone unavailable. Retry or attach a WAV for transcription after upload.");
    }
  }

  function capture(current) {
    clearTimeout(current.deadline);
    const {context, socket, buffer} = current;
    const source = context.createMediaStreamSource(current.media);
    const node = current.node = new AudioWorkletNode(context, "voice-pcm", {channelCount:1, channelCountMode:"explicit"});
    const analyser = current.analyser = context.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    analyser.connect(node);
    node.connect(context.destination); // The processor emits silence.
    node.port.onmessage = ({data:frame}) => {
      if (session !== current) return;
      if (buffer) {
        if (frame.buffer && buffer.length < 151) buffer.push(frame.buffer);
        if (frame.done) finishBuffered(current);
        return;
      }
      if (socket.readyState !== WebSocket.OPEN) return;
      if (socket.bufferedAmount > 12 * 3840) {
        end(current, "error", "Live dictation stopped. Your draft is kept. Retry or attach a WAV.");
        return;
      }
      if (frame.done) socket.send("finish");
      if (frame.buffer && current.frames < 375) {
        socket.send(frame.buffer);
        if (++current.frames === 375) stopRecording(current, true);
      }
    };
    state("recording");
    show(buffer ? "Recording · transcription follows Stop" : "Recording live…");
    current.started = performance.now();
    current.deadline = setTimeout(() => stopRecording(current), buffer ? 12000 : 30000);
    draw(current);
  }

  async function finishBuffered(current) {
    clearTimeout(current.deadline);
    const size = current.buffer.length * 3840;
    if (!size) {
      end(current, "complete", "No speech recognized. Try again or type.");
      return;
    }
    const wav = new DataView(new ArrayBuffer(44));
    const write = (offset, value) => [...value].forEach((char, i) => wav.setUint8(offset + i, char.charCodeAt(0)));
    write(0, "RIFF"); wav.setUint32(4, size + 36, true); write(8, "WAVE"); write(12, "fmt ");
    wav.setUint32(16, 16, true); wav.setUint16(20, 1, true); wav.setUint16(22, 1, true);
    wav.setUint32(24, 24000, true); wav.setUint32(28, 48000, true);
    wav.setUint16(32, 2, true); wav.setUint16(34, 16, true); write(36, "data");
    wav.setUint32(40, size, true);
    current.upload = new AbortController();
    current.deadline = setTimeout(() => end(current, "error", "Transcription timed out. Your draft is kept."), 17000);
    try {
      const response = await request("transcribe", {headers:{"Content-Type":"audio/wav"},
        body:new Blob([wav.buffer, ...current.buffer]), signal:current.upload.signal});
      const result = await response.json();
      if (session !== current) return;
      appendDraft(current.before, result.transcript, "buffered_voice");
      end(current, "complete", "Review or edit your transcript before sending.");
    } catch (error) {
      end(current, "error", error.message);
    }
  }

  start.addEventListener("click", () => begin());
  buffered.addEventListener("click", () => begin(true));


  stop.addEventListener("click", () => { if (session) stopRecording(session); });
  cancel.addEventListener("click", () => { if (session) end(session, "cancelled", "Recording cancelled."); });

  function removeAttachment() {
    attachmentRequest?.abort();
    attachmentRequest = null;
    attachment = null;
    file.value = "";
    selection.hidden = true;
    if (!session) state("idle");
  }

  attach.addEventListener("click", () => {
    if (!composer.form.querySelector("[type=submit]").disabled) file.click();
  });
  get("voice-remove").addEventListener("click", () => { removeAttachment(); show(""); attach.focus(); });
  file.addEventListener("change", async () => {
    if (session || !file.files[0]) return;
    const selected = attachment = file.files[0];
    get("voice-filename").textContent = selected.name;
    selection.hidden = false;
    const controller = attachmentRequest = new AbortController();
    state("idle");
    show("Transcribing uploaded WAV…");
    try {
      const response = await request("transcribe", {headers:{"Content-Type":"audio/wav"}, body:selected, signal:controller.signal});
      const result = await response.json();
      if (attachment !== selected || !dialog.open) return;
      appendDraft(composer.value, result.transcript, "uploaded_audio");
      show("Review or edit your transcript before sending.");
    } catch (error) {
      if (!controller.signal.aborted) show(error.message);
    } finally {
      if (attachmentRequest === controller) { attachmentRequest = null; state("idle"); }
    }
  });

  function stopPlayback() {
    if (!playback) return;
    const current = playback;
    playback = null;
    current.controller.abort();
    current.audio?.pause();
    if (current.url) URL.revokeObjectURL(current.url);
    current.button.setAttribute("aria-pressed", "false");
    current.status.textContent = "";
    current.stop.hidden = true;
  }

  function releaseVoice() {
    if (session) end(session, "cancelled", "");
    removeAttachment();
    stopPlayback();
    show("");
  }
  dialog.addEventListener("close", releaseVoice);
  window.addEventListener("pagehide", releaseVoice);
  dialog.addEventListener("concierge:message-sent", () => {
    origin = "typed";
    removeAttachment();
    stopPlayback();
    show("");
  });
  dialog.addEventListener("concierge:messages-replaced", stopPlayback);
  composer.addEventListener("input", () => {
    if (!composer.value.trim()) origin = "typed";
    if (!session && !attachmentRequest) show("");
  });

  async function play(current, auto) {
    try {
      await current.audio.play();
    } catch (error) {
      if (playback !== current) return;
      if (error.name === "NotAllowedError") {
        current.status.textContent = auto ? "Autoplay blocked. Select Play response audio." : "Select Play response audio to try again.";
      } else {
        stopPlayback();
        current.status.textContent = "Audio playback unavailable.";
      }
    }
  }

  async function activate(control, auto = false) {
    if (session || !dialog.open || !control.button.isConnected) return;
    if (playback?.button === control.button) {
      if (!playback.audio) return;
      if (playback.audio.paused) await play(playback, false);
      else playback.audio.pause();
      return;
    }
    stopPlayback();
    const current = playback = {...control, controller:new AbortController()};
    current.status.textContent = "Loading audio…";
    current.stop.hidden = false;
    try {
      const response = await request("speak/" + current.id, {signal:current.controller.signal});
      const sound = await response.blob();
      if (playback !== current) return;
      current.url = URL.createObjectURL(sound);
      const audio = current.audio = new Audio(current.url);
      audio.addEventListener("playing", () => {
        if (playback !== current) return;
        current.button.setAttribute("aria-pressed", "true");
        current.status.textContent = "Playing";
      });
      audio.addEventListener("pause", () => {
        if (playback !== current || audio.ended) return;
        current.button.setAttribute("aria-pressed", "false");
        current.status.textContent = "Paused";
      });
      audio.addEventListener("ended", () => { if (playback === current) stopPlayback(); });
      audio.addEventListener("error", () => {
        if (playback !== current) return;
        stopPlayback();
        current.status.textContent = "Audio playback unavailable.";
      });
      await play(current, auto);
    } catch (error) {
      if (playback !== current) return;
      stopPlayback();
      current.status.textContent = error.message;
    }
  }

  function attachPlayback(card, id) {
    const wrapper = document.createElement("div"), button = document.createElement("button");
    const stop = document.createElement("button"), status = document.createElement("small");
    wrapper.className = "response-audio";
    button.type = stop.type = "button";
    button.className = "voice-icon";
    button.setAttribute("aria-label", "Play response audio");
    button.setAttribute("aria-pressed", "false");
    button.title = "Play or pause response audio";
    button.innerHTML = '<svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#263319" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9h4l4-4v14l-4-4H4zm12 0a4 4 0 0 1 0 6m2-9a8 8 0 0 1 0 12"/></svg>';
    stop.textContent = "Stop";
    stop.setAttribute("aria-label", "Stop response audio");
    stop.hidden = true;
    status.setAttribute("role", "status");
    button.hidden = !available;
    const control = {id, button, stop, status};
    controls.set(id, control);
    wrapper.append(button, stop, status);
    card.append(wrapper);
    button.addEventListener("click", () => activate(control));
    stop.addEventListener("click", stopPlayback);
  }

  dialog.addEventListener("concierge:messages-replaced", () => controls.clear());

  function autoplay(id, modality) {
    if (!available || !id || !["streaming_voice", "buffered_voice", "uploaded_audio"].includes(modality)
        || automatic.has(id) || !controls.has(id)) return;
    automatic.add(id);
    void activate(controls.get(id), true);
  }
  return {attachPlayback, autoplay, modality:() => origin};
})();

function attachVoicePlayback(card, id) { voiceSetup.attachPlayback(card, id); }
