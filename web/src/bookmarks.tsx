import { Fragment, useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Bookmark, MoreHorizontal, Plus } from "lucide-react";
import { api } from "./api";
import { gone, lastRead } from "./read-requests";
import { locale, tr, useLanguage } from "./i18n";
import { Empty, PageTitle } from "./ui";
import "./bookmarks.css";

type Tile = {
  id: string; url: string; name: string; group: string; note: string; noted: string | null;
  state: "answers" | "silent" | "unchecked"; title: string; checked: string | null; logo: boolean;
};

const marks = { answers: ["●", "antwortet"], silent: ["▲", "antwortet nicht"], unchecked: ["○", "nicht geprüft"] } as const;
const say = (text: string, value: string | number) => tr(text).replace("{0}", String(value));
const host = (url: string) => new URL(url).host;
// A long address breaks after a dot or a slash, not inside a word.
const wrappable = (text: string) => text.split(/(?<=\.|\/(?!\/))/).map((part, index) => <Fragment key={index}>{part}<wbr /></Fragment>);
function when(value: string) {
  const date = new Date(value), today = date.toDateString() === new Date().toDateString();
  return date.toLocaleString(locale(), { ...(today ? {} : { day: "2-digit", month: "2-digit" }), hour: "2-digit", minute: "2-digit" });
}

function State({ tile }: { tile: Tile }) {
  const [mark, text] = marks[tile.state];
  return <span className={"bm-state " + tile.state}><i aria-hidden="true">{mark}</i> {tr(text)}{tile.checked && ` · ${when(tile.checked)}`}</span>;
}

// The service's own logo, only ever as an image; the first letter where it has none or it cannot be shown.
function Mark({ tile }: { tile: Tile }) {
  const [failed, setFailed] = useState(false);
  return tile.logo && !failed
    ? <img className="bm-logo" src={`/api/bookmarks/${tile.id}/logo`} alt="" onError={() => setFailed(true)} />
    : <span className="bm-mark lumen-symbol" aria-hidden="true">{[...tile.name][0]?.toUpperCase()}</span>;
}

