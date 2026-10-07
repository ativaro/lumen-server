/** Explicit local conversion; never opens a microphone or uploads on its own. */
export async function monoWav(blob: Blob): Promise<Blob> {
  if (!blob.size || blob.size > 32 * 1024 ** 2)
    throw Error("Audio muss zwischen 1 Byte und 32 MB groß sein.");
  const url = URL.createObjectURL(blob);
  try {
    const duration = await new Promise<number>((resolve, reject) => {
      const audio = document.createElement("audio");
      const timer = setTimeout(
        () => done(new Error("Die Aufnahme konnte nicht gelesen werden.")),
        10000,
      );
      const done = (error?: Error) => {
        clearTimeout(timer);
        const value = audio.duration;
        audio.onloadedmetadata = null;
        audio.onerror = null;
        audio.removeAttribute("src");
        audio.load();
        error ? reject(error) : resolve(value);
      };
      audio.onloadedmetadata = () => done();
      audio.onerror = () =>
        done(new Error("Die Aufnahme konnte nicht gelesen werden."));
      audio.preload = "metadata";
      audio.src = url;
    });
    if (!Number.isFinite(duration) || duration <= 0 || duration > 900)
      throw Error("Aufnahmen dürfen höchstens 15 Minuten lang sein.");
    const decoder = new OfflineAudioContext(1, 1, 16000);
    const input = await decoder.decodeAudioData(await blob.arrayBuffer());
    if (input.duration > 900 || !input.length)
      throw Error("Aufnahmen dürfen höchstens 15 Minuten lang sein.");
    const context = new OfflineAudioContext(
      1,
      Math.ceil(input.duration * 16000),
      16000,
    );
    const source = context.createBufferSource();
    source.buffer = input;
    source.connect(context.destination);
    source.start();
    const result = await context.startRendering(),
      samples = result.getChannelData(0);
    const pcm = Int16Array.from(samples, (value) => {
      const sample = Math.max(-1, Math.min(1, value));
      return Math.round(sample * (sample < 0 ? 32768 : 32767));
    });
    return pcmWav([pcm]);
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function pcmWav(chunks: Int16Array[]): Blob {
  const length = chunks.reduce((n, chunk) => n + chunk.length, 0);
  const bytes = new ArrayBuffer(44 + length * 2),
    view = new DataView(bytes);
  const text = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i++)
      view.setUint8(offset + i, value.charCodeAt(i));
  };
  text(0, "RIFF");
  view.setUint32(4, bytes.byteLength - 8, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, length * 2, true);
  let offset = 44;
  for (const chunk of chunks)
    for (const sample of chunk) {
      view.setInt16(offset, sample, true);
      offset += 2;
    }
  return new Blob([bytes], { type: "audio/wav" });
}

/** No upload: caller must explicitly save the returned recording. Abort stops capture. */
export async function recordAudio(
  signal: AbortSignal,
  level: (value: number, seconds: number) => void,
  autoStop: boolean,
  threshold: number,
  maxSeconds = 900,
): Promise<{ blob: Blob; interrupted: boolean }> {
  if (!navigator.mediaDevices?.getUserMedia)
    throw Error(
      "Mikrofonaufnahme benötigt einen unterstützten Browser und HTTPS.",
    );
  let stream: MediaStream | undefined, context: AudioContext | undefined;
  let stop = () => {};
  let interrupted = false;
  try {
    // Supporting browsers need no output device; others ignore sinkId and receive silence.
    const options = { sampleRate: 16000, sinkId: { type: "none" } };
    context = new AudioContext(options);
    // Resume in the initiating user gesture, before a possibly delayed permission prompt.
    await context.resume();
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    stream = await new Promise<MediaStream>((resolve, reject) => {
      let finished = false;
      const abort = () => {
        finished = true;
        reject(new DOMException("Aborted", "AbortError"));
      };
      signal.addEventListener("abort", abort, { once: true });
      navigator.mediaDevices
        .getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
          },
        })
        .then(
          (value) => {
            signal.removeEventListener("abort", abort);
            if (finished || signal.aborted)
              value.getTracks().forEach((track) => track.stop());
            else resolve(value);
          },
          (error) => {
            signal.removeEventListener("abort", abort);
            reject(error);
          },
        );
    });
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    await context.audioWorklet.addModule("/recorder.js");
    if (signal.aborted) throw new DOMException("Aborted", "AbortError");
    if (context.sampleRate !== 16000)
      throw Error("Dieser Browser unterstützt die Audioaufnahme nicht.");
    const node = new AudioWorkletNode(context, "lumen-capture", {
      channelCount: 1,
      channelCountMode: "explicit",
      processorOptions: { autoStop, threshold, maxSeconds },
    });
    const chunks: Int16Array[] = [];
    await new Promise<void>((resolve) => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      let received = Date.now();
      const watchdog = setInterval(() => {
        if (Date.now() - received > 10000) {
          interrupted = true;
          finish();
        }
      }, 1000);
      const finish = () => {
        clearTimeout(timer);
        clearInterval(watchdog);
        node.port.onmessage = null;
        resolve();
      };
      stop = () => {
        // Stop hardware immediately; flush the worklet's already captured final block.
        stream?.getTracks().forEach((track) => track.stop());
        node.port.postMessage("stop");
        timer = setTimeout(() => finish(), 1000);
      };
      signal.addEventListener("abort", stop, { once: true });
      node.onprocessorerror = () => {
        interrupted = true;
        finish();
      };
      stream!
        .getTracks()
        .forEach((track) =>
          track.addEventListener("ended", stop, { once: true }),
        );
      node.port.onmessage = ({ data }) => {
        received = Date.now();
        chunks.push(data.pcm);
        level(data.level, data.seconds);
        if (data.done) finish();
      };
      context!.createMediaStreamSource(stream!).connect(node);
      node.connect(context!.destination); // Processor leaves its output at zero: no microphone feedback.
      if (signal.aborted) stop();
    });
    return { blob: pcmWav(chunks), interrupted };
  } finally {
    signal.removeEventListener("abort", stop);
    stream?.getTracks().forEach((track) => track.stop());
    if (context && context.state !== "closed") await context.close();
  }
}
