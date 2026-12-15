// References between Chat & Meet and the other apps: one card, one way to open the thing, one search "Aus Lumen",
// and next to a thing in its own app the way back to the messages that point at it.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Lock, Plus } from "lucide-react";
import { api } from "./api";
import { AppIcon } from "./app-icon";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";
import { locale, tr } from "./i18n";
import "./chat-links.css";

export type Kind = "note" | "file" | "folder" | "project" | "project_task" | "inbox_task" | "event"
  | "vault_entry" | "contact" | "mail_draft" | "mail" | "conversation" | "recording" | "code" | "system" | "incident" | "bookmark" | "household" | "memory";
/** A thing as the server lets this person see it; of one they may not see there is only `locked`. */
export type Card = {
  locked?: boolean; kind?: Kind; id?: string; title?: string; size?: number; done?: boolean; due?: string;
  start?: string; calendar?: string; calendar_id?: string; project_id?: string;
  owner?: string; sender?: string; url?: string; location?: string; type?: string;
  /** Of a conversation: its newest turn, which opens it. */
  task?: string;
};

const apps = [
  { name: "Tresor", icon: "vault", kinds: ["vault_entry"] },
  { name: "Drive", icon: "drive", kinds: ["file", "folder"] },
  { name: "Notes", icon: "wissen", kinds: ["note"] },
  { name: "Kalender", icon: "inbox", kinds: ["event"] },
  { name: "Projekte", icon: "workbench", kinds: ["project", "project_task"] },
  { name: "Inbox", icon: "inbox", kinds: ["inbox_task", "mail", "contact", "mail_draft"] },
  { name: "Gespräche", icon: "search", kinds: ["conversation"] },
  { name: "Audio Studio", icon: "meetings", kinds: ["recording"] },
  { name: "Code & Automation", icon: "code", kinds: ["code"] },
  { name: "Infrastruktur", icon: "server", kinds: ["system", "incident"] },
  { name: "Bookmarks", icon: "bookmarks", kinds: ["bookmark"] },
  { name: "Geräte & Verträge", icon: "household", kinds: ["household"] },
  { name: "Gedächtnis", icon: "wissen", kinds: ["memory"] },
] as const;
// The words these two apps use for the kinds of their own entries.
const codeTypes: Record<string, string> = { app: "App", tool: "Werkzeug", automation: "Automation", code: "Code-Projekt" };
const householdTypes: Record<string, string> = { contract: "Vertrag", device: "Gerät", event: "Ereignis" };
const appOf = (kind: Kind) => apps.find(app => (app.kinds as readonly string[]).includes(kind))!;

export const bytes = (size: number) => size < 1e6 ? `${Math.max(1, Math.round(size / 1000))} kB` : `${(size / 1e6).toLocaleString(locale(), { maximumFractionDigits: 1 })} MB`;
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
    case "mail": return [tr("E-Mail"), card.sender].filter(Boolean).join(", ");
    case "conversation": return tr("Gespräch");
    case "recording": return tr("Aufnahme");
    case "code": return tr(codeTypes[card.type!] ?? "Code-Projekt");
    case "system": return card.location || tr("System");
    case "incident": return [tr("Störfall"), tr(card.done ? "geschlossen" : "noch offen")].join(", ");
    case "bookmark": return card.url?.replace(/^[a-z]+:\/\//i, "").split("/")[0] ?? "";
    case "household": return [tr(householdTypes[card.type!] ?? "Vertrag"), card.due && when(card.due)].filter(Boolean).join(", ");
    case "memory": return tr("Erinnerung");
  }
}
// A Störfall's title is the server's own sentence. A draft can lose its subject when edited in Inbox.
const titleSaid = (card: Card) => card.kind === "vault_entry" ? tr("Tresor-Eintrag") : card.kind === "incident" ? tr(card.title)
  : card.kind === "mail_draft" && !card.title ? tr("Ohne Betreff") : card.title ?? "";
