export type NoteHeading = { title: string; start: number; level: number };
export type NoteTable = { start: number; end: number; rows: string[][]; alignment: string[] };

// Keep offsets while excluding metadata and code from structural editing.
export function noteLines(value: string) {
  let start = 0, fence = "", metadata = /^---\r?\n[\s\S]*?\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/.test(value);
  return value.split(/(?<=\n)/).map((line, index) => {
    const offset = start; start += line.length;
    let visible = true;
    if (metadata) {
      visible = false;
      if (index > 0 && /^(---|\.\.\.)\s*$/.test(line)) metadata = false;
    } else {
      const match = line.match(/^ {0,3}(`{3,}|~{3,})/);
      if (fence) {
        visible = false;
        if (match && match[1][0] === fence[0] && match[1].length >= fence.length && !line.slice(match[0].length).trim()) fence = "";
      } else if (match) { visible = false; fence = match[1]; }
    }
    return { line, start: offset, end: start, visible };
  });
}

export function noteHeadings(value: string): NoteHeading[] {
  const lines = noteLines(value), result: NoteHeading[] = [];
  for (let i = 0; i < lines.length && result.length < 200; i++) {
    const row = lines[i]; if (!row.visible) continue;
    const heading = row.line.trimEnd().match(/^ {0,3}(#{1,6})\s+(.+?)\s*#*$/);
    const underline = lines[i + 1];
    if (heading) result.push({title: heading[2], level: heading[1].length, start: row.start});
    else if (row.line.trim() && underline?.visible && /^ {0,3}(=+|-+)\s*$/.test(underline.line)) {
      result.push({title: row.line.trim(), level: underline.line.includes("=") ? 1 : 2, start: row.start});
    }
  }
  return result;
}

export function tableCells(line: string): string[] {
  const source = line.trim(), result: string[] = []; let cell = "", slashes = 0;
  for (const char of source) {
    if (char === "|" && slashes % 2 === 0) { result.push(cell.trim()); cell = ""; }
    else if (char === "|" && slashes % 2) cell = cell.slice(0, -slashes) + "\\".repeat(Math.floor(slashes / 2)) + "|";
    else cell += char;
    slashes = char === "\\" ? slashes + 1 : 0;
  }
  result.push(cell.trim());
  if (source.startsWith("|")) result.shift();
  if (source.endsWith("|") && !/(?<!\\)(?:\\\\)*\\\|$/.test(source)) result.pop();
  return result;
}

export function tableAt(value: string, cursor: number): NoteTable | null {
  const lines = noteLines(value);
  let first = lines.findIndex(row => cursor >= row.start && (cursor < row.end || row.end === value.length));
  const tabular = (i: number) => !!lines[i]?.visible && lines[i].line.includes("|");
  if (!tabular(first)) return null;
  let last = first;
  while (tabular(first - 1)) first--;
  while (tabular(last + 1)) last++;
  if (first === last) return null;
  const header = tableCells(lines[first].line), alignment = tableCells(lines[first + 1].line);
  if (header.length !== alignment.length || !alignment.every(cell => /^:?-{3,}:?$/.test(cell))) return null;
  const rows = [header, ...lines.slice(first + 2, last + 1).map(row => tableCells(row.line))];
  if (rows.length > 200 || header.length > 30) throw new Error("Tabelleneditor: maximal 200 Zeilen und 30 Spalten.");
  if (rows.some(row => row.length > header.length)) throw new Error("Die Tabelle hat unterschiedlich viele Spalten. Bitte zuerst im Text korrigieren.");
  return {start: lines[first].start, end: lines[last].end,
    rows: rows.map(row => [...row, ...Array<string>(header.length - row.length).fill("")]), alignment};
}

export function tableMarkdown(rows: string[][], alignment: string[]) {
  const line = (cells: string[]) => "| " + cells.map(cell => cell.replace(/\r/g, "").replace(/\n/g, "<br>")
    .replace(/(\\*)\|/g, (_, slashes: string) => "\\".repeat(slashes.length * 2 + 1) + "|")).join(" | ") + " |";
  return [line(rows[0]), line(alignment), ...rows.slice(1).map(line)].join("\n");
}
