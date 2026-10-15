import { useEffect, useRef, useState } from "react";
import { tr } from "./i18n";
import { type NoteTable, tableMarkdown } from "./note-authoring";

export function NoteTableEditor({ table, changed, close, apply }: {
  table: NoteTable; changed: boolean; close: () => void; apply: (text: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [rows, setRows] = useState(table.rows);
  const [alignment, setAlignment] = useState(table.alignment.map(value => (value.startsWith(":") ? ":" : "") + "---" + (value.endsWith(":") ? ":" : "")));
  useEffect(() => { dialog.current?.showModal(); }, []);
  const width = rows[0].length;
  return <dialog ref={dialog} className="note-table-dialog" aria-labelledby="note-table-heading"
    onCancel={e => { e.preventDefault(); dialog.current?.close(); close(); }}>
    <h2 id="note-table-heading">{tr("Tabelle bearbeiten")}</h2>
    <p className="muted">{tr("Die erste Zeile enthält die Spaltenüberschriften.")}</p>
    <div className="note-table-scroll"><table><tbody>{rows.map((row, r) => <tr key={r}>
      {row.map((cell, c) => <td key={c}><input aria-label={`${tr("Zeile")} ${r + 1}, ${tr("Spalte")} ${c + 1}`}
        value={cell} onChange={e => setRows(rows.map((line, i) => i === r ? line.map((value, j) => j === c ? e.target.value : value) : line))}/></td>)}
      <td><button type="button" disabled={r === 0 || changed} aria-label={`${tr("Zeile entfernen")} ${r + 1}`}
        onClick={() => setRows(rows.filter((_, i) => i !== r))}>−</button></td>
    </tr>)}</tbody><tfoot><tr>{alignment.map((value, c) => <td key={c}>
      <select aria-label={`${tr("Spaltenausrichtung")} ${c + 1}`} value={value} onChange={e => setAlignment(alignment.map((v, i) => i === c ? e.target.value : v))}>
        <option value="---">{tr("Standard")}</option><option value=":---">{tr("Links")}</option>
        <option value=":---:">{tr("Zentriert")}</option><option value="---:">{tr("Rechts")}</option>
      </select>
      <button type="button" disabled={width <= 1 || changed} aria-label={`${tr("Spalte entfernen")} ${c + 1}`}
        onClick={() => { setRows(rows.map(row => row.filter((_, i) => i !== c))); setAlignment(alignment.filter((_, i) => i !== c)); }}>−</button>
    </td>)}</tr></tfoot></table></div>
    <div className="inline-actions">
      <button type="button" disabled={rows.length >= 200 || changed} onClick={() => setRows([...rows, Array<string>(width).fill("")])}>{tr("Zeile hinzufügen")}</button>
      <button type="button" disabled={width >= 30 || changed} onClick={() => { setRows(rows.map(row => [...row, ""])); setAlignment([...alignment, "---"]); }}>{tr("Spalte hinzufügen")}</button>
    </div>
    {changed && <p role="alert">{tr("Der Notiztext wurde inzwischen geändert. Tabelle erneut öffnen.")}</p>}
    <div className="inline-actions"><button type="button" onClick={() => { dialog.current?.close(); close(); }}>{tr("Abbrechen")}</button>
      <button type="button" className="primary" disabled={changed} onClick={() => { dialog.current?.close(); apply(tableMarkdown(rows, alignment)); }}>{tr("Übernehmen")}</button></div>
  </dialog>;
}