export const cardTitle = (card: Card) => card.locked ? tr("Gesperrter Inhalt") : titleSaid(card);
export const cardLabel = (card: Card) => {
  if (card.kind === "vault_entry") return titleSaid(card);
  const label = card.kind === "contact" || card.kind === "mail_draft" ? about(card) : tr(appOf(card.kind!).name);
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

export function LinkCard({ card, onClick, drag }: { card: Card; onClick?: () => void; drag?: boolean }) {
  if (card.locked) return <div className="lk-card locked"><Lock size={20} aria-hidden="true" />
    <span><b>{tr("Inhalt, den du nicht sehen darfst")}</b><small>{tr("Kein Titel, keine Vorschau. Oder es gibt ihn nicht mehr.")}</small></span>
  </div>;
  return <button type="button" className="lk-card" onClick={onClick ?? (() => openThing(card))} draggable={drag}
    onDragStart={drag ? event => event.dataTransfer.setData("text/lumen", JSON.stringify(card)) : undefined}>
    <AppSign kind={card.kind!} />
    <span><b>{titleSaid(card)}</b><small>{tr(appOf(card.kind!).name)} · {about(card)}</small></span>
  </button>;
}

/** What was made from a message, as a chip that leads to it; of one the reader may not see only that there is one. */
export function MadeChip({ card }: { card: Card }) {
  if (card.locked) return <span className="locked"><Lock size={14} aria-hidden="true" />{tr("Daraus wurde etwas angelegt")}</span>;
  return <button type="button" onClick={() => openThing(card)}><AppSign kind={card.kind!} size={16} /><span>{cardLabel(card)}</span></button>;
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

type Place = { chat: string; how: "shared" | "made" | "group" | "asked"; message: string | null; sender: string | null; text: string | null; created: string };
type Places = { places: Place[]; chats: { id: string; kind: "direct" | "group"; name: string; peer: string | null }[]; names: Record<string, string> };
const hows = { shared: "dort geteilt", made: "daraus entstanden", group: "Gruppe ist mit diesem Projekt verknüpft", asked: "dort gefragt" };

/** What was chosen with "In Chat teilen"; the chat takes it over when it opens. */
export const offered: { chat?: string; card?: Card } = {};

/** "In Chat & Meet" next to a thing in its own app; `closed` where it sits above the content itself, so that it
 * takes one line there. With `share` off the thing is not offered to a chat, and without a place there is no block.
 * Chat is a page of the browser, so apps shown inside Lumen Desktop or the phone leave it out. */
export function InChat({ kind, id, title, closed, share: offer = true }: { kind: Kind; id: string; title: string; closed?: boolean; share?: boolean }) {
  const [data, setData] = useState<Places | null>(null), [picking, setPicking] = useState(false), [error, setError] = useState("");
  const away = isDesktopPresentation() || isMobilePresentation();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    setData(null); setError(""); setPicking(false);
    if (away) return;
    const controller = new AbortController();
    api<Places>("/chats/linked?" + new URLSearchParams({ kind, id }), undefined, undefined, controller.signal)
      // A block that only adds a way to Chat never takes its page down: an answer without places shows nothing.
      .then(found => { if (!controller.signal.aborted && Array.isArray(found?.places) && Array.isArray(found.chats)) setData(found); })
      // Nothing to link to (not saved yet, in a trash): no block.
      .catch(e => { if (!controller.signal.aborted && (e as { status?: number }).status !== 404) setError((e as Error).message); });
    return () => controller.abort();
  }, [kind, id, away]);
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
    offered.chat = chat; offered.card = { kind, id, title };
    openPage("chat", { kind: "chat", id: chat });
  };
  return <section className="lk-in" aria-label={tr("In Chat & Meet")}>
    <details open={!closed}>
      <summary>{tr("In Chat & Meet")}{data.places.length > 0 && ` · ${data.places.length}`}</summary>
      <div>
        {data.places.map(place => <button type="button" className="lk-card" key={place.chat + place.how + place.message + place.created}
          onClick={() => openPage("chat", { kind: "chat", id: place.chat, task: place.message ?? undefined })}>
          <AppIcon name="chat" size={26} />
          <span><b>{nameOf(place.chat)}</b><small>{[tr(hows[place.how]), when(place.created), place.text].filter(Boolean).join(" · ")}</small></span>
        </button>)}
        {!data.places.length && <small>{tr("Noch in keinem Chat, den du siehst.")}</small>}
        {offer && <button type="button" className="secondary" onClick={() => setPicking(true)}>{tr("In Chat teilen")}</button>}
      </div>
    </details>
    {picking && <dialog ref={dialog} className="lk-dialog" aria-label={tr("In welchen Chat?")} onClose={() => setPicking(false)}>
      <h2>{tr("In welchen Chat?")}</h2>
      {data.chats.map(row => <button type="button" className="secondary" key={row.id} onClick={() => share(row.id)}>{nameOf(row.id)}</button>)}
      {!data.chats.length && <>
        <p>{tr("Noch kein Chat. Beginne einen in Chat & Meet.")}</p>
        <button type="button" className="primary" onClick={() => share("")}>{tr("Neuer Chat")}</button>
      </>}
      <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
    </dialog>}
  </section>;
}

