/**
 * Full-duplex Web Audio engine for Gemini Live:
 * - Captures microphone at 16kHz PCM16 Mono via AudioWorklet
 * - Plays Gemini 24kHz PCM16 responses synchronously via scheduled AudioBufferSourceNodes
 * - Supports <20ms instant barge-in buffer flush via clearAudio() with epoch guard
 */
export class VoiceAudioEngine {
  constructor() {
    this.micContext = null;
    this.micStream = null;
    this.micSource = null;
    this.workletNode = null;
    this.muted = false;

    this.playbackContext = null;
    this.nextPlayTime = 0;
    this.activeSources = new Set();
    this.playbackEpoch = 0;
  }

  /**
   * Synchronously create (if needed) and trigger resume() on the 24kHz playback AudioContext.
   * Call directly inside a user click or keydown handler so browser autoplay never blocks Turn 2+.
   */
  unlockPlayback() {
    if (!this.playbackContext || this.playbackContext.state === 'closed') {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this.playbackContext = new AudioCtx({ sampleRate: 24000 });
      this.nextPlayTime = 0;
    }
    if (this.playbackContext.state === 'suspended') {
      this.playbackContext.resume().catch(() => {});
    }
    return this.playbackContext;
  }

  async startMic(onPcmChunk, onMicLevel) {
    this.unlockPlayback();

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    this.micContext = new AudioCtx({ sampleRate: 16000 });
    if (this.micContext.state === 'suspended') {
      await this.micContext.resume();
    }

    this.micStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        sampleRate: 16000,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });

    await this.micContext.audioWorklet.addModule('/pcm-processor.js');
    this.micSource = this.micContext.createMediaStreamSource(this.micStream);
    this.workletNode = new AudioWorkletNode(this.micContext, 'pcm16-processor');

    this.workletNode.port.onmessage = (event) => {
      const { pcm, rms } = event.data || {};
      if (onMicLevel) {
        onMicLevel(this.muted ? 0 : Math.min(1, (rms || 0) * 6));
      }
      if (!this.muted && pcm && onPcmChunk) {
        onPcmChunk(pcm);
      }
    };

    // Keep AudioWorklet ticking silently without routing mic audio to speakers
    const zeroGain = this.micContext.createGain();
    zeroGain.gain.value = 0;
    this.micSource.connect(this.workletNode);
    this.workletNode.connect(zeroGain);
    zeroGain.connect(this.micContext.destination);
  }

  setMuted(muted) {
    this.muted = muted;
  }

  playPcm24k(arrayBuffer) {
    if (!arrayBuffer || arrayBuffer.byteLength < 2) return;
    const ctx = this.unlockPlayback();
    const epoch = this.playbackEpoch;

    // Guard against odd-byte slices and non-zero byteOffset
    const evenBytes = arrayBuffer.byteLength - (arrayBuffer.byteLength % 2);
    if (evenBytes < 2) return;

    const int16 = new Int16Array(arrayBuffer, 0, evenBytes / 2);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768.0;
    }

    const audioBuffer = ctx.createBuffer(1, float32.length, 24000);
    audioBuffer.copyToChannel(float32, 0);

    // Abort if clearAudio() fired while decoding
    if (epoch !== this.playbackEpoch) return;

    const source = ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    if (!Number.isFinite(this.nextPlayTime) || this.nextPlayTime < now + 0.005) {
      this.nextPlayTime = now + 0.015;
    }

    source.start(this.nextPlayTime);
    this.nextPlayTime += audioBuffer.duration;

    this.activeSources.add(source);
    source.onended = () => {
      this.activeSources.delete(source);
    };
  }

  clearAudio() {
    this.playbackEpoch += 1;
    for (const src of this.activeSources) {
      try {
        src.stop();
        src.disconnect();
      } catch {
        // Ignore already-stopped nodes
      }
    }
    this.activeSources.clear();
    if (this.playbackContext) {
      this.nextPlayTime = this.playbackContext.currentTime;
    } else {
      this.nextPlayTime = 0;
    }
  }

  stopMic() {
    if (this.workletNode) {
      try {
        this.workletNode.port.onmessage = null;
        this.workletNode.disconnect();
      } catch {}
      this.workletNode = null;
    }
    if (this.micSource) {
      try {
        this.micSource.disconnect();
      } catch {}
      this.micSource = null;
    }
    if (this.micStream) {
      this.micStream.getTracks().forEach((t) => t.stop());
      this.micStream = null;
    }
    if (this.micContext && this.micContext.state !== 'closed') {
      this.micContext.close().catch(() => {});
      this.micContext = null;
    }
  }

  dispose() {
    this.clearAudio();
    this.stopMic();
    if (this.playbackContext && this.playbackContext.state !== 'closed') {
      this.playbackContext.close().catch(() => {});
      this.playbackContext = null;
    }
  }
}
