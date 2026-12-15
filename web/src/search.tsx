// One search for all apps: the magnifier in the header and Ctrl+K open it over everything; "Suchen" in the chat list and
// the magnifier of an open chat are the same search with a filter set. What may be found is decided by the server.
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { FileText, X } from "lucide-react";
import { api } from "./api";
import { AppIcon } from "./app-icon";
import { Face, mmss, stamp } from "./chat-face";
import { cardTitle, openPage, openThing, type Card } from "./chat-links";
import { plain } from "./chat-words";
import { tr } from "./i18n";
import "./search.css";

type App = "chat" | "note" | "memory" | "file" | "mail" | "event" | "project" | "task";
const apps: [App, string, string][] = [["chat", "Chat & Meet", "chat"], ["note", "Notes", "wissen"], ["memory", "Gedächtnis", "mark"], ["file", "Drive", "drive"], ["mail", "E-Mail", "inbox"], ["event", "Kalender", "inbox"], ["project", "Projekte", "workbench"], ["task", "Aufgaben", "mark"]];
/** Each resource hit keeps its kind and parent IDs so its existing detail route opens exactly that item. */
type Hit = {
  id: string; text: string;
  chat: string; sender: string; lumen: boolean; file: { name: string } | null; voice: number | null; created: string;
  group: boolean; name: string; icon: string; peer: string | null; link?: Card;
  title: string; updated: string; kind?: Card["kind"] | "task"; project_id?: string; calendar_id?: string; calendar?: string;
};
type Group = { app: App; hits: Hit[]; next: number | null };
type Found = { groups: Group[]; names: Record<string, string> };
type Preset = { app?: App; chat?: { id: string; name: string } };

export const openSearch = (preset: Preset = {}) => window.dispatchEvent(new CustomEvent("lumen-search", { detail: preset }));