// Where a thing is shared that Chat itself cannot open up: only files and folders have a button here.
const elsewhere: Partial<Record<Kind, string>> = {
  note: "Notes kann man heute nicht einzeln teilen.", inbox_task: "Inbox kann man heute nicht einzeln teilen.",
  project: "Freigeben geht in Projekte, für das ganze Projekt.", project_task: "Freigeben geht in Projekte, für das ganze Projekt.",
  event: "Freigeben geht in Kalender, für den ganzen Kalender.",
  mail: "Inbox kann man heute nicht einzeln teilen.", conversation: "Gespräche kann man heute nicht einzeln teilen.",
  recording: "Aufnahmen kann man heute nicht einzeln teilen.", code: "Code & Automation kann man heute nicht einzeln teilen.",
  system: "Infrastruktur kann man heute nicht einzeln teilen.", incident: "Infrastruktur kann man heute nicht einzeln teilen.",
  bookmark: "Bookmarks kann man heute nicht einzeln teilen.", household: "Geräte & Verträge kann man heute nicht einzeln teilen.",
  memory: "Das Gedächtnis kann man heute nicht teilen.",
};

/** The lines under one message; from three blocked references on they wait behind one that says for whom. */
export function UnseenList({ links, nameOf, children }: { links: { blind?: string[] }[]; nameOf: (id: string) => string; children: ReactNode }) {
  const blocked = links.filter(link => link.blind);
  if (blocked.length < 3) return <>{children}</>;
  const who = new Intl.ListFormat(locale()).format([...new Set(blocked.flatMap(link => link.blind!))].map(nameOf));
  return <details className="lk-many">
    <summary>{tr("Für {0} nicht alles sichtbar: {1} Verweise").replace("{0}", () => who).replace("{1}", () => String(blocked.length))}</summary>
    {children}
  </details>;
}

/** Under one's own message: who in the chat cannot see what was sent, and what can be done about it. */
export function Unseen({ link, who, several, busy, open }: { link: Card & { share?: boolean }; who: string[]; several: boolean; busy: boolean; open: () => void }) {
  const names = new Intl.ListFormat(locale()).format(who);
  return <p className="lk-unseen">
    <span>{tr(who.length > 1 ? "{0} sehen {1} nicht." : "{0} sieht {1} nicht.").replace("{0}", () => names).replace("{1}", () => several ? tr("„{0}“").replace("{0}", () => link.title!) : tr("das"))}</span>
    {link.share ? <button type="button" className="secondary" disabled={busy} onClick={open}>{tr("Zum Lesen freigeben")}</button>
      : <span>{tr(link.share === false ? "Freigeben kann nur, wem das gehört." : elsewhere[link.kind!]!)}</span>}
  </p>;
}
