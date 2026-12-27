// The transcript of a meeting and the times of its minutes. A time of the minutes is written [mm:ss] in the words of the
// message (so every device reads it); it names the line said that long after the first sentence of the meeting.
export type Line = { number: number; at: string; from: string; words: string };
/** What a line says where a sentence could not be written down (`meeting_script.rs`); shown in her language. */
export const MISSING = "[Hier fehlt etwas]";

/** The signs one answers a message, or somebody in a meeting, with at a click. */
export const signs = ["👍", "❤️", "😂", "🎉"];

/** How far from a time a line may lie and still be the one it names: the clocks of a line and of a model differ by a second or two. */
export const NEAR = 3;
const pad = (value: number) => String(value).padStart(2, "0");

/** Seconds as the minutes write them: minutes may pass 59. */
export const stamp = (seconds: number) => `${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`;

/** The seconds each line was said after the first one. */
export function offsets(lines: Line[]) {
  const first = lines.length ? Date.parse(lines[0].at) : 0;
  return lines.map(line => Math.max(0, Math.floor((Date.parse(line.at) - first) / 1000)));
}

/** The line a time names: the nearest one, the earlier of two. `exact` says whether it lies within NEAR seconds. */
export function lineAt(lines: Line[], seconds: number) {
  let found = -1, gap = Infinity;
  offsets(lines).forEach((offset, at) => { if (Math.abs(offset - seconds) < gap) { found = at; gap = Math.abs(offset - seconds); } });
  return { index: found, exact: found >= 0 && gap <= NEAR };
}

export type Part = string | { stamp: string; seconds: number };
const time = /\[(\d{1,3}):([0-5]\d)\]/g;

/** The words with the times in them set apart; no time, no change. */
export function parts(words: string): Part[] {
  const out: Part[] = [];
  let from = 0;
  for (const found of words.matchAll(time)) {
    if (found.index > from) out.push(words.slice(from, found.index));
    out.push({ stamp: found[1].padStart(2, "0") + ":" + found[2], seconds: Number(found[1]) * 60 + Number(found[2]) });
    from = found.index + found[0].length;
  }
  if (from < words.length) out.push(words.slice(from));
  return out;
}
