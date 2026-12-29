// References between Chat & Meet and the other apps: one card, one way to open the thing, one search "Aus Lumen",
// and next to a thing in its own app the way back to the messages that point at it.
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { FileText, Lock, Plus } from "lucide-react";
import { api } from "./api";
import { AppIcon } from "./app-icon";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";
import { locale, uiLanguage, tr } from "./i18n";
import { Loading } from "./loading";
import "./chat-links.css";

export type Kind = "note" | "file" | "folder" | "project" | "project_task" | "inbox_task" | "event"
  | "vault_entry" | "contact" | "mail_draft" | "reminder" | "mail" | "conversation" | "recording" | "code" | "system" | "incident" | "bookmark" | "household" | "memory";
/** A thing as the server lets this person see it; of one they may not see there is only `locked`. */
export type Card = {
  locked?: boolean; kind?: Kind; id?: string; title?: string; size?: number; mime?: string; done?: boolean; archived?: boolean; due?: string;
  start?: string; calendar?: string; calendar_id?: string; project_id?: string;
  owner?: string; sender?: string; url?: string; location?: string; type?: string;
  /** Of a conversation: its newest turn, which opens it. */
  task?: string;
  /** Mine, of a kind that can be read in a chat: sending it there lets the others read it. */
  own?: boolean;
  /** A note that is mine alone, not a project's: it can also be written in a chat. */
  mine?: boolean;
  /** Who reads the message may change its text there; on a card being sent, that they shall. */
  write?: boolean;
  /** Its sender lets me read it in the chat; I see it in no app of mine. */
  read?: boolean;
  /** On my own message: the others can read it there. */
  readable?: boolean;
  /** On my own message: who in the chat does not see it by this reference. */
  blind?: string[];
  /** On my own message: whether it can be let be read here or shared from here (`Unseen`). */
  share?: boolean;
  /** On my own message: I ended what the others could read there. */
  ended?: boolean;
};

const apps = [
  { name: "Tresor", icon: "vault", kinds: ["vault_entry"] },
  { name: "Drive", icon: "drive", kinds: ["file", "folder"] },
  { name: "Notes", icon: "wissen", kinds: ["note"] },
  { name: "Kalender", icon: "inbox", kinds: ["event"] },
  { name: "Projekte", icon: "workbench", kinds: ["project", "project_task"] },
  { name: "Inbox", icon: "inbox", kinds: ["inbox_task", "mail", "contact", "mail_draft"] },
  { name: "Mitteilungen", icon: "notification", kinds: ["reminder"] },
  { name: "Gespräche", icon: "search", kinds: ["conversation"] },
  { name: "Audio Studio", icon: "meetings", kinds: ["recording"] },
  { name: "Code & Automation", icon: "code", kinds: ["code"] },
  { name: "Infrastruktur", icon: "server", kinds: ["system", "incident"] },
  { name: "Lesezeichen", icon: "bookmarks", kinds: ["bookmark"] },
  { name: "Geräte & Verträge", icon: "household", kinds: ["household"] },
  { name: "Gedächtnis", icon: "wissen", kinds: ["memory"] },
] as const;
// The words these two apps use for the kinds of their own entries.
export const codeTypes: Record<string, string> = { app: "App", tool: "Werkzeug", automation: "Automation", code: "Code-Projekt" };
export const householdTypes: Record<string, string> = { contract: "Vertrag", device: "Gerät", event: "Ereignis" };
const appOf = (kind: Kind) => apps.find(app => (app.kinds as readonly string[]).includes(kind))!;

export const bytes = (size: number) => size < 1e6 ? `${Math.max(size ? 1 : 0, Math.round(size / 1000))} kB`
  : `${(size / (size < 1e9 ? 1e6 : 1e9)).toLocaleString(locale(), { maximumFractionDigits: 1 })} ${size < 1e9 ? "MB" : "GB"}`;
