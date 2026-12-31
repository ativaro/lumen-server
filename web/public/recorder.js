/* Mono PCM capture only. Outputs remain silent; this processor has no network access. */
class Capture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.buffer = new Int16Array(4000);
    this.used = this.frames = this.energy = this.lastVoice = this.voiced = 0;
    this.heard = this.closed = false;
    this.autoStop = options.processorOptions.autoStop;
    this.threshold = options.processorOptions.threshold;
    // The silence that ends a sentence; only the spoken conversation asks for less than this.
    this.silence = options.processorOptions.silenceSeconds || 3;
    const most = options.processorOptions.maxSeconds;
    // Infinity: a capture the page cuts into pieces itself (the transcript of a meeting).
    this.maxSeconds =
      most === Infinity ? most : Math.max(1, Math.min(900, most || 900));
    this.port.onmessage = () => this.flush(true);
  }
  flush(done) {
    if (this.closed) return;
    this.port.postMessage({
      pcm: this.buffer.slice(0, this.used),
      level: Math.sqrt(this.energy / Math.max(1, this.used)),
      seconds: this.frames / sampleRate,
      done,
    });
    this.used = this.energy = 0;
    this.closed = done;
  }
  process(inputs) {
    if (this.closed) return false;
    const samples = inputs[0]?.[0];
    if (!samples) return true;
    for (const value of samples) {
      const sample = Math.max(-1, Math.min(1, value));
      this.buffer[this.used++] = Math.round(
        sample * (sample < 0 ? 32768 : 32767),
      );
      this.energy += sample * sample;
      this.frames++;
      if (this.used === this.buffer.length) {
        if (Math.sqrt(this.energy / this.used) >= this.threshold) {
          this.heard = true;
          this.lastVoice = this.frames;
          this.voiced += this.used;
        }
        // Under a second of voice is an opening („Ähm …“): it is given at least two seconds to go on.
        const pause = Math.max(this.silence, this.voiced < sampleRate ? 2 : 0);
        const silent = this.heard
          ? this.frames - this.lastVoice >= sampleRate * pause
          : this.frames >= sampleRate * 12;
        const done =
          this.frames >= sampleRate * this.maxSeconds ||
          (this.autoStop && silent);
        this.flush(done);
        if (done) return false;
      }
    }
    return true;
  }
}
registerProcessor("lumen-capture", Capture);
