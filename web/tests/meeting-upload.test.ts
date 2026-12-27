// usage: node --experimental-strip-types web/tests/meeting-upload.test.ts
import assert from "node:assert/strict";
import { deliver, keeper, type Post } from "../src/meeting-upload.ts";

const now = () => Promise.resolve();
type Said = number | "offline" | { waiting?: boolean; receipt?: string; again?: boolean; line?: number | null };
const server = (answers: Said[], sent: string[] = []): { sent: string[]; post: Post } => ({
  sent,
  post: async (kind, receipt) => {
    sent.push(receipt ? `${kind} ${receipt}` : kind);
    const next = answers.shift() ?? { line: 1 };
    if (next === "offline") throw new TypeError("offline");
    const status = typeof next === "number" ? next : 200;
    return { ok: status === 200, status, json: async () => (typeof next === "number" ? {} : next) };
  },
});
const run = async (answers: Said[]) => {
  const { sent, post } = server(answers);
  return { receipt: await deliver(post, now), sent };
};

// Full, away or no line: the same sentence again, until it is taken.
assert.deepEqual(await run([429, "offline", 502, 200]), { receipt: undefined, sent: ["sound", "sound", "sound", "sound"] });
// Taken and still waiting: the receipt says so.
assert.deepEqual(await run([{ waiting: true, receipt: "r1" }]), { receipt: "r1", sent: ["sound"] });
// Refused for good: once more, only to note that something is missing.
assert.deepEqual(await run([429, 409]), { receipt: undefined, sent: ["sound", "sound", "lost"] });
assert.deepEqual(await run([404, 404]), { receipt: undefined, sent: ["sound", "lost"] });

// What waits is asked after, oldest first; one a server that started anew does not know is handed in again, with its
// receipt, and asked after until it is written.
const sent: string[] = [];
const first = server([{ waiting: true }, "offline", { again: true }, { waiting: true, receipt: "a2" }, { waiting: true }, {}], sent);
const second = server([{ again: true }, {}], sent);
const kept = keeper(work => work(), now);
kept.keep(first.post, "a1");
kept.keep(second.post, "b1");
while (kept.held.size) await new Promise(done => setTimeout(done, 1));
assert.deepEqual(sent, ["ask a1", "ask a1", "ask a1", "sound a1", "ask b1", "sound b1", "ask a2", "ask a2"]);
console.log("ok");