/** A date, or a time with its date, the way this person reads it. */
function when(value: string) {
  return value.length === 10
    ? new Date(value + "T12:00").toLocaleDateString(locale(), { weekday: "short", day: "2-digit", month: "2-digit" })
    : new Date(value).toLocaleString(locale(), { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}
function about(card: Card) {
  const task = () => [tr("Aufgabe"), tr(card.done ? "erledigt" : "noch offen"), card.due && when(card.due)].filter(Boolean).join(", ");
  switch (card.kind!) {
    case "vault_entry": return tr("Sichere Notiz");
    case "note": return tr("Notiz");
    case "file": return card.size === undefined ? tr("Datei") : bytes(card.size);
    case "folder": return tr("Ordner");
    case "project": return tr("Projekt");
    case "project_task": case "inbox_task": return task();
    case "event": return [card.start && when(card.start), card.calendar].filter(Boolean).join(", ");
    case "contact": return tr("Kontakt");
    case "mail_draft": return tr("Mail-Entwurf");
    case "reminder": return card.due ? when(card.due) : "";
    case "mail": return [tr("E-Mail"), card.sender].filter(Boolean).join(", ");
    case "conversation": return tr("Gespräch");
    case "recording": return tr("Aufnahme");
    case "code": return tr(codeTypes[card.type!] ?? "Code-Projekt");
    case "system": return card.location || tr("System");
    case "incident": return [tr("Störfall"), tr(card.done ? "geschlossen" : "noch offen")].join(", ");
    case "bookmark": return card.url?.replace(/^[a-z]+:\/\//i, "").split("/")[0] ?? "";
    case "household": return [tr(householdTypes[card.type!] ?? "Vertrag"), card.due && when(card.due)].filter(Boolean).join(", ");
    // The app already says Gedächtnis: the line does not say it twice (and „Erinnerung“ is the word of the reminder).
    case "memory": return "";
  }
}
// A Störfall's title is the server's own sentence. A draft can lose its subject when edited in Inbox.
const titleSaid = (card: Card) => card.kind === "vault_entry" ? tr("Tresor-Eintrag") : card.kind === "incident" ? tr(card.title)
  : card.kind === "mail_draft" && !card.title ? tr("Ohne Betreff") : card.title ?? "";
export const cardTitle = (card: Card) => card.locked ? tr("Gesperrter Inhalt") : titleSaid(card);
export const cardLabel = (card: Card) => {
  if (card.kind === "vault_entry") return titleSaid(card);
  // A contact, a draft and a reminder say what they are (like the page of a reminder does), the others the app they live in.
  const label = card.kind === "contact" || card.kind === "mail_draft" ? about(card) : card.kind === "reminder" ? tr("Erinnerung") : tr(appOf(card.kind!).name);
  return `${label}: ${titleSaid(card)}`;
};
export const AppSign = ({ kind, size = 26 }: { kind: Kind; size?: number }) => <AppIcon name={appOf(kind).icon} size={size} />;

/** Shows a page of Lumen; the main view owns the navigation and hears this. */
export function openPage(page: string, jump: { kind: string; id: string; task?: string } | null) {
  window.dispatchEvent(new CustomEvent("lumen-open", { detail: { page, jump } }));
}
export function openThing(card: Card) {
  const id = card.id!;
  switch (card.kind!) {
    case "vault_entry": return openPage("vault", { kind: "vault_entry", id });
    case "note": return openPage("note", { kind: "note", id });
    case "file": return openPage("files", { kind: "file", id });
    case "folder": return openPage("files", { kind: "folder", id });
    case "project": return openPage("projects", { kind: "project", id });
    case "project_task": return openPage("projects", { kind: "project", id: card.project_id!, task: id });
    case "inbox_task": return openPage("inbox", { kind: "inbox_task", id });
    case "event": return openPage("inbox", { kind: "calendar_event", id: card.calendar_id!, task: id });
    case "contact": return openPage("inbox", { kind: "inbox_contact", id });
    case "mail_draft": return openPage("inbox", { kind: "inbox_draft", id });
    // One that is not due yet stands under „Später“, a closed one in the history: the page opens where it is.
    case "reminder": return openPage("notifications", { kind: "reminder", id, task: card.archived ? "history" : card.done ? "done" : card.due && Date.parse(card.due) > Date.now() ? "later" : "open" });
    case "mail": return openPage("inbox", { kind: "inbox_message", id });
    case "conversation": return openPage("conversations", { kind: "conversation", id: card.task ?? id });
    case "recording": return openPage("media", { kind: "record", id });
    case "code": return openPage("code", { kind: "code", id });
    case "system": return openPage("infrastructure", { kind: "system", id });
    case "incident": return openPage("infrastructure", { kind: "incident", id, task: card.owner });
    case "bookmark": return openPage("bookmarks", { kind: "bookmark", id });
    case "household": return openPage("household", { kind: "household", id });
    case "memory": return openPage("memory", { kind: "memory", id });
  }
}

/** The same thing as an address of this Server, as `readAppRoute` reads it. An app that takes no address of a single
 * thing opens at its start. */
function address(card: Card) {
  const id = card.id!;
  const query: Record<string, string | undefined> = ({
    vault_entry: { app: "vault" }, note: { app: "note", note: id }, file: { app: "files", file: id }, folder: { app: "files", folder: id },
    project: { app: "projects", project: id }, project_task: { app: "projects", project: card.project_id, project_task: id },
    inbox_task: { app: "inbox", inbox_task: id }, event: { app: "inbox", calendar: card.calendar_id, event: id },
    contact: { app: "inbox", contact: id }, mail_draft: { app: "inbox", draft: id }, reminder: { app: "notifications" }, mail: { app: "inbox", mail: id },
    conversation: { app: "conversations", task: card.task ?? id }, recording: { app: "media", record: id }, code: { app: "code", entry: id },
    system: { app: "infrastructure" }, incident: { app: "infrastructure", owner: card.owner },
    bookmark: { app: "bookmarks" }, household: { app: "household" }, memory: { app: "memory", document: id },
  } satisfies Record<Kind, Record<string, string | undefined>>)[card.kind!];
  return "/?" + new URLSearchParams(Object.entries(query).filter((pair): pair is [string, string] => !!pair[1]));
}

/** What leads to a thing. A window of Lumen Desktop shows its own app only: there it is a link, which the desktop
 * app opens in the person's browser. */
export function Way({ card, className, drag, onClick, children }: { card: Card; className?: string; drag?: boolean; onClick?: () => void; children: ReactNode }) {
  if (!onClick && isDesktopPresentation()) return <a className={className} href={address(card)} target="_blank" rel="noopener noreferrer">{children}</a>;
  return <button type="button" className={className} onClick={onClick ?? (() => openThing(card))} draggable={drag}
    onDragStart={drag ? event => event.dataTransfer.setData("text/lumen", JSON.stringify(card)) : undefined}>{children}</button>;
}

// A window of Lumen Desktop may lack the right for another app's thing and gets it locked: `at`, the address of the
// place where the card stands, then leads the browser to it, which shows the card with the person's own rights.
export function LinkCard({ card, onClick, drag, at, from }: { card: Card; onClick?: () => void; drag?: boolean; at?: string; from?: string }) {
  // What can be written there opens as its editor beside the chat, for its owner too.
  if (card.write && onClick) return <button type="button" className="lk-card" onClick={onClick}>
    <AppSign kind={card.kind!} />
    <span><b>{titleSaid(card)}</b><small>{[tr(appOf(card.kind!).name), from && tr("von {0}").replace("{0}", () => from), tr("hier mitschreiben")].filter(Boolean).join(" · ")}</small></span>
  </button>;
  // What the sender lets be read opens here, beside the chat, in every window.
  if (card.read) return <button type="button" className="lk-card" onClick={onClick}>
    <AppSign kind={card.kind!} />
    <span><b>{titleSaid(card)}</b><small>{[tr(appOf(card.kind!).name), from && tr("von {0}").replace("{0}", () => from), tr("hier nur lesen")].filter(Boolean).join(" · ")}</small></span>
  </button>;
  if (card.locked) return at && isDesktopPresentation()
    ? <a className="lk-card locked" href={at} target="_blank" rel="noopener noreferrer"><Lock size={20} aria-hidden="true" />
      <span><b>{tr("In diesem Fenster nicht zu sehen")}</b><small>{tr("Im Browser öffnen")}</small></span>
    </a>
    : <div className="lk-card locked"><Lock size={20} aria-hidden="true" />
      <span><b>{tr("Inhalt, den du nicht sehen darfst")}</b><small>{tr("Kein Titel, keine Vorschau. Oder es gibt ihn nicht mehr.")}</small></span>
    </div>;
  return <Way card={card} className="lk-card" onClick={onClick} drag={drag}>
    <AppSign kind={card.kind!} />
    <span><b>{titleSaid(card)}</b><small>{[tr(appOf(card.kind!).name), about(card)].filter(Boolean).join(" · ")}</small></span>
  </Way>;
}

/** A picture of a chat as the viewer shows it. `message`: the one it stands in, by id. */
export type Picture = { src: string; name: string; mime: string; message: string };
/** The pictures of one message, as it shows them: its own, then those of the Drive its sender lets be read there. */
export function picturesOf(chat: string, message: string, file: { name: string; mime?: string } | null | undefined, links: Card[]): Picture[] {
  const at = `/api/chats/${chat}/messages/${message}`;
  return [
    ...file ? [{ src: at + "/file", name: file.name, mime: file.mime ?? "", message }] : [],
    ...links.filter(link => link.kind === "file" && link.read).map(link => ({ src: `${at}/things/file/${link.id}/content`, name: link.title!, mime: link.mime ?? "", message })),
  ].filter(row => /^image\/(png|jpeg|webp|gif)$/.test(row.mime));
}

type Shared = { id: string; seq: number; sender: string; created: string; file: { name: string; size: number; mime: string } | null; links: Card[] };
export type SharedPage = { messages: Shared[]; more: boolean; names: Record<string, string> };

/** "Geteiltes" in a chat's info: the files and references of its messages, newest first, each leading to its message;
 *  a picture opens large first (`look`, with all of the list), and the viewer leads on to its message.
 *  Read when opened, and again, as far as it had got, when `version` says that what the chat shows of them changed.
 *  `kept`: what had been read when she jumped out of it; it stands again at once, open. */
export function SharedList({ chat, version, nameOf, named, jump, look, relook, kept }: { chat: string; version: string; nameOf: (id: string) => string;
  named: (names: Record<string, string>) => void; jump: (message: string, found: SharedPage, entry: Element) => void;
  look: (at: Picture, among: Picture[], show: (message: string) => void) => void; relook: (among: Picture[]) => void; kept?: SharedPage }) {
  const [open, setOpen] = useState(!!kept), [found, setFound] = useState(kept), [failed, setFailed] = useState(false);
  // Of two reads under way the later one counts.
  const asked = useRef(0);
  async function read(before?: number) {
    const turn = ++asked.current, path = `/chats/${chat}/shared`;
    // A change reads again as far down as the list had got: a jump to something old keeps the place.
    const until = before ? undefined : found?.messages.at(-1)?.seq;
    setFailed(false);
    try {
      let page = await api<SharedPage>(path + (before ? `?before=${before}` : ""));
      while (until && page.more && page.messages.at(-1)!.seq > until && turn === asked.current) {
        const next = await api<SharedPage>(`${path}?before=${page.messages.at(-1)!.seq}`);
        page = { ...next, messages: [...page.messages, ...next.messages], names: { ...page.names, ...next.names } };
      }
      if (turn !== asked.current) return;
      named(page.names);
      setFound(old => before && old ? { ...page, messages: [...old.messages, ...page.messages] } : page);
    } catch { if (turn === asked.current) setFailed(true); }
  }
  useEffect(() => { if (open) void read(); }, [open, chat, version]);
  const pictures = found?.messages.flatMap(row => picturesOf(chat, row.id, row.file, row.links)) ?? [];
  // A viewer opened here steps through what the list holds now: a picture that has left it leaves the viewer too.
  useEffect(() => { if (found) relook(pictures); }, [found]);
  const rows = found?.messages.flatMap(row => {
    // „Freigabe beendet“ and „Nie freigegeben“: what can be read or shared here tells them apart; a folder is Drive's.
    const state = (link: Card) => [
      link.ended && !link.readable ? tr("Freigabe beendet.") : link.blind && link.share !== undefined && link.kind !== "folder" ? tr("Nicht freigegeben.") : "",
      link.blind ? unseenSaid(link.blind.map(nameOf)) : "",
    ].filter(Boolean).join(" ");
    const item = (key: string, icon: ReactNode, title: string, kept: string, locked?: boolean, note?: string, path?: string) =>
      <button type="button" key={key} className={"lk-card" + (locked ? " locked" : "")} onClick={event => {
        const entry = event.currentTarget, at = path && pictures.find(picture => picture.src === `/api/chats/${chat}/messages/${row.id}/${path}`);
        if (at) look(at, pictures, message => jump(message, found!, entry)); else jump(row.id, found!, entry);
      }}>
        {icon}<span><b>{title}</b><small>{[kept, tr("von {0}").replace("{0}", () => nameOf(row.sender)), when(row.created)].filter(Boolean).join(" · ")}</small>{note && <small>{note}</small>}</span>
      </button>;
    return [
      row.file && item(row.id, <FileText size={20} aria-hidden="true" />, row.file.name, bytes(row.file.size), false, "", "file"),
      // In a window of Lumen Desktop locked may only mean that the window lacks that app's right, as `LinkCard` says.
      ...row.links.map((link, at) => link.locked
        ? item(row.id + at, <Lock size={20} aria-hidden="true" />, tr(isDesktopPresentation() ? "In diesem Fenster nicht zu sehen" : "Inhalt, den du nicht sehen darfst"), "", true)
        : item(row.id + at, <AppSign kind={link.kind!} />, titleSaid(link), tr(appOf(link.kind!).name), false, state(link), `things/file/${link.id}/content`)),
    ];
  });
  return <section className="lk-in lk-shared">
    <details open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{tr("Geteiltes")}</summary>
      <div>
        {!found && !failed && <Loading />}
        {rows && !rows.length && <small>{tr("Noch nichts geteilt.")}</small>}
        {rows}
        {failed && <><p className="error" role="alert">{tr("Gerade nicht lesbar.")}</p><button type="button" className="secondary" onClick={() => void read()}>{tr("Noch einmal")}</button></>}
        {found?.more && <button type="button" className="secondary" onClick={() => void read(found.messages.at(-1)!.seq)}>{tr("Mehr laden")}</button>}
      </div>
    </details>
  </section>;
}

/** What was made from a message, as a chip that leads to it; of one the reader may not see only that there is one. */
export function MadeChip({ card, at }: { card: Card; at: string }) {
  if (card.locked) {
    const said = <><Lock size={14} aria-hidden="true" />{tr("Daraus wurde etwas angelegt, das hier nicht zu sehen ist")}</>;
    return isDesktopPresentation() ? <a className="locked" href={at} target="_blank" rel="noopener noreferrer">{said}</a> : <span className="locked">{said}</span>;
  }
  return <Way card={card}><AppSign kind={card.kind!} size={16} /><span>{cardLabel(card)}</span></Way>;
}

/** "Aus Lumen": search everything this person can see and pick it for the message being written. */
export function FromLumen({ add }: { add: (card: Card) => void }) {
  const [query, setQuery] = useState(""), [items, setItems] = useState<Card[] | null>(null), [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api<{ items: Card[] }>("/chats/things?" + new URLSearchParams({ query }), undefined, undefined, controller.signal)
        .then(found => { if (!controller.signal.aborted) { setItems(found.items); setError(""); } })
        .catch(e => { if (!controller.signal.aborted) setError((e as Error).message); });
    }, query ? 200 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query]);
  return <>
    <input type="search" className="lk-search" maxLength={200} aria-label={tr("In Lumen suchen")} placeholder={tr("In Lumen suchen")}
      value={query} onChange={event => setQuery(event.target.value)} />
    {error && <p className="error" role="alert">{error}</p>}
    {!items && !error && <small role="status">{tr("Wird geladen …")}</small>}
    {items && !items.length && <small role="status">{tr(query ? "Nichts gefunden." : "Noch nichts da.")}</small>}
    {apps.map(app => {
      const found = items?.filter(card => (app.kinds as readonly string[]).includes(card.kind!)) ?? [];
      return found.length > 0 && <section key={app.name} className="lk-group" aria-label={tr(app.name)}>
        <h3>{tr(app.name)}</h3>
        {found.map(card => <div key={card.kind! + card.id} className="lk-item">
          <LinkCard card={card} drag onClick={() => add(card)} />
          <button type="button" className="secondary" aria-label={tr("{0} an die Nachricht hängen").replace("{0}", () => titleSaid(card))}
            onClick={() => add(card)}><Plus size={18} aria-hidden="true" /></button>
        </div>)}
      </section>;
    })}
  </>;
}

type Place = { chat: string; how: "shared" | "made" | "group" | "asked"; message: string | null; sender: string | null; text: string | null; created: string; readable?: boolean };
type Places = { places: Place[]; chats: { id: string; kind: "direct" | "group"; name: string; peer: string | null }[]; names: Record<string, string>; own?: boolean; mine?: boolean };
const hows = { shared: "dort geteilt", made: "daraus entstanden", group: "Gruppe ist mit diesem Projekt verknüpft", asked: "dort gefragt" };

/** What was chosen with "In Chat teilen", or shared into Lumen from another app; the chat takes it over when it opens.
 *  `done`: it stands in the input. */
export const offered: { chat?: string; card?: Card; share?: { text: string; files: File[]; done: () => void } } = {};
/** A sentence for Lumen about a chat that is not open yet (the ringing): the chat asks it when it opens, once. */
export const forLumen: { chat?: string; words?: string } = {};
/** Opens the chat with Lumen's panel beside it and asks `words` there. */
export function askLumenIn(chat: string, words: string) {
  forLumen.chat = chat; forLumen.words = words;
  openPage("chat", { kind: "chat", id: chat });
  // The page may not have followed (the person kept unsaved changes there): the sentence is not kept for a later visit.
  setTimeout(() => { if (forLumen.words === words) forLumen.chat = forLumen.words = undefined; }, 30000);
}

/** Where something is to go into a chat and there is none yet. */
export const NoChat = ({ start, disabled }: { start: () => void; disabled?: boolean }) => <>
  <p>{tr("Noch kein Chat. Beginne einen in Chat & Meet.")}</p>
  <button type="button" className="primary" disabled={disabled} onClick={start}>{tr("Neuer Chat")}</button>
</>;

/** "In Chat & Meet" next to a thing in its own app; `closed` where it sits above the content itself, so that it
 * takes one line there. With `share` off the thing is not offered to a chat, and without a place there is no block.
 * A window of Lumen Desktop knows its own app only, so it leaves this out, and so does a phone without the right
 * "chat". */
export function InChat({ kind, id, title, closed, share: offer = true, meeting }: { kind: Kind; id: string; title: string; closed?: boolean; share?: boolean;
  /** The chat a meeting's calendar entry belongs to: named here when she sees it. */ meeting?: string }) {
  const [data, setData] = useState<Places | null>(null), [picking, setPicking] = useState(false), [error, setError] = useState("");
  const [ended, setEnded] = useState(0);
  const away = isDesktopPresentation();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { setData(null); }, [kind, id]);
  useEffect(() => {
    setError(""); setPicking(false);
    if (away) return;
    const controller = new AbortController();
    api<Places>("/chats/linked?" + new URLSearchParams({ kind, id }), undefined, undefined, controller.signal)
      // A block that only adds a way to Chat never takes its page down: an answer without places shows nothing.
      .then(found => { if (!controller.signal.aborted && Array.isArray(found?.places) && Array.isArray(found.chats)) setData(found); })
      // Nothing to link to (not saved yet, in a trash): no block.
      .catch(e => { const status = (e as { status?: number }).status;
        if (!controller.signal.aborted && status !== 404 && !(status === 403 && isMobilePresentation())) setError((e as Error).message); });
    return () => controller.abort();
  }, [kind, id, away, ended]);
  useEffect(() => { if (picking) dialog.current?.showModal(); }, [picking]);
  if (error) return <p className="error" role="alert">{error}</p>;
  if (!data || !offer && !data.places.length) return null;
  // A direct chat carries no name of its own; it is called after the other person.
  const nameOf = (chat: string) => {
    const row = data.chats.find(row => row.id === chat);
    return row?.kind === "group" ? tr("Gruppe {0}").replace("{0}", () => row.name)
      : tr("Chat mit {0}").replace("{0}", () => data.names[row?.peer ?? ""] ?? tr("Abgeschaltetes Konto"));
  };
  const share = (chat: string) => {
    offered.chat = chat; offered.card = { kind, id, title, own: data.own, mine: data.mine };
    openPage("chat", { kind: "chat", id: chat });
  };
  // Said once per chat; one tap ends everything I let be read of this there.
  const open = new Set<string>(), first = (place: Place) => !!place.readable && !open.has(place.chat) && !!open.add(place.chat);
  const stop = (place: Place) => void api(`/chats/${place.chat}/messages/${place.message}/access`, { kind, id }, "DELETE")
    .then(() => setEnded(count => count + 1), e => setError((e as Error).message));
  return <section className="lk-in" aria-label={tr("In Chat & Meet")}>
    <details open={!closed}>
      <summary>{tr("In Chat & Meet")}{data.places.length > 0 && ` · ${data.places.length}`}</summary>
      <div>
        {data.places.map(place => <Fragment key={place.chat + place.how + place.message + place.created}>
          <button type="button" className="lk-card" onClick={() => openPage("chat", { kind: "chat", id: place.chat, task: place.message ?? undefined })}>
            <AppIcon name="chat" size={26} />
            <span><b>{nameOf(place.chat)}</b><small>{[tr(hows[place.how]), when(place.created), place.text].filter(Boolean).join(" · ")}</small></span>
          </button>
          {first(place) && <p className="lk-unseen"><span>{tr("Dort lesbar")}</span><button type="button" className="secondary" onClick={() => stop(place)}>{tr("Nicht mehr lesen lassen")}</button></p>}
        </Fragment>)}
        {meeting && data.chats.some(row => row.id === meeting) && !data.places.some(place => place.chat === meeting) &&
          <button type="button" className="lk-card" onClick={() => openPage("chat", { kind: "chat", id: meeting })}>
            <AppIcon name="chat" size={26} />
            <span><b>{nameOf(meeting)}</b><small>{tr("Besprechung")}</small></span>
          </button>}
        {!data.places.length && !meeting && <small>{tr("Noch in keinem Chat, den du siehst.")}</small>}
        {offer && <button type="button" className="secondary" onClick={() => setPicking(true)}>{tr("In Chat teilen")}</button>}
      </div>
    </details>
    {picking && <dialog ref={dialog} className="lk-dialog" aria-label={tr("In welchen Chat?")} onClose={() => setPicking(false)}>
      <h2>{tr("In welchen Chat?")}</h2>
      {data.chats.map(row => <button type="button" className="secondary" key={row.id} onClick={() => share(row.id)}>{nameOf(row.id)}</button>)}
      {!data.chats.length && <NoChat start={() => share("")} />}
      <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
    </dialog>}
  </section>;
}

