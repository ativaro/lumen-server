import { Fragment, useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Bookmark, MoreHorizontal, Plus } from "lucide-react";
import { api, type Task } from "./api";
import { InChat, openPage } from "./chat-links";
import { gone, lastRead } from "./read-requests";
import { locale, tr, useLanguage } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { Empty, PageTitle } from "./ui";
import "./bookmarks.css";

type Tile = {
  id: string; url: string; name: string; group: string; note: string; noted: string | null;
  state: "answers" | "silent" | "unchecked"; title: string; checked: string | null; logo: boolean; system: string | null;
};
// What Infrastruktur says about its systems and their Messwerte, as far as a tile shows it.
type Measured = {
  id: string; system_id: string; name: string; unit: string; last: { value: number | null; at: string; error?: string } | null;
  breach: { above: boolean; value: number | null; under?: string | null } | null;
};
type Infrastructure = { systems: { id: string; name: string }[]; metrics: Measured[] };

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
  return <span className={"bm-state " + tile.state}><i aria-hidden="true">{mark}</i> {tr(text)}{tile.checked && <> <span className="bm-when">· {when(tile.checked)}</span></>}</span>;
}

// The latest value of each Messwert, in the words of Infrastruktur; what is beyond its Schwelle comes first.
const measured = (rows: Measured[], system: string | null) => rows.filter(row => row.system_id === system).sort((a, b) => Number(!!b.breach) - Number(!!a.breach));
const remark = (row: Measured) => row.breach
  ? row.breach.under ? "wieder innerhalb der Schwelle" : row.breach.value === null ? "ohne Wert" : row.breach.above ? "über der Schwelle" : "unter der Schwelle"
  : row.last?.error ? "nicht gelesen" : row.last ? "" : "wird gleich gelesen";
