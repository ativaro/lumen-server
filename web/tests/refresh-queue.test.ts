import assert from "node:assert/strict";
import { test } from "node:test";
import { refreshQueue } from "../src/refresh-queue.ts";

test("historical events coalesce, including invalidations during a slow refresh", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const completions: (() => void)[] = [];
  let calls = 0;
  const queue = refreshQueue(() => {
    calls++;
    return new Promise<void>(resolve => completions.push(resolve));
  });
  queue.request();
  for (let i = 0; i < 1000; i++) queue.request();
  t.mock.timers.tick(4000);
  assert.equal(calls, 1, "slow requests must never overlap");
  completions.shift()!();
  await Promise.resolve();
  t.mock.timers.tick(250);
  assert.equal(calls, 2, "one trailing refresh must fetch changes that arrived in flight");
  completions.shift()!();
  await Promise.resolve();
  t.mock.timers.tick(4000);
  assert.equal(calls, 2, "the queue must become idle");
  queue.request();
  assert.equal(calls, 3, "later normal polling still works");
  queue.dispose();
  completions.shift()!();
});

test("an unsuccessful refresh does not prevent recovery", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let calls = 0;
  const queue = refreshQueue(async () => {
    if (++calls === 1) throw new Error("offline");
  });
  queue.request();
  queue.request();
  await Promise.resolve();
  t.mock.timers.tick(250);
  assert.equal(calls, 2);
  queue.dispose();
});

test("disposal cancels scheduled and in-flight followups for a departed view", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  for (const finishBeforeDisposal of [true, false]) {
    let calls = 0;
    let complete!: () => void;
    const queue = refreshQueue(() => {
      calls++;
      return new Promise<void>(resolve => { complete = resolve; });
    });
    queue.request();
    queue.request();
    if (finishBeforeDisposal) { complete(); await Promise.resolve(); }
    queue.dispose();
    if (!finishBeforeDisposal) { complete(); await Promise.resolve(); }
    queue.request();
    t.mock.timers.tick(4000);
    assert.equal(calls, 1);
  }
});

test("a request that ends something is read at once, not after the pause", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const completions: (() => void)[] = [];
  let calls = 0;
  const queue = refreshQueue(() => {
    calls++;
    return new Promise<void>(resolve => completions.push(resolve));
  });
  queue.request();
  completions.shift()!();
  await Promise.resolve();
  queue.request();
  assert.equal(calls, 1, "an ordinary request waits out the pause");
  queue.request(true);
  assert.equal(calls, 2, "an urgent one cuts the pause short");
  queue.request(true);
  assert.equal(calls, 2, "slow requests must never overlap");
  completions.shift()!();
  await Promise.resolve();
  assert.equal(calls, 3, "the read in flight is followed at once, without a pause");
  completions.shift()!();
  await Promise.resolve();
  t.mock.timers.tick(4000);
  assert.equal(calls, 3, "the queue must become idle");
  queue.dispose();
});
