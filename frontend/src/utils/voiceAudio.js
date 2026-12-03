/**
 * Full-duplex Web Audio engine for Gemini Live:
 * - Captures microphone at 16kHz PCM16 Mono via AudioWorklet
 * - Plays Gemini 24kHz PCM16 responses via scheduled AudioBufferSourceNodes
 * - Supports <20ms instant barge-in buffer flush via clearAudio()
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
  }

  async ensurePlaybackContext() {
    if (!this.playbackContext || this.playbackContext.state === 'closed') {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this.playbackContext = new AudioCtx({ sampleRate: 24000 });
    }
    if (this.playbackContext.state === 'suspended') {
      await this.playbackContext.resume();
    }
    return this.playbackContext;
  }

  async startMic(onPcmChunk, onMicLevel) {
    await this.ensurePlaybackContext();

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

    // Route through a silent gain node so AudioWorklet keeps ticking in all browsers
    const zeroGain = this.micContext.createGain();
    zeroGain.gain.value = 0;
    this.micSource.connect(this.workletNode);
    this.workletNode.connect(zeroGain);
    zeroGain.connect(this.micContext.destination);
  }

  setMuted(muted) {
    this.muted = muted;
  }

  async playPcm24k(arrayBuffer) {
    if (!arrayBuffer || arrayBuffer.byteLength < 2) return;
    const ctx = await this.ensurePlaybackContext();

    const int16 = new Int16Array(arrayBuffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768.0;
    }

    const audioBuffer = ctx.createBuffer(1, float32.length, 24000);
    audioBuffer.copyToChannel(float32, 0);

    const source = ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    if (this.nextPlayTime < now + 0.01) {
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
