// Run: node web/scripts/check-recorder.mjs. No hardware or permissions needed.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
let Capture;
vm.runInNewContext(
  readFileSync(new URL("../public/recorder.js", import.meta.url), "utf8"),
  {
    AudioWorkletProcessor: class {
      port = {
        messages: [],
        postMessage(m) {
          this.messages.push(m);
        },
      };
    },
    sampleRate: 16000,
    registerProcessor: (_, implementation) => {
      Capture = implementation;
    },
  },
);
const create = (autoStop = true) =>
  new Capture({ processorOptions: { autoStop, threshold: 0.02 } });
function feed(capture, seconds, amplitude, blockSize = 128) {
  let remaining = seconds * 16000;
  while (remaining > 0 && !capture.closed) {
    const size = Math.min(blockSize, remaining);
    capture.process([[new Float32Array(size).fill(amplitude)]]);
    remaining -= size;
  }
}
let c = create();
feed(c, 1, 0.1);
feed(c, 5, 0);
assert.equal(c.closed, true);
assert.equal(c.port.messages.at(-1).seconds, 4);
assert.equal(
  c.port.messages.reduce((n, m) => n + m.pcm.length, 0),
  64000,
);
c = create();
feed(c, 15, 0);
assert.equal(c.port.messages.at(-1).seconds, 12);
c = create(false);
feed(c, 5, 0, 257);
assert.equal(c.closed, false);
c.port.onmessage();
assert.equal(c.closed, true);
assert.equal(
  c.port.messages.reduce((n, m) => n + m.pcm.length, 0),
  80000,
);
c = create(false);
feed(c, 901, 0.2, 2048);
assert.equal(c.port.messages.at(-1).seconds, 900);
assert.equal(c.closed, true);
c = create();
feed(c, 0.1, 2);
c.port.onmessage();
assert.equal(c.port.messages[0].pcm[0], 32767);
console.log(
  "PASS: PCM bounds, final flush, silence/no-speech end, varying frame sizes, 15-minute limit.",
);

c = new Capture({ processorOptions: { autoStop: false, threshold: 0.02, maxSeconds: 90 } });
feed(c, 91, 0.1);
assert.equal(c.port.messages.at(-1).seconds, 90);
