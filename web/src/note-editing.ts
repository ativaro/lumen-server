export type NoteEdit = { start: number; end: number; text: string; anchor: number; focus: number };

export function wrapNote(value: string, start: number, end: number, marker: string): NoteEdit {
  return { start, end, text: marker + value.slice(start, end) + marker,
    anchor: start + marker.length, focus: end + marker.length };
}

export function prefixNote(value: string, start: number, end: number, prefix: string): NoteEdit {
  const first = start === 0 ? 0 : value.lastIndexOf("\n", start - 1) + 1;
  const last = end > start && value[end - 1] === "\n" ? end - 1 : end;
  const newline = value.indexOf("\n", last);
  const stop = newline < 0 ? value.length : newline;
  const text = value.slice(first, stop).split("\n").map(line => prefix + line).join("\n");
  return { start: first, end: stop, text, anchor: first + text.length, focus: first + text.length };
}

export function continueNote(value: string, start: number, end: number): NoteEdit | null {
  if (start !== end || (start < value.length && value[start] !== "\n")) return null;
  const lines = value.slice(0, start).split("\n");
  let fence = "";
  for (const line of lines) {
    const match = line.match(/^ {0,3}(`{3,}|~{3,})/);
    if (!match) continue;
    if (!fence) fence = match[1];
    else if (match[1][0] === fence[0] && match[1].length >= fence.length && !line.slice(match[0].length).trim()) fence = "";
  }
  if (fence) return null;
  const line = lines.at(-1)!;
  const match = line.match(/^(\s*)([-+*]|\d+[.)]) (\[[ xX]\] )?(.*)$/);
  if (!match) return null;
  if (!match[4].trim()) return { start: start - line.length, end, text: "", anchor: start - line.length, focus: start - line.length };
  const marker = /^\d/.test(match[2]) ? String(Number(match[2].slice(0, -1)) + 1) + match[2].slice(-1) : match[2];
  const text = "\n" + match[1] + marker + " " + (match[3] ? "[ ] " : "");
  return { start, end, text, anchor: start + text.length, focus: start + text.length };
}
