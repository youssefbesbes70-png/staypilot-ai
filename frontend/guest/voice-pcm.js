class VoicePCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Int16Array(1920);
    this.offset = 0;
    this.finished = false;
    this.port.onmessage = () => {
      if (this.finished) return;
      this.finished = true;
      if (this.offset) this.emit();
      this.port.postMessage({done:true});
    };
  }

  emit() {
    const buffer = new ArrayBuffer(3840);
    const pcm = new DataView(buffer);
    this.samples.forEach((sample, i) => pcm.setInt16(i * 2, sample, true));
    this.port.postMessage({buffer}, [buffer]);
    this.samples.fill(0);
    this.offset = 0;
  }

  process(inputs) {
    if (this.finished) return false;
    for (const sample of inputs[0]?.[0] || []) {
      this.samples[this.offset++] = Math.round(Math.max(-1, Math.min(1, sample)) * 32767);
      if (this.offset === this.samples.length) this.emit();
    }
    return true;
  }
}

registerProcessor("voice-pcm", VoicePCM);
