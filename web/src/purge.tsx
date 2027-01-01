// The one dialog for deleting for good, and the one way of every bin but Drive and Photos (`/trash/{kind}`,
// rust/src/purge): first name what goes and what stays, then delete exactly that.
import {useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject} from "react";
import {Trash2, X} from "lucide-react";
import {api} from "./api";
import "./files.css";
import {counted, locale, tr} from "./i18n";

export type PurgeRow = {key:string; name:string; icon?:ReactNode; detail?:string};
export type PurgeStays = {id:string; name:string; reason:string};
/** `goes`: how many entries go along with the named ones, counted by the server under the same signature. */
type Shown = {items:{id:string; name:string}[]; stays:PurgeStays[]; confirmation:string|null; goes?:number};
/** Modal while shown; gone, the focus is back on `opener`. A page may disable its button while it asks, which
 *  takes the focus off it before the dialog is there, so `usePurge` notes it when asked. */
function useModal(dialog:RefObject<HTMLDialogElement|null>, opener?:Element|null) {
  useLayoutEffect(() => {
    const shown = dialog.current;
    shown?.showModal();
    return () => { shown?.close(); (opener as HTMLElement|null|undefined)?.focus(); };
  }, []);
}

export function PurgeDialog({rows, total = rows.length, stays = [], busy, cancel, confirm, about, warning = tr("Ältere Serversicherungen enthalten die Einträge, bis sie ablaufen. Gespräche behalten ihren Text."), children, opener}:{
  /** More will go than `rows` names: only the first of a large bin are listed. */
  total?:number; rows:PurgeRow[]; stays?:PurgeStays[]; busy:boolean; cancel:()=>void; confirm:()=>void; about?:ReactNode; warning?:ReactNode; children?:ReactNode; opener?:Element|null;
}) {
  const [whole, setWhole] = useState(false);
  const visible = whole ? rows : rows.slice(0, 20);
  const remaining = rows.length - visible.length, unnamed = total - rows.length;
  const dialog = useRef<HTMLDialogElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  useModal(dialog, opener);
  useEffect(() => back.current?.focus(), []);
  return <dialog className="lf-dialog lf-purge" ref={dialog} aria-labelledby="purge-title"
    aria-describedby="purge-warning" onCancel={e=>{e.preventDefault(); if(!busy) cancel();}}>
    <div className="lf-dialogtitle">
      <h2 id="purge-title">{total === 1 && rows.length ? tr("„{0}“ endgültig löschen?").replace("{0}", () => rows[0].name)
        : total ? tr("{0} Einträge endgültig löschen?").replace("{0}", total.toLocaleString(locale()))
        : tr("Endgültig löschen")}</h2>
      <button disabled={busy} onClick={cancel} aria-label={tr("Schließen")}><X size={18}/></button>
    </div>
    <p id="purge-warning"><strong>{tr("Das lässt sich nicht zurücknehmen.")}</strong> {warning}</p>
    {about}
    {rows.length > 0 && <ul tabIndex={0} aria-label={tr("Einträge zum Löschen")}>
      {visible.map(row => <li key={row.key}>{row.icon}<bdi>{row.name}</bdi>{row.detail && <small>{row.detail}</small>}</li>)}
    </ul>}
    {remaining > 0 && <p>{counted(remaining, "1 weiterer Eintrag", "{0} weitere Einträge")} <button className="secondary" onClick={()=>setWhole(true)}>{tr("Alle {0} anzeigen").replace("{0}", rows.length.toLocaleString(locale()))}</button></p>}
    {unnamed > 0 && <p>{counted(unnamed, "1 weiterer Eintrag", "{0} weitere Einträge")}</p>}
    {stays.length > 0 && <ul tabIndex={0} aria-label={tr("Einträge, die bleiben")}>
      {stays.map(entry => <li key={entry.id}><span>{entry.reason}</span></li>)}
    </ul>}
    {children}
    <footer>
      <button className="secondary" ref={back} onClick={cancel} disabled={busy}>{tr("Abbrechen")}</button>
      {rows.length > 0 && <button className="primary" disabled={busy} onClick={confirm}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>}
    </footer>
  </dialog>;
}

/** Why nothing was deleted, over whatever the page reads again meanwhile. */
function Refusal({text, opener, close}:{text:string; opener:Element|null; close:()=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useModal(dialog, opener);
  return <dialog className="lf-dialog lf-purge" ref={dialog} aria-label={tr("Endgültig löschen")} onCancel={e=>{e.preventDefault(); close();}}>
    <p role="alert">{tr(text)}</p>
    <footer><button className="secondary" onClick={close}>{tr("Schließen")}</button></footer>
  </dialog>;
}

/** A bin's page: `ask` for the whole bin or named entries, render `dialog`. A refusal is said here, for every page;
 *  `finished` gets it too, to read the bin again. `about` adds what this bin has to say about the shown entries. */
export function usePurge(kind:string, finished:(refused?:string)=>void, about?:(ids:string[], goes:number)=>ReactNode) {
  const [shown, setShown] = useState<(Shown & {scope:object})|null>(null);
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState("");
  const opener = useRef<Element|null>(null);
  async function ask(target:{all:true}|{ids:string[]}, scope:{calendar?:string; project?:string} = {}) {
    setRefusal("");
    opener.current = document.activeElement;
    try { setShown({...await api<Shown>("/trash/" + kind, {...target, ...scope}), scope}); }
    catch (e) { setRefusal((e as Error).message); finished((e as Error).message); }
  }
  async function confirm() {
    if (!shown) return;
    setBusy(true);
    let refused:string|undefined;
    try {
      await api("/trash/" + kind, {...shown.scope, ids:shown.items.map(item => item.id), confirmation:shown.confirmation});
    } catch (e) { refused = (e as Error).message; }
    setBusy(false); setShown(null); setRefusal(refused || "");
    finished(refused);
  }
  const dialog = <>{shown && <PurgeDialog opener={opener.current} busy={busy} rows={shown.items.map(item => ({key:item.id, name:item.name}))}
    stays={shown.stays} about={shown.items.length > 0 && about?.(shown.items.map(item => item.id), shown.goes || 0)} cancel={()=>setShown(null)} confirm={()=>void confirm()}/>}
    {refusal && <Refusal opener={opener.current} text={refusal} close={()=>setRefusal("")}/>}</>;
  return {ask, dialog};
}