// Where a thing is shared that Chat itself cannot open up: the kinds that are read in the chat have a button here,
// folders too in a session that may change shares.
const elsewhere: Partial<Record<Kind, string>> = {
  folder: "Freigeben geht in Drive im Browser.",
  project: "Freigeben geht in Projekte, für das ganze Projekt.",
  system: "Infrastruktur kann man heute nicht einzeln teilen.", incident: "Infrastruktur kann man heute nicht einzeln teilen.",
  memory: "Das Gedächtnis kann man heute nicht teilen.",
};

/** The lines under one message; from three blocked references on they wait behind one that says for whom. */
export function UnseenList({ links, nameOf, children }: { links: { blind?: string[] }[]; nameOf: (id: string) => string; children: ReactNode }) {
  const blocked = links.filter(link => link.blind);
  if (blocked.length < 3) return <>{children}</>;
  const who = new Intl.ListFormat(uiLanguage()).format([...new Set(blocked.flatMap(link => link.blind!))].map(nameOf));
  return <details className="lk-many">
    <summary>{tr("{1} Verweise ohne Zugang für {0}").replace("{0}", () => who).replace("{1}", () => String(blocked.length))}</summary>
    {children}
  </details>;
}

/** Who does not see what was sent by this reference (`title` where there are several): the same file may reach them
 *  another way, so the sentence speaks of the reference only. */
