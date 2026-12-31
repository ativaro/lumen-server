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

// The one small kind that every device of a chat plays, iPhone included. Never bare "audio/mp4": Chromium then records
// Opus into it. A browser without it (Firefox, Chromium on Linux) sends the WAV.
const compact = "audio/mp4;codecs=mp4a.40.2";

/** The microphone once more, as AAC. Answers how to end it: that gives the recording, or nothing where the browser did
 *  not finish it. Nothing at all where it cannot record this kind. */
function smallRecording(stream: MediaStream) {
  try {
    if (typeof MediaRecorder !== "function" || !MediaRecorder.isTypeSupported(compact)) return;
    const recorder = new MediaRecorder(stream, { mimeType: compact, audioBitsPerSecond: 32000 });
    const parts: Blob[] = [];
    const done = new Promise<Blob | undefined>((resolve) => {
      recorder.ondataavailable = (event) => parts.push(event.data);
      // The type without its codecs: Drive takes no parameters and would call the file unknown.
      recorder.onstop = () => resolve(new Blob(parts, { type: "audio/mp4" }));
      recorder.onerror = () => resolve(undefined);
    });
    // In one piece: cut into pieces, a file may not say how long it is.
    recorder.start();
    return async () => {
      if (recorder.state !== "inactive") recorder.stop();
      const late = new Promise<undefined>((resolve) => setTimeout(resolve, 2000));
      const blob = await Promise.race([done, late]);
      return blob?.size ? blob : undefined;
    };
  } catch {
    return;
  }
}

/** No upload: caller must explicitly save the returned recording. Abort stops capture. `small` asks for the same
 *  recording compressed as well, for sending; `blob` is always the WAV. */
export async function recordAudio(
  signal: AbortSignal,
  level: (value: number, seconds: number, pcm: Int16Array) => void,
  autoStop: boolean,
  threshold: number,
  maxSeconds = 900,
  small = false,
  silenceSeconds?: number,
): Promise<{ blob: Blob; interrupted: boolean; small?: Blob }> {
  if (!navigator.mediaDevices?.getUserMedia)
    throw Error(
      "Mikrofonaufnahme benötigt einen unterstützten Browser und HTTPS.",
    );
  let stream: MediaStream | undefined, context: AudioContext | undefined;
  let stop = () => {};
  let interrupted = false;
  let end: ReturnType<typeof smallRecording>, ended: Promise<Blob | undefined> | undefined;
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
      processorOptions: { autoStop, threshold, maxSeconds, silenceSeconds },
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
        // Asked to end while the microphone is still open: what it heard up to now is in it.
        ended ??= end?.();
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
        level(data.level, data.seconds, data.pcm);
        if (data.done) finish();
      };
      context!.createMediaStreamSource(stream!).connect(node);
      if (small) end = smallRecording(stream!);
      node.connect(context!.destination); // Processor leaves its output at zero: no microphone feedback.
      if (signal.aborted) stop();
    });
    // The limit and the silence end it without `stop`.
    ended ??= end?.();
    const packed = await ended;
    // Without a single sample there is nothing to send, and after a fault only the PCM blocks are certain.
    return { blob: pcmWav(chunks), interrupted, small: interrupted || !chunks.some((chunk) => chunk.length) ? undefined : packed };
  } finally {
    signal.removeEventListener("abort", stop);
    stream?.getTracks().forEach((track) => track.stop());
    if (context && context.state !== "closed") await context.close();
  }
}
