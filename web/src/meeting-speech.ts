// The own microphone for the transcript of a meeting: what is loud enough, up to a pause, goes as one WAV of at most
// 25 seconds. Nothing is sent while nobody speaks. The capture is that of the recordings (public/recorder.js).
import { pcmWav } from "./audio";

/** Listens to `track` and hands each sentence to `send` with how long ago it began. Answers how to stop; what was
 *  being said then is still sent. */
export function listen(track: MediaStreamTrack, send: (wav: Blob, age: number) => void) {
  const context = new AudioContext({ sampleRate: 16000 });
  let said: Int16Array[] = [], before: Int16Array | undefined, voiced = 0, quiet = 0, stopped = false;
  const flush = () => {
    // Under half a second of voice is a cough or a knock.
    if (voiced >= 2) send(pcmWav(said), said.reduce((samples, block) => samples + block.length, 0) / 16);
    said = []; voiced = quiet = 0;
  };
  // Blocks of a quarter second: three quiet ones end a sentence, a hundred end one that does not stop.
  const hear = (block: Int16Array, level: number) => {
    const voice = level >= 0.015;
    if (!voice && !said.length) { before = block; return; }
    if (!said.length && before) said.push(before);
    said.push(block);
    if (voice) { voiced++; quiet = 0; } else quiet++;
    if (quiet >= 3 || said.length >= 100) flush();
  };
  void context.audioWorklet.addModule("/recorder.js").then(() => {
    if (stopped) return;
    const node = new AudioWorkletNode(context, "lumen-capture", {
      channelCount: 1, channelCountMode: "explicit", processorOptions: { autoStop: false, threshold: 1, maxSeconds: Infinity },
    });
    node.port.onmessage = ({ data }) => hear(data.pcm, data.level);
    context.createMediaStreamSource(new MediaStream([track])).connect(node);
    node.connect(context.destination); // The processor leaves its output at zero.
    return context.resume();
  }).catch(() => undefined);
  return () => { if (stopped) return; stopped = true; flush(); void context.close(); };
}