const unseenSaid = (who: string[], title?: string) => tr(who.length > 1 ? "{0} sehen über {1} nichts." : "{0} sieht über {1} nichts.")
  .replace("{0}", () => new Intl.ListFormat(uiLanguage()).format(who))
  .replace("{1}", () => title === undefined ? tr("diesen Verweis") : tr("den Verweis „{0}“").replace("{0}", () => title));

/** Somebody without an account reads along there, and reads nothing that is let be read. */
export const guestsSaid = () => tr("Gäste sehen es nicht.");

/** Who reads what is let be read in a chat, and how far: said before it happens, by every way, and under one's
 *  message after. Of `cards` of which only one's own become readable, it names those. A conversation is read as far as
 *  it went when it was sent, everything else as it is. */
export const readersSaid = (guests: boolean, cards: { own?: boolean; title?: string; kind?: Kind }[]) => {
  const lent = cards.filter(card => card.own), talks = lent.filter(card => card.kind === "conversation").length;
  const named = lent.length < cards.length ? lent.map(card => tr("„{0}“").replace("{0}", () => card.title!)) : [];
  return (named.length ? new Intl.ListFormat(uiLanguage()).format(named) + ": " : "")
    + tr(!talks ? "Alle im Chat und ihr Lumen können das lesen, auch spätere Änderungen."
      : talks === lent.length ? "Alle im Chat und ihr Lumen können das lesen: Fragen bis zum Schicken, spätere nicht."
      : "Alle im Chat und ihr Lumen können das lesen, auch spätere Änderungen; von einem Gespräch nur die Fragen bis zum Schicken.")
    + (guests ? " " + guestsSaid() : "");
};

