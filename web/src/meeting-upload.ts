// One sentence of the transcript on its way to the server: kept and sent again until the server has taken it, and
// then until its line stands, because a server that starts anew has forgotten what still waited there. What it
// refuses for good is noted as missing. No imports, so that `node web/tests/meeting-upload.test.ts` runs it.

type Answer = { ok: boolean; status: number; json(): Promise<{ waiting?: boolean; receipt?: string; again?: boolean }> };
/** "sound" sends the sentence, "ask" asks after one the server has taken, "lost" sends only the note that one is
 *  missing. The receipt is the server's word that it took the sentence before. */
export type Post = (kind: "sound" | "ask" | "lost", receipt?: string) => Promise<Answer>;

const sleep = (ms: number) => new Promise<unknown>(done => setTimeout(done, ms));

/** A line that is full (429), a server that is away and a broken connection mean "later". Answers the receipt of a
 *  sentence that still waits there, nothing once nothing is left to do. */
export async function deliver(post: Post, pause = sleep, receipt?: string): Promise<string | undefined> {
  for (let wait = 1000; ; wait = Math.min(wait * 2, 8000)) {
    const answer = await post("sound", receipt).catch(() => undefined);
    const taken = answer?.ok ? await answer.json().catch(() => undefined) : undefined;
    if (taken) return taken.waiting ? taken.receipt : undefined;
    if (answer && !answer.ok && answer.status !== 429 && answer.status < 500) {
      await post("lost", receipt).catch(() => undefined);
      return;
    }
    await pause(wait);
  }
}

/** What the server has taken and not written yet. It is asked after, oldest first and without the sound; one the
 *  server does not know any more is handed in again, in its turn (`send`). */
export function keeper(send: (work: () => Promise<unknown>) => Promise<unknown>, pause = sleep) {
  const held = new Map<Post, string>();
  let watching = false;
  async function watch() {
    watching = true;
    while (held.size) {
      await pause(10_000);
      for (const [post, receipt] of held) {
        const answer = await post("ask", receipt).catch(() => undefined);
        if (!answer || answer.status === 429 || answer.status >= 500) break;
        // Refused for good: nothing is left to ask after.
        const state = answer.ok ? await answer.json().catch(() => undefined) : {};
        // What came after one that waits is waiting too.
        if (!state || state.waiting) break;
        if (state.again) await send(async () => {
          const next = await deliver(post, pause, receipt);
          if (next) held.set(post, next); else held.delete(post);
        });
        else held.delete(post);
      }
    }
    watching = false;
  }
  return { held, keep(post: Post, receipt: string) { held.set(post, receipt); if (!watching) void watch(); } };
}