const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
/** From where to where a chosen time reaches, by the calendar of this device. */
function range(time: string, since: string, until: string): [string?, string?] {
  const day = (value: Date, add = 0) => {
    value.setHours(0, 0, 0, 0); value.setDate(value.getDate() + add);
    return Number.isNaN(value.getTime()) ? undefined : value.toISOString();
  };
  if (time === "range") return [since ? day(new Date(since + "T00:00")) : undefined, until ? day(new Date(until + "T00:00"), 1) : undefined];
  return [time ? day(new Date(), -Number(time)) : undefined, undefined];
}
function marked(text: string, words: string[]) {
  if (!words.length) return text;
  const parts = text.split(new RegExp(`(${words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi"));
  return parts.map((part, at) => at % 2 ? <mark key={at}>{part}</mark> : part);
}

export function Search({ me }: { me: string }) {
  const dialog = useRef<HTMLDialogElement>(null), field = useRef<HTMLInputElement>(null);
  const [shown, setShown] = useState(false);
  // The word and the filters stay until the page is left.
  const [q, setQ] = useState(""), [app, setApp] = useState<App | "">(""), [chat, setChat] = useState<Preset["chat"]>();
  const [person, setPerson] = useState(""), [attachment, setAttachment] = useState(false);
  const [time, setTime] = useState(""), [since, setSince] = useState(""), [until, setUntil] = useState("");
  const [people, setPeople] = useState<{ id: string; name: string }[]>([]);
  const [found, setFound] = useState<Found & { asked: string }>();
  const [failed, setFailed] = useState(""), [again, setAgain] = useState(0);
  const [more, setMore] = useState<{ app: App; failed?: boolean }>();
  // The first hit that "Mehr laden" added: the keyboard goes on there.
  const added = useRef("");

  const only = !!(person || attachment || chat);
  const word = q.trim().length < 2 ? "" : q.trim().slice(0, 200);
  const [from, to] = range(time, since, until);
  const asked = new URLSearchParams(Object.entries({
    q: word, app: only ? "" : app, person, attachment: attachment ? "true" : "", chat: chat?.id ?? "", from: from ?? "", to: to ?? "",
  }).filter(([, value]) => value)).toString();

  useEffect(() => {
    const open = (event: Event) => {
      const preset = (event as CustomEvent<Preset>).detail;
      setApp(preset.app ?? ""); setChat(preset.chat); setShown(true);
      if (!dialog.current!.open) dialog.current!.showModal();
      field.current!.focus(); field.current!.select();
    };
    const key = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented || !(event.ctrlKey || event.metaKey) || event.shiftKey || event.altKey || event.key.toLowerCase() !== "k") return;
      event.preventDefault();
      // Already open: only back to the word, the filters stay.
      if (dialog.current!.open) { field.current!.focus(); field.current!.select(); } else openSearch();
    };
    // "Back" leaves the search too, so that it never lies over another page.
    const away = () => dialog.current!.close();
    window.addEventListener("lumen-search", open);
    window.addEventListener("keydown", key);
    window.addEventListener("popstate", away);
    return () => { window.removeEventListener("lumen-search", open); window.removeEventListener("keydown", key); window.removeEventListener("popstate", away); };
  }, []);
  useEffect(() => {
    if (shown) void api<{ people: { id: string; name: string }[] }>("/chats/people")
      .then(page => setPeople(page.people.filter(row => row.id !== me)), () => undefined);
  }, [shown]);
  useEffect(() => {
    setFailed(""); setMore(undefined);
    if (!asked) setFound(undefined);
    if (!shown || !asked) return;
    const controller = new AbortController();
    // The hits shown stay until the next ones are here; a short rest, so that not every letter asks.
    const timer = setTimeout(() => api<Found>("/search?" + asked, undefined, undefined, controller.signal).then(
      next => { if (!controller.signal.aborted) setFound({ ...next, asked }); },
      error => { if (!controller.signal.aborted) { setFound(undefined); setFailed((error as Error).message); } },
    ), 120);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [shown, asked, again]);
  useEffect(() => {
    if (!added.current) return;
    dialog.current?.querySelector<HTMLElement>(`[data-hit="${added.current}"]`)?.focus();
    added.current = "";
  }, [found]);

  async function load(group: Group) {
    const query = new URLSearchParams(found!.asked), before = found!.asked;
    query.set("app", group.app); query.set("before", String(group.next));
    setMore({ app: group.app });
    try {
      const page = await api<Found>("/search?" + query), next = page.groups[0];
      const fresh = next.hits.filter(hit => !group.hits.some(row => row.id === hit.id));
      added.current = fresh[0]?.id ?? "";
      setFound(old => old?.asked === before ? { ...old, names: { ...old.names, ...page.names },
        groups: old.groups.map(row => row.app === group.app ? { ...row, hits: [...row.hits, ...fresh], next: next.next } : row) } : old);
      setMore(undefined);
    } catch { setMore({ app: group.app, failed: true }); }
  }
  /** Arrows walk from the word through the hits and back; Enter in the word goes to the first one. */
  function walk(event: KeyboardEvent) {
    const hits = [...dialog.current!.querySelectorAll<HTMLElement>(".sx-hit")];
    const at = hits.indexOf(document.activeElement as HTMLElement), typing = document.activeElement === field.current;
    if (!hits.length || !typing && at < 0 || event.nativeEvent.isComposing) return;
    if (event.key !== "ArrowDown" && !(event.key === "Enter" && typing) && !(event.key === "ArrowUp" && at >= 0)) return;
    event.preventDefault();
    const next = event.key === "ArrowUp" ? at - 1 : at + 1;
    (next < 0 ? field.current! : hits[Math.min(next, hits.length - 1)]).focus();
  }
  function open(kind: App, hit: Hit) {
    dialog.current!.close();
    if (kind === "chat") openPage("chat", { kind: "chat", id: hit.chat, task: hit.id });
    else if (hit.kind === "task") openPage("tasks", { kind: "task", id: hit.id });
    else if (hit.kind) openThing({ kind: hit.kind, id: hit.id, project_id: hit.project_id, calendar_id: hit.calendar_id });
    else openPage(kind === "file" ? "files" : kind, { kind, id: hit.id });
  }

  const words = word ? word.split(/\s+/) : [];
  const nameOf = (id: string) => found?.names[id] ?? tr("Abgeschaltetes Konto");
  const groups = found?.groups.filter(group => group.hits.length) ?? [];
  const stale = !!found && found.asked !== asked;

  function row(kind: App, glyph: string, hit: Hit) {
    if (kind !== "chat") return <>
      <span className="sx-app"><AppIcon name={glyph} size={28} /></span>
      <span className="sx-text"><span><b>{marked(hit.title || tr("Ohne Titel"), words)}</b><small>{stamp(hit.updated)}</small></span>
        <span className="sx-line">{marked(hit.text || hit.calendar || "", words)}</span></span>
    </>;
    const title = hit.group ? hit.name : nameOf(hit.peer!);
    const sender = hit.lumen ? "Lumen" : hit.sender === me ? tr("Du") : nameOf(hit.sender);
    const line = plain(hit.text) || (hit.voice ? say("Sprachnachricht {0}", mmss(hit.voice)) : hit.link ? cardTitle(hit.link) : "");
    const file = hit.voice ? "" : hit.file?.name ?? "";
    return <>
      <Face group={hit.group} icon={hit.icon} person={hit.peer ?? undefined} name={title} />
      <span className="sx-text"><span><b>{title}</b><small>{stamp(hit.created)}</small></span>
        <span className="sx-line">{sender}: {marked(line || file, words)}</span>
        {line && file && <span><FileText size={16} aria-hidden="true" /><span className="sx-line">{marked(file, words)}</span></span>}
      </span>
    </>;
  }

  return <dialog ref={dialog} className="sx-dialog" aria-label={tr("Suchen")} onClose={() => setShown(false)}>
    <div className="sx" onKeyDown={walk}>
      <div className="sx-field" role="search">
        <input ref={field} type="text" inputMode="search" enterKeyHint="search" autoComplete="off" maxLength={200}
          placeholder={tr("Suchen")} aria-label={tr("Suchen")} value={q} onChange={event => setQ(event.target.value)} />
        <kbd>{tr("Strg K")}</kbd>
        <button type="button" className="sx-icon" aria-label={tr("Suche schließen")} onClick={() => dialog.current!.close()}><X size={18} aria-hidden="true" /></button>
      </div>
      <div className="sx-filters">
        <div role="group" aria-label={tr("App")}>
          {!only && <button type="button" className="sx-chip" aria-pressed={!app} onClick={() => setApp("")}>{tr("Alle")}</button>}
          {apps.filter(([id]) => !only || id === "chat").map(([id, name]) =>
            <button key={id} type="button" className="sx-chip" aria-pressed={(only ? "chat" : app) === id} onClick={() => setApp(id)}>{tr(name)}</button>)}
        </div>
        <div>
          <select aria-label={tr("Person")} value={person} onChange={event => setPerson(event.target.value)}>
            <option value="">{tr("Alle Personen")}</option>
            <option value={me}>{tr("Du")}</option>
            {people.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </select>
          <select aria-label={tr("Zeit")} value={time} onChange={event => setTime(event.target.value)}>
            <option value="">{tr("Jederzeit")}</option>
            <option value="0">{tr("Heute")}</option>
            <option value="7">{tr("7 Tage")}</option>
            <option value="30">{tr("30 Tage")}</option>
            <option value="range">{tr("Von … bis …")}</option>
          </select>
          {time === "range" && <>
            <input type="date" aria-label={tr("Von")} max="9999-12-31" value={since} onChange={event => setSince(event.target.value)} />
            <input type="date" aria-label={tr("Bis")} max="9999-12-31" value={until} onChange={event => setUntil(event.target.value)} />
          </>}
          <button type="button" className="sx-chip" aria-pressed={attachment} onClick={() => setAttachment(!attachment)}>{tr("Mit Anhang")}</button>
          {chat && <button type="button" className="sx-chip" aria-label={say("In „{0}“ entfernen", chat.name)}
            onClick={() => { setChat(undefined); field.current!.focus(); }}>{say("In „{0}“", chat.name)} <X size={14} aria-hidden="true" /></button>}
        </div>
        {!only && (!app || app === "mail" || app === "event") && <p className="sx-only">{tr("E-Mail und Kalender: bereits geladene Einträge.")}</p>}
        {only && <p className="sx-only">{tr("Person, Anhang und „In …“ gibt es nur in Chats; die anderen Apps sind ausgeblendet.")}</p>}
      </div>
      <div className="sx-results" aria-busy={stale || !!asked && !found && !failed}>
        <p className="sr-only" role="status">{found && !stale && groups.length ? say("{0} Treffer", String(groups.reduce((sum, group) => sum + group.hits.length, 0))) : ""}</p>
        {!asked ? <p className="sx-state">{tr("Gib mindestens zwei Zeichen ein oder wähle einen Filter.")}</p>
          : failed ? <div className="sx-state" role="alert"><p>{tr("Die Suche hat nicht geklappt.")} {failed}</p>
            <button type="button" className="secondary" onClick={() => { setAgain(again + 1); field.current!.focus(); }}>{tr("Erneut versuchen")}</button></div>
          : !found || stale && !groups.length ? <p className="sx-state" role="status">{tr("Wird gesucht …")}</p>
          : !groups.length ? <p className="sx-state" role="status">{tr("Nichts gefunden. Prüfe das Wort oder nimm einen Filter zurück.")}</p>
          : groups.map(group => {
            const [, name, glyph] = apps.find(([id]) => id === group.app)!;
            return <section key={group.app} aria-label={tr(name)}>
              <h3><AppIcon name={glyph} size={18} />{tr(name)}</h3>
              <ul>{group.hits.map(hit => <li key={hit.id}>
                <button type="button" className="sx-hit" data-hit={hit.id} onClick={() => open(group.app, hit)}>{row(group.app, glyph, hit)}</button>
              </li>)}</ul>
              {more?.app === group.app && more.failed && <p className="sx-only sx-failed" role="alert">{tr("Die Suche hat nicht geklappt.")}</p>}
              {group.next !== null && !stale && <button type="button" className="secondary sx-more" disabled={more?.app === group.app && !more.failed}
                onClick={() => void load(group)}>{tr("Mehr laden")}</button>}
            </section>;
          })}
      </div>
    </div>
  </dialog>;
}
