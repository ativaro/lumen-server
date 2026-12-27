// The session instruction already survives compaction in OpenCode 2; its compaction hook takes Lumen's guidance.
// And what the person wrote and no model had answered yet when the engine shortened the conversation stands, word for
// word, in the requests the model is to answer: the engine shortens such a message like any other. Once a model has
// answered, the next shortening treats it like everything read: held on top of every later step, it would take the
// space in which the results of the model's tools arrive.
import { LumenContinuity } from "../lumen-continuity.mjs";

// The failures Lumen reports as "does not fit" (`project_messages` in v2.rs): she was told, nothing is owed.
const TOO_LARGE = ["provider.invalid-request", "compaction.failed"];
const said = content => content.filter(part => part.type === "text").map(part => part.text);
const pictures = content => content.filter(part => part.type === "media").map(part => JSON.stringify(part.media));
// Everything `a` says is in `b` as well: the same order, sent again after a turn that broke off.
const again = (a, b) => said(a).every(text => said(b).includes(text))
  && pictures(a).every(picture => pictures(b).includes(picture));
// A record that only holds her words, for they stand in the summary: its own line is for no model.
const unheld = messages => {
  for (let i = messages.length - 1; i >= 0; i--) if (messages[i].metadata?.lumenHeld) messages.splice(i, 1);
};

export default {
  id: "lumen-continuity",
  async setup(ctx) {
    const hooks = await LumenContinuity();
    // Per session: her messages that the engine shortened before a model had answered them.
    const asked = new Map();
    await ctx.session.hook("compaction", async event => {
      const output = { context: [] };
      await hooks["experimental.session.compacting"]({}, output);
      for (const text of output.context) event.system.push({ type: "text", text });
      const records = await ctx.session.context({ sessionID: event.sessionID });
      // Owed: what no model has answered and no turn that succeeded or was refused as too large has closed. A turn that
      // broke off leaves it owed: it goes on, also in an engine that was started anew.
      const closed = records.findLastIndex(r => r.type === "idle"
        && (r.outcome === "succeeded" || TOO_LARGE.includes(r.error?.type)));
      const answered = from => records.slice(from).some(r => r.type === "assistant" && r.content?.length);
      const before = records.some(r => r.type === "idle") ? [] : asked.get(event.sessionID) ?? [];
      const here = records.flatMap((record, i) => {
        const of = record.metadata?.lumenAsked;
        if (!(i > closed && (record.type === "user" || of)) || answered(i + 1)) return [];
        // A copy stands for the message it repeats, its pictures included.
        const known = before.find(kept => kept.id === (of ?? record.id));
        const content = known?.content ?? record.metadata?.lumenWords?.map(text => ({ type: "text", text }))
          ?? event.messages.find(m => m.id === record.id)?.content;
        return content ? [{ id: record.id, of, content }] : [];
      });
      // Shortened once more before any answer: what the last shortening already took out is still hers.
      const gone = answered(0) ? []
        : before.filter(kept => !here.some(h => h.id === kept.id || h.of === kept.id));
      const owed = [...gone, ...here];
      // Sent once more, it is owed once: twice over, what fits alone would not.
      asked.set(event.sessionID, owed.filter((one, i) => !owed.slice(i + 1).some(two => again(one.content, two.content))));
      unheld(event.messages);
    });
    // Called before every step, also right after a shortening. While no model has answered her words, a record of them
    // goes into the conversation itself: it is still there where the turn goes on in an engine that was started anew,
    // also after that one has shortened again, which does not carry an earlier summary's own words on. The record says
    // only what the summary does not.
    await ctx.session.hook("experimental.step", async event => {
      const kept = asked.get(event.sessionID);
      if (!kept) return;
      const records = await ctx.session.context({ sessionID: event.sessionID });
      // The next turn begins: nothing of the last one is owed any more.
      if (records.at(-1)?.type === "idle") return void asked.delete(event.sessionID);
      // What a summary carries along word for word.
      const carried = records.map(r => r.metadata?.recent ?? "").join("\n");
      for (const { id, content } of kept) {
        if (records.some(r => r.id === id || r.metadata?.lumenAsked === id)) continue;
        const words = said(content), left = words.filter(text => !carried.includes(text));
        if (words.length) event.messages.push({ text: left.join("\n\n") || "…",
          metadata: { lumenAsked: id, lumenWords: words, lumenHeld: !left.length } });
      }
    });
    // What is still owed and not in the request goes right behind the summary. Pictures always need this (a copy and a
    // summary are text).
    await ctx.session.hook("context", async event => {
      unheld(event.messages);
      const texts = event.messages.flatMap(m => said(m.content)).join("\n");
      const seen = event.messages.flatMap(m => pictures(m.content));
      const missing = (asked.get(event.sessionID) ?? []).flatMap(({ content }) => {
        const parts = content.filter(part => part.type === "text" ? !texts.includes(part.text)
          : part.type === "media" && !seen.includes(JSON.stringify(part.media)));
        return parts.length ? [{ role: "user", content: parts }] : [];
      });
      event.messages.splice(1, 0, ...missing);
    });
  },
};