function Values({ rows }: { rows: Measured[] }) {
  return <>{rows.map(row => {
    const said = remark(row), value = row.last?.value, over = !!row.breach && !row.breach.under;
    return <span className={over ? "bm-value over" : "bm-value"} key={row.id}>
      <span>{row.name}</span><b>{value === null || value === undefined ? "–" : `${value.toLocaleString(locale(), { maximumFractionDigits: 2 })} ${row.unit}`}</b>
      {said && <small>{over && <i aria-hidden="true">▲ </i>}{tr(said)}</small>}
    </span>;
  })}</>;
}
// On the tile at most three, with the time of the oldest of them.
function TileValues({ rows }: { rows: Measured[] }) {
  const shown = rows.slice(0, 3), read = shown.flatMap(row => row.last ? [row.last.at] : []).sort()[0];
  return <span className="bm-values">
    <Values rows={shown} />
    {read && <small>{say(shown.length === 1 ? "Messwert aus Infrastruktur, {0}" : "Messwerte aus Infrastruktur, {0}", when(read))}</small>}
  </span>;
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

export function Bookmarks({ jump }: { jump?: string }) {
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
  const [wish, setWish] = useState("");
  const [infra, setInfra] = useState<Infrastructure | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const wishField = useRef<HTMLInputElement>(null);
  // Infrastruktur is asked only where it is needed: for a tile of a system, and in the form that names one.
  const measure = useCallback(() => api<Infrastructure>("/infrastructure").then(setInfra).catch(() => undefined), []);

  // The addresses are asked while the page is open: now, after a change and when the person comes back.
  const refresh = useCallback(async () => {
    try {
      const page = await api<{ tiles: Tile[]; trash: Tile[] }>("/bookmarks");
      setTiles(page.tiles); setTrash(page.trash); setError("");
      if (!page.tiles.length) return;
      if (page.tiles.some(tile => tile.system)) void measure();
      setChecking(true);
      const now = await api<{ tiles: Tile[] }>("/bookmarks/check", {});
      setTiles(shown => shown && shown.map(tile => now.tiles.find(row => row.id === tile.id && row.url === tile.url) ?? tile));
    } catch (e) { if (gone(e)) { setTiles(null); setTrash([]); } setError((e as Error).message); }
    finally { setChecking(false); }
  }, [measure]);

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

  async function purge(question: string, which = "") {
    if (!confirm(question)) return;
    setBusy(true); setStatus("");
    try {
      await api("/bookmarks/trash" + which, undefined, "DELETE");
      setStatus(tr("Endgültig gelöscht."));
      void refresh();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  // A request to Lumen is an ordinary conversation, the same as one typed there; the page only starts it.
  async function ask(text: string) {
    setBusy(true); setStatus(""); setError("");
    try {
      const task = await api<Task>("/tasks", { prompt: text, kind: "assistant", idempotency_key: crypto.randomUUID() });
      openPage("conversations", { kind: "conversation", id: task.id });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  // Puts the beginning of a request into the line, for the person to finish.
  const begin = (text: string) => { setWish(text); requestAnimationFrame(() => wishField.current?.focus()); };
  const why = (tile: Tile) => void ask(say("Warum antwortet das Lesezeichen „{0}“ nicht?", tile.name));

  const all = tiles ?? [];
  const wanted = search.trim().toLowerCase();
  const shown = all.filter(tile => [tile.name, tile.url, tile.group, tile.note, tile.title].join("\n").toLowerCase().includes(wanted));
  const groups = [...new Set(shown.map(tile => tile.group))];
  const named = all.some(tile => tile.group);
  const silent = all.filter(tile => tile.state === "silent").length;
  const current = all.find(tile => tile.id === open?.id);
  const metrics = infra?.metrics ?? [], systems = infra?.systems ?? [];
  const count = [
    all.length === 1 ? tr("1 Lesezeichen") : say("{0} Lesezeichen", all.length),
    checking ? tr("Adressen werden geprüft …")
      : silent ? say(silent === 1 ? "{0} antwortet nicht" : "{0} antworten nicht", silent)
      : all.some(tile => tile.state === "answers") ? tr("alle geprüften antworten") : "",
  ].filter(Boolean).join(" · ");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    const change = { ...(current ? { id: current.id } : {}), url: data.get("url"), name: data.get("name"), group: data.get("group"), ...(data.has("system") ? { system: data.get("system") } : {}) };
    if (await save(change, "Gespeichert.")) shut(form);
  }
  const show = (edit: boolean, id = "") => { setError(""); setOpen({ edit, id }); if (edit) void measure(); };
  // A card in Chat & Meet leads to its tile: its details open once the tiles are there.
  const jumped = useRef("");
  useEffect(() => {
    if (jump && jumped.current !== jump && tiles?.some(tile => tile.id === jump)) { jumped.current = jump; show(false, jump); }
  }, [jump, tiles]);

  return <div className="bm-page">
    <PageTitle eyebrow={tr("Deine Startseite")} title={tr("Lesezeichen")}>
      <button className="primary" onClick={() => show(true)}><Plus size={16} aria-hidden="true" />{tr("Lesezeichen hinzufügen")}</button>
    </PageTitle>
    {all.length > 0 && <p className="bm-count">{count}</p>}
    {tiles && <div className="bm-bar">
      {all.length > 0 && <input ref={field} className="bm-search" type="search" aria-label={tr("Lesezeichen suchen")} placeholder={tr("Lesezeichen suchen (Taste /)")} value={search} onChange={e => setSearch(e.target.value)}
        onKeyDown={e => { if (e.key === "Enter" && wanted && shown[0]) window.open(shown[0].url, "_blank", "noopener,noreferrer"); }} />}
      <form className="bm-ask" onSubmit={e => { e.preventDefault(); if (wish.trim()) void ask(wish.trim()); }}>
        <input ref={wishField} aria-label={tr("Lumen um etwas bitten")} placeholder={tr("Bitte Lumen um etwas …")} value={wish} onChange={e => setWish(e.target.value)} />
        <button className="secondary" disabled={busy || !wish.trim()}>{tr("Lumen fragen")}</button>
      </form>
    </div>}
    <p className="bm-status" role="status">{status}</p>
    {error && !open && <p className="error" role="alert">{error}</p>}
    {tiles && !all.length && <>
      <Empty icon={Bookmark} title={tr("Noch keine Lesezeichen")} text={tr("Lumen sammelt die Adressen deiner Dienste und legt die Lesezeichen an. Oder lege selbst ein Lesezeichen an.")} />
      <p className="bm-offer"><button className="secondary" disabled={busy} onClick={() => void ask(tr("Richte meine Startseite ein") + ".")}><LumenHalo size={16} />{tr("Richte meine Startseite ein")}</button></p>
    </>}
    {all.length > 0 && !shown.length && <div className="bm-offer">
      <p className="muted">{tr("Kein Lesezeichen passt zu deiner Suche.")}</p>
      <button className="secondary" onClick={() => begin(say("Ich suche: {0}", search.trim()))}>{tr("Lumen danach fragen")}</button>
    </div>}

    {groups.map(group => <section key={group} aria-label={group || tr("Ohne Gruppe")}>
      {(group || named) && <h2>{group || tr("Ohne Gruppe")}</h2>}
      <ul className="bm-grid">
        {shown.filter(tile => tile.group === group).map(tile => <li className="bm-tile" key={tile.id}>
          <a href={tile.url} target="_blank" rel="noopener noreferrer">
            <Mark key={tile.url} tile={tile} />
            <span className="bm-name">{tile.name}</span>
            <span className="bm-host">{wrappable(host(tile.url))}</span>
            <State tile={tile} />
            {measured(metrics, tile.system).length > 0 && <TileValues rows={measured(metrics, tile.system)} />}
            {tile.note && <span className="bm-note"><small>{say("Satz von Lumen, {0}", when(tile.noted!))}</small>{tile.note}</span>}
          </a>
          <button className="bm-more" aria-label={say("Details zu {0}", tile.name)} onClick={() => show(false, tile.id)}><MoreHorizontal size={18} aria-hidden="true" /></button>
          {tile.state === "silent" && <button className="secondary bm-why" aria-label={say("Lumen: Warum? ({0})", tile.name)} disabled={busy} onClick={() => why(tile)}><LumenHalo size={14} />{tr("Lumen: Warum?")}</button>}
        </li>)}
      </ul>
    </section>)}

    {trash.length > 0 && <details className="bm-trash">
      <summary>{say("Papierkorb ({0})", trash.length)}</summary>
      <ul>{trash.map(tile => <li key={tile.id}>
        <span>{tile.name} <small>{wrappable(host(tile.url))}</small></span>
        <span className="bm-trash-actions">
          <button className="secondary" disabled={busy} onClick={() => void save({ id: tile.id, trashed: false }, "Zurückgeholt.")}>{tr("Zurückholen")}</button>
          <button className="secondary bm-forever" disabled={busy} onClick={() => void purge(say("„{0}“ endgültig löschen? Das lässt sich nicht zurückholen.", tile.name), "?id=" + tile.id)}>{tr("Endgültig löschen")}</button>
        </span>
      </li>)}</ul>
      {trash.length > 1 && <button className="secondary bm-forever" disabled={busy} onClick={() => void purge(say("{0} Lesezeichen im Papierkorb endgültig löschen? Das lässt sich nicht zurückholen.", trash.length))}>{tr("Papierkorb leeren")}</button>}
    </details>}

    {open?.edit && <Modal key={"edit" + open.id} close={() => setOpen(null)}>
      <form onSubmit={event => void submit(event)}>
        <h2 id="bm-dialog-title">{tr(current ? "Lesezeichen ändern" : "Lesezeichen hinzufügen")}</h2>
        <label>{tr("Adresse")}<input name="url" type="url" required maxLength={2000} placeholder={tr("https://dienst.example")} defaultValue={current?.url} /></label>
        <label>{tr("Name (leer: aus der Adresse)")}<input name="name" maxLength={80} defaultValue={current?.name} /></label>
        <label>{tr("Gruppe")}<input name="group" maxLength={40} list="bm-groups" defaultValue={current?.group} /></label>
        <datalist id="bm-groups">{[...new Set(all.map(tile => tile.group))].filter(Boolean).map(group => <option key={group} value={group} />)}</datalist>
        {systems.length > 0 && <label>{tr("System aus Infrastruktur (zeigt seine Messwerte)")}<select name="system" defaultValue={current?.system ?? ""}>
          <option value="">{tr("keines")}</option>
          {systems.map(system => <option key={system.id} value={system.id}>{system.name}</option>)}
        </select></label>}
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
        {systems.filter(system => system.id === current.system).map(system => <Fragment key={system.id}>
          <dt>{tr("System")}</dt><dd>{system.name}</dd>
          <dt>{tr("Messwerte")}</dt><dd>{measured(metrics, system.id).length ? <Values rows={measured(metrics, system.id)} /> : tr("Noch keine Messwerte")}</dd>
        </Fragment>)}
        {current.note && <><dt>{say("Satz von Lumen, {0}", when(current.noted!))}</dt><dd>{current.note}</dd></>}
      </dl>
      <InChat closed key={current.id} kind="bookmark" id={current.id} title={current.name} />
      {error && <p className="error" role="alert">{error}</p>}
      <div className="bm-actions">
        {current.state === "silent"
          ? <button className="primary" disabled={busy} onClick={() => why(current)}>{tr("Lumen: Warum?")}</button>
          : <button className="primary" onClick={e => { const name = current.name; shut(e.currentTarget); begin(say("Zum Lesezeichen „{0}“:", name) + " "); }}>{tr("Lumen dazu fragen")}</button>}
        <button className="secondary" onClick={() => show(true, current.id)}>{tr("Ändern")}</button>
        <button className="secondary" disabled={busy} onClick={e => { const button = e.currentTarget; void save({ id: current.id, trashed: true }, "In den Papierkorb gelegt.").then(ok => { if (ok) shut(button); }); }}>{tr("In den Papierkorb")}</button>
        {current.note && <button className="secondary" disabled={busy} onClick={() => void save({ id: current.id, note: "" }, "Satz entfernt.")}>{tr("Satz entfernen")}</button>}
        <button className="secondary" onClick={e => shut(e.currentTarget)}>{tr("Schließen")}</button>
      </div>
    </Modal>}
  </div>;
}
