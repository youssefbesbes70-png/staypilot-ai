const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("frontend/guest/voice.js", "utf8");

class Element {
  constructor() {
    this.events = new Map();
    this.attributes = {};
    this.children = [];
    this.dataset = {};
    this.value = this.textContent = "";
    this.isConnected = this.open = true;
    this.maxLength = 2000;
    this.form = this;
  }
  addEventListener(name, callback) { this.events.set(name, [...(this.events.get(name) || []), callback]); }
  async emit(name, data = {}) { await Promise.all((this.events.get(name) || []).map(callback => callback(data))); }
  dispatchEvent(event) { void this.emit(event.type, event); }
  setAttribute(name, value) { this.attributes[name] = value; }
  append(...children) { this.children.push(...children); }
  querySelector() { return this; }
  getContext() { return {clearRect(){},beginPath(){},moveTo(){},lineTo(){},stroke(){}}; }
}

function fixture({blocked = false, offline = false} = {}) {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const requests = [], sounds = [];
  let socket, worklet;
  class Audio extends Element {
    constructor() { super(); this.paused = true; sounds.push(this); }
    async play() {
      if (blocked) { blocked = false; throw new DOMException("Policy", "NotAllowedError"); }
      this.paused = false;
      await this.emit("playing");
    }
    pause() { this.paused = true; void this.emit("pause"); }
  }
  class WebSocket extends Element {
    constructor() { super(); socket = this; }
    close() {}
  }
  class AudioContext {
    sampleRate = 24000;
    state = "running";
    audioWorklet = {addModule: async () => {}};
    createMediaStreamSource() { return {connect(){}}; }
    createAnalyser() { return {connect(){},getByteTimeDomainData(){}}; }
    async resume() {}
    async close() { this.state = "closed"; }
  }
  const context = {
    document:{getElementById:get, createElement:() => new Element()},
    fetch:async url => {
      requests.push(url);
      const failed = offline && url.includes("/speak/");
      return {ok:!failed, json:async () => ({available:true, transcript:"recognized words", detail:"Voice unavailable"}),
        blob:async () => new Blob()};
    },
    Audio, AudioContext, WebSocket, AudioWorkletNode:class {
      constructor() { worklet = this; this.port = {postMessage(){}}; }
      connect() {}
    },
    navigator:{mediaDevices:{getUserMedia:async () => ({getTracks:() => [{stop(){}}]})}},
    window:new Element(),
    URL:{createObjectURL:() => "blob:test", revokeObjectURL(){}},
    AbortController, Blob, Event, performance, location:{protocol:"http:",host:"localhost"},
    setTimeout(){}, clearTimeout(){}, requestAnimationFrame(){}, cancelAnimationFrame(){}
  };
  vm.createContext(context);
  const voice = vm.runInContext(source + "\nvoiceSetup;", context);
  const dialog = get("stay-concierge"), composer = get("concierge-message");
  const audioRequests = () => requests.filter(url => url.includes("/speak/"));
  const flush = () => new Promise(resolve => setImmediate(resolve));
  function card(id) {
    const article = new Element();
    article.textContent = "Validated reply";
    voice.attachPlayback(article, id);
    return {article, controls:article.children[0].children};
  }
  return {voice, get, dialog, composer, audioRequests, flush, sounds, card,
    sendProvider: event => socket.emit("message", {data:JSON.stringify(event)}),
    socketError: () => socket.emit("error"),
    frame: data => worklet.port.onmessage({data})};
}

test("streaming voice survives transcript edits and plays the matching reply only once", async () => {
  const f = fixture();
  await f.flush();
  const history = f.card(10), reply = f.card(11);
  assert.deepEqual(f.audioRequests(), []);
  await f.get("voice-start").emit("click");
  await f.sendProvider({type:"ready"});
  await f.sendProvider({type:"text", text:"dictated"});
  await f.sendProvider({type:"complete", has_text:true});
  f.composer.value = "edited dictation";
  await f.composer.emit("input");
  const modality = f.voice.modality();
  assert.equal(modality, "streaming_voice");
  await f.dialog.emit("concierge:message-sent");
  f.voice.autoplay(11, modality);
  await f.flush();
  f.voice.autoplay(11, modality);
  f.voice.autoplay(10, "typed");
  assert.deepEqual(f.audioRequests(), ["/api/guest/voice/speak/11"]);
  assert.equal(reply.controls[2].textContent, "Playing");
  assert.equal(history.controls[2].textContent, "");
  assert.equal(f.voice.modality(), "typed");
  await f.get("voice-start").emit("click");
  assert.equal(f.sounds[0].paused, true);
});

test("buffered recording and WAV upload are independently eligible while typed text remains quiet", async () => {
  const f = fixture();
  await f.flush();
  await f.get("voice-start").emit("click");
  await f.socketError();
  await f.get("voice-buffered").emit("click");
  f.frame({buffer:new ArrayBuffer(3840)});
  await f.frame({done:true});
  await f.flush();
  assert.equal(f.voice.modality(), "buffered_voice");
  f.card(20);
  f.voice.autoplay(20, f.voice.modality());
  await f.flush();
  await f.dialog.emit("concierge:message-sent");
  f.get("voice-file").files = [new Blob()];
  await f.get("voice-file").emit("change");
  assert.equal(f.voice.modality(), "uploaded_audio");
  f.card(21);
  f.voice.autoplay(21, f.voice.modality());
  await f.flush();
  f.composer.value = "";
  await f.composer.emit("input");
  f.card(22);
  f.voice.autoplay(22, f.voice.modality());
  assert.deepEqual(f.audioRequests(), ["/api/guest/voice/speak/20", "/api/guest/voice/speak/21"]);
});

test("blocked autoplay gives one-click manual playback using the existing audio", async () => {
  const f = fixture({blocked:true});
  await f.flush();
  const {controls:[play, stop, status]} = f.card(30);
  f.voice.autoplay(30, "streaming_voice");
  await f.flush();
  assert.match(status.textContent, /Autoplay blocked/);
  assert.equal(f.sounds[0].paused, true);
  await play.emit("click");
  assert.equal(status.textContent, "Playing");
  await play.emit("click");
  assert.equal(status.textContent, "Paused");
  await stop.emit("click");
  assert.equal(status.textContent, "");
  assert.equal(f.audioRequests().length, 1);
});

test("failed synthesis preserves the written response", async () => {
  const f = fixture({offline:true});
  await f.flush();
  const {article, controls:[,,status]} = f.card(40);
  f.voice.autoplay(40, "uploaded_audio");
  await f.flush();
  assert.equal(article.textContent, "Validated reply");
  assert.equal(status.textContent, "Voice unavailable");
  assert.equal(f.sounds.length, 0);
});