function Modal({ close, children }: { close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="bm-dialog" aria-labelledby="bm-dialog-title" onClose={close}>{children}</dialog>;
}
const shut = (element: Element) => element.closest("dialog")?.close();

export function Bookmarks() {
  useLanguage();
  const [known] = useState(() => lastRead<{ tiles: Tile[]; trash: Tile[] }>("/bookmarks"));
  const [tiles, setTiles] = useState<Tile[] | null>(known?.tiles ?? null);
  const [trash, setTrash] = useState<Tile[]>(known?.trash ?? []);
  const [open, setOpen] = useState<{ edit: boolean; id: string } | null>(null);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const field = useRef<HTMLInputElement>(null);

  // The addresses are asked while the page is open: now, after a change and when the person comes back.
  const refresh = useCallback(async () => {
    try {
      const page = await api<{ tiles: Tile[]; trash: Tile[] }>("/bookmarks");
      setTiles(page.tiles); setTrash(page.trash); setError("");
      if (!page.tiles.length) return;
      setChecking(true);
      const now = await api<{ tiles: Tile[] }>("/bookmarks/check", {});
      setTiles(shown => shown && shown.map(tile => now.tiles.find(row => row.id === tile.id && row.url === tile.url) ?? tile));
    } catch (e) { if (gone(e)) { setTiles(null); setTrash([]); } setError((e as Error).message); }
    finally { setChecking(false); }
  }, []);

  useEffect(() => {
    void refresh();
    const back = () => { if (document.visibilityState === "visible") void refresh(); };
    const slash = (event: KeyboardEvent) => {
      if (event.key !== "/" || (event.target as Element).closest("input,textarea,select,dialog,[contenteditable]")) return;
      event.preventDefault(); field.current?.focus();
    };
    document.addEventListener("visibilitychange", back);
    document.addEventListener("keydown", slash);
    return () => { document.removeEventListener("visibilitychange", back); document.removeEventListener("keydown", slash); };
  }, [refresh]);

  async function save(change: Record<string, unknown>, done: string) {
    setBusy(true); setStatus("");
    try {
      await api("/bookmarks", { tiles: [change] });
      setStatus(tr(done));
      void refresh();
      return true;
    } catch (e) { setError((e as Error).message); return false; }
    finally { setBusy(false); }
  }

  const all = tiles ?? [];
  const wanted = search.trim().toLowerCase();
  const shown = all.filter(tile => [tile.name, tile.url, tile.group, tile.note, tile.title].join("\n").toLowerCase().includes(wanted));
  const groups = [...new Set(shown.map(tile => tile.group))];
  const named = all.some(tile => tile.group);
  const silent = all.filter(tile => tile.state === "silent").length;
  const current = all.find(tile => tile.id === open?.id);
  const count = [
    all.length === 1 ? tr("1 Kachel") : say("{0} Kacheln", all.length),
    checking ? tr("Adressen werden geprüft …")
      : silent ? say(silent === 1 ? "{0} antwortet nicht" : "{0} antworten nicht", silent)
      : all.some(tile => tile.state === "answers") ? tr("alle geprüften antworten") : "",
  ].filter(Boolean).join(" · ");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    const change = { ...(current ? { id: current.id } : {}), url: data.get("url"), name: data.get("name"), group: data.get("group") };
    if (await save(change, "Gespeichert.")) shut(form);
  }
  const show = (edit: boolean, id = "") => { setError(""); setOpen({ edit, id }); };

  return <div className="bm-page">
    <PageTitle eyebrow={tr("Deine Startseite")} title="Bookmarks">
      <button className="primary" onClick={() => show(true)}><Plus size={16} aria-hidden="true" />{tr("Kachel hinzufügen")}</button>
    </PageTitle>
    {all.length > 0 && <>
      <p className="bm-count">{count}</p>
      <input ref={field} className="bm-search" type="search" aria-label={tr("Kacheln suchen")} placeholder={tr("Kacheln suchen (Taste /)")} value={search} onChange={e => setSearch(e.target.value)} />
    </>}
    <p className="bm-status" role="status">{status}</p>
    {error && !open && <p className="error" role="alert">{error}</p>}
    {tiles && !all.length && <Empty icon={Bookmark} title={tr("Noch keine Kacheln")} text={tr("Bitte Lumen im Gespräch: „Richte meine Startseite ein.“ Oder lege selbst eine Kachel an.")} />}
    {all.length > 0 && !shown.length && <p className="muted">{tr("Keine Kachel passt zu deiner Suche.")}</p>}

    {groups.map(group => <section key={group} aria-label={group || tr("Ohne Gruppe")}>
      {(group || named) && <h2>{group || tr("Ohne Gruppe")}</h2>}
      <ul className="bm-grid">
        {shown.filter(tile => tile.group === group).map(tile => <li className="bm-tile" key={tile.id}>
          <a href={tile.url} target="_blank" rel="noopener noreferrer">
            <Mark key={tile.url} tile={tile} />
            <span className="bm-name">{tile.name}</span>
            <span className="bm-host">{wrappable(host(tile.url))}</span>
            <State tile={tile} />
            {tile.note && <span className="bm-note"><small>{say("Satz von Lumen, {0}", when(tile.noted!))}</small>{tile.note}</span>}
          </a>
          <button className="bm-more" aria-label={say("Details zu {0}", tile.name)} onClick={() => show(false, tile.id)}><MoreHorizontal size={18} aria-hidden="true" /></button>
        </li>)}
      </ul>
    </section>)}

    {trash.length > 0 && <details className="bm-trash">
      <summary>{say("Papierkorb ({0})", trash.length)}</summary>
      <ul>{trash.map(tile => <li key={tile.id}>
        <span>{tile.name} <small>{wrappable(host(tile.url))}</small></span>
        <button className="secondary" disabled={busy} onClick={() => void save({ id: tile.id, trashed: false }, "Zurückgeholt.")}>{tr("Zurückholen")}</button>
      </li>)}</ul>
    </details>}

    {open?.edit && <Modal key={"edit" + open.id} close={() => setOpen(null)}>
      <form onSubmit={event => void submit(event)}>
        <h2 id="bm-dialog-title">{tr(current ? "Kachel ändern" : "Kachel hinzufügen")}</h2>
        <label>{tr("Adresse")}<input name="url" type="url" required maxLength={2000} placeholder="https://dienst.example" defaultValue={current?.url} /></label>
        <label>{tr("Name (leer: aus der Adresse)")}<input name="name" maxLength={80} defaultValue={current?.name} /></label>
        <label>{tr("Gruppe")}<input name="group" maxLength={40} list="bm-groups" defaultValue={current?.group} /></label>
        <datalist id="bm-groups">{[...new Set(all.map(tile => tile.group))].filter(Boolean).map(group => <option key={group} value={group} />)}</datalist>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="bm-actions">
          <button className="primary" disabled={busy}>{tr("Speichern")}</button>
          <button type="button" className="secondary" onClick={e => shut(e.currentTarget)}>{tr("Abbrechen")}</button>
        </div>
      </form>
    </Modal>}

    {open && !open.edit && current && <Modal key={"details" + open.id} close={() => setOpen(now => now?.edit ? now : null)}>
      <h2 id="bm-dialog-title">{current.name}</h2>
      <dl>
        <dt>{tr("Adresse")}</dt><dd><a href={current.url} target="_blank" rel="noopener noreferrer">{wrappable(current.url)}</a></dd>
        {current.group && <><dt>{tr("Gruppe")}</dt><dd>{current.group}</dd></>}
        <dt>{tr("Zustand")}</dt><dd><State tile={current} /></dd>
        {current.title && <><dt>{tr("Die Seite nennt sich")}</dt><dd>{current.title}</dd></>}
        {current.note && <><dt>{say("Satz von Lumen, {0}", when(current.noted!))}</dt><dd>{current.note}</dd></>}
      </dl>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="bm-actions">
        <button className="primary" onClick={() => show(true, current.id)}>{tr("Ändern")}</button>
        <button className="secondary" disabled={busy} onClick={e => { const button = e.currentTarget; void save({ id: current.id, trashed: true }, "In den Papierkorb gelegt.").then(ok => { if (ok) shut(button); }); }}>{tr("In den Papierkorb")}</button>
        {current.note && <button className="secondary" disabled={busy} onClick={() => void save({ id: current.id, note: "" }, "Satz entfernt.")}>{tr("Satz entfernen")}</button>}
        <button className="secondary" onClick={e => shut(e.currentTarget)}>{tr("Schließen")}</button>
      </div>
    </Modal>}
  </div>;
}
