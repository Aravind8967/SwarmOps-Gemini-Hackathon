class Pcm16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.chunkSamples = 1024; // ~64ms at 16kHz
    this.buffer = new Int16Array(this.chunkSamples);
    this.offset = 0;
    this.resampleCarry = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) {
      return true;
    }

    const channel = input[0];
    const ratio = sampleRate / this.targetRate;

    let sumSq = 0;
    for (let i = 0; i < channel.length; i++) {
      sumSq += channel[i] * channel[i];
    }
    const rms = Math.sqrt(sumSq / channel.length);

    if (Math.abs(ratio - 1) < 0.01) {
      for (let i = 0; i < channel.length; i++) {
        const s = Math.max(-1, Math.min(1, channel[i]));
        this.buffer[this.offset++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.offset >= this.chunkSamples) {
          this.flush(rms);
        }
      }
    } else {
      let pos = this.resampleCarry;
      while (pos < channel.length) {
        const idx = Math.floor(pos);
        const frac = pos - idx;
        const s0 = channel[idx];
        const s1 = idx + 1 < channel.length ? channel[idx + 1] : s0;
        const interp = Math.max(-1, Math.min(1, s0 + frac * (s1 - s0)));
        this.buffer[this.offset++] = interp < 0 ? interp * 0x8000 : interp * 0x7fff;
        if (this.offset >= this.chunkSamples) {
          this.flush(rms);
        }
        pos += ratio;
      }
      this.resampleCarry = pos - channel.length;
    }

    return true;
  }

  flush(rms) {
    const out = this.buffer.slice(0, this.offset);
    this.port.postMessage({ pcm: out.buffer, rms }, [out.buffer]);
    this.offset = 0;
  }
}

registerProcessor('pcm16-processor', Pcm16Processor);