/** Who can change a note that may be written in the chat, and that this also means deleting. */
export const writersSaid = () => tr("Alle im Chat und ihr Lumen können den Text ändern und löschen. Frühere Fassungen bleiben.");

/** Who reads the file a message carries, said before it is sent or let be read. Unlike what is lent, guests get it. */
export const attachedSaid = (guests: boolean) => tr("Alle im Chat und ihr Lumen können das lesen.") + (guests ? " " + tr("Gäste sehen angehängte Dateien.") : "");

/** Under one's own message: what the others can read there, said once, and for each thing the way to end it. A note
 *  of one's own also has writing there: switched on for this message, and off (like reading) for the whole chat. */
export function Readable({ links, several, busy, stop, write }: { links: Card[]; several: boolean; busy: boolean;
  stop: (link: Card) => void; write: (link: Card, on: boolean) => void }) {
  if (!links.length) return null;
  const named = (with_: string, without: string, link: Card) => several ? tr(with_).replace("{0}", () => link.title!) : tr(without);
  return <p className="lk-unseen">
    {links.some(link => link.write) && <span>{writersSaid()}</span>}
    {links.map(link => <Fragment key={link.kind! + link.id}>
      {link.kind === "note" && (link.write || link.mine) && <button type="button" className="secondary" disabled={busy} onClick={() => write(link, !link.write)}>
        {link.write ? named("Bei „{0}“ Mitschreiben beenden", "Mitschreiben beenden", link) : named("Bei „{0}“ mitschreiben lassen", "Mitschreiben lassen", link)}
      </button>}
      <button type="button" className="secondary" disabled={busy} onClick={() => stop(link)}>
        {named("„{0}“ nicht mehr lesen lassen", "Nicht mehr lesen lassen", link)}
      </button>
    </Fragment>)}
  </p>;
}

/** Under one's own message: who in the chat cannot see what was sent, and what can be done about it. */
export function Unseen({ link, who, several, guests, busy, open }: { link: Card; who: string[]; several: boolean; guests: boolean; busy: boolean; open: () => void }) {
  // A folder is shared in Drive; the other kinds with a button are only read here.
  const drive = link.kind === "folder";
  return <p className="lk-unseen">
    <span>{(link.ended ? tr("Freigabe beendet.") + " " : "") + unseenSaid(who, several ? link.title! : undefined)}</span>
    {link.share ? <button type="button" className="secondary" disabled={busy} onClick={open}>{tr(drive ? "Zum Lesen freigeben" : "Hier lesen lassen")}</button>
      : <span>{tr(link.share === false ? "Freigeben kann nur, wem das gehört." : elsewhere[link.kind!]!)}</span>}
    {link.share && !drive && <small>{tr("Danach gilt:") + " " + readersSaid(guests, [{ own: true, kind: link.kind }])}</small>}
  </p>;
}
