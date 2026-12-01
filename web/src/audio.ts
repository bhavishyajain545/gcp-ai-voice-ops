/** Mic → 16 kHz PCM16 frames (AudioWorklet), and gapless playback of the 24 kHz PCM16 reply. */

export class Mic {
  private ctx?: AudioContext;
  private node?: AudioWorkletNode;
  private src?: MediaStreamAudioSourceNode;
  private stream?: MediaStream;
  onFrame: (pcm: ArrayBuffer) => void = () => {};
  onLevel: (v: number) => void = () => {};

  async open(): Promise<void> {
    if (this.ctx) return;
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    this.ctx = new AudioContext();
    await this.ctx.audioWorklet.addModule("/capture-worklet.js");
    this.src = this.ctx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.ctx, "capture-16k");
    this.node.port.onmessage = (e) => {
      this.onLevel(e.data.level as number);
      if (this.live) this.onFrame(e.data.pcm as ArrayBuffer);
    };
    this.src.connect(this.node);
  }

  live = false;
  async start(): Promise<void> {
    await this.open();
    await this.ctx!.resume();
    this.live = true;
  }
  stop(): void {
    this.live = false;
  }
}

export class Player {
  private ctx = new AudioContext();
  private t = 0;
  private sources: AudioBufferSourceNode[] = [];
  rate = 24000;
  analyser: AnalyserNode;
  onIdle: () => void = () => {};

  constructor() {
    this.analyser = this.ctx.createAnalyser();
    this.analyser.fftSize = 256;
    this.analyser.connect(this.ctx.destination);
  }

  async resume(): Promise<void> {
    await this.ctx.resume();
  }

  play(buf: ArrayBuffer): void {
    const s16 = new Int16Array(buf);
    if (!s16.length) return;
    const f = new Float32Array(s16.length);
    for (let i = 0; i < s16.length; i++) f[i] = s16[i] / 0x8000;
    const ab = this.ctx.createBuffer(1, f.length, this.rate);
    ab.copyToChannel(f, 0);
    const src = this.ctx.createBufferSource();
    src.buffer = ab;
    src.connect(this.analyser);
    const now = this.ctx.currentTime;
    if (this.t < now + 0.03) this.t = now + 0.03;
    src.start(this.t);
    this.t += ab.duration;
    this.sources.push(src);
    src.onended = () => {
      this.sources = this.sources.filter((x) => x !== src);
      if (!this.sources.length) this.onIdle();
    };
  }

  get speaking(): boolean {
    return this.sources.length > 0;
  }

  /** Barge-in: drop everything queued. */
  flush(): void {
    for (const s of this.sources) {
      try { s.stop(); } catch { /* already stopped */ }
    }
    this.sources = [];
    this.t = 0;
  }

  level(): number {
    const d = new Uint8Array(this.analyser.frequencyBinCount);
    this.analyser.getByteTimeDomainData(d);
    let m = 0;
    for (const v of d) m = Math.max(m, Math.abs(v - 128));
    return m / 128;
  }
}
