// The capture of public/recorder.js: how long a silence ends a sentence. No browser, no sound.
// Run: node --experimental-strip-types tests/recorder.test.ts
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

let Capture: any;
new Function("AudioWorkletProcessor", "registerProcessor", "sampleRate", readFileSync(new URL("../public/recorder.js", import.meta.url), "utf8"))(
  class { port = { postMessage() {} }; },
  (_: string, made: unknown) => { Capture = made; },
  16000,
);

/** Feeds `[loud, seconds]` parts; answers after how many seconds the capture ended by itself, else nothing. */
function ends(silenceSeconds: number | undefined, ...parts: [boolean, number][]) {
  const node = new Capture({ processorOptions: { autoStop: true, threshold: 0.02, maxSeconds: 90, silenceSeconds } });
  let fed = 0;
  for (const [loud, seconds] of parts)
    for (let i = 0; i < seconds * 4; i++) {
      fed += 0.25;
      if (!node.process([[new Float32Array(4000).fill(loud ? 0.2 : 0)]])) return fed;
    }
}

// The spoken conversation: a pause to think of one second goes on, the next sentence ends a quarter second later.
assert.equal(ends(1.2, [true, 1.5], [false, 1], [true, 1]), undefined);
assert.equal(ends(1.2, [true, 1.5], [false, 5]), 1.5 + 1.25);
// A short opening („Ähm …“) is given two seconds.
assert.equal(ends(1.2, [true, 0.5], [false, 1.75], [true, 1]), undefined);
assert.equal(ends(1.2, [true, 0.5], [false, 5]), 0.5 + 2);
// Dictation, recordings and voice messages say nothing: three seconds as before, also after a short word.
assert.equal(ends(undefined, [true, 1.5], [false, 5]), 1.5 + 3);
assert.equal(ends(undefined, [true, 0.5], [false, 5]), 0.5 + 3);
// Nothing heard at all: twelve seconds.
assert.equal(ends(1.2, [false, 20]), 12);
console.log("recorder ok");
