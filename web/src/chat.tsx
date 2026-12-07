import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Check, CheckCheck, ChevronLeft, MoreHorizontal, PanelRight, SendHorizontal, X } from "lucide-react";
import { api } from "./api";
import { AppIcon } from "./app-icon";
import { locale, tr, useLanguage } from "./i18n";
import { liveRefresh } from "./live-refresh";
import { refreshQueue } from "./refresh-queue";
import "./chat.css";

type Member = { id: string; admin?: boolean; since: number; read: number };
type Message = {
  id?: string; seq: number; sender: string; text: string; note: string | null; about: string | null; created: string;
  reply?: string | null; quote?: { sender: string; text: string } | null;
};
type Row = { id: string; kind: "direct" | "group"; name: string; icon: string; unread: number; members: Member[]; last: Message | null };
type Room = {
  id: string; kind: "direct" | "group"; name: string; icon: string; admin: boolean; members: Member[]; messages: Message[];
  older?: boolean; more?: boolean; names: Record<string, string>;
};
type Person = { id: string; name: string };

const pictures = [["house", "Haus"], ["mountain", "Berg"], ["leaf", "Pflanze"], ["ball", "Ball"]] as const;
const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
const clock = (value: string) => new Date(value).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
// Whole days between a time and today, by the calendar of this device.
const ago = (value: string) => Math.round((new Date().setHours(0, 0, 0, 0) - new Date(value).setHours(0, 0, 0, 0)) / 86400000);
function day(value: string) {
  const days = ago(value);
  if (days === 0) return tr("Heute");
  if (days === 1) return tr("Gestern");
  return new Date(value).toLocaleDateString(locale(), { weekday: "short", day: "numeric", month: "long", ...(days > 300 ? { year: "numeric" } : {}) });
}
function stamp(value: string) {
  const days = ago(value);
  if (days === 0) return clock(value);
  if (days === 1) return tr("Gestern");
  return new Date(value).toLocaleDateString(locale(), days < 7 ? { weekday: "short" } : { day: "2-digit", month: "2-digit", year: "2-digit" });
}
// The same colour for the same person on every device.
const tint = (id: string) => 1 + [...id].reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4;
const initial = (name: string) => [...name.trim()][0]?.toLocaleUpperCase() ?? "?";

/** Read by everyone who is in the chat, has an account and could see the message. */
function seen(message: Message, members: Member[], names: Record<string, string>, me: string) {
  const others = members.filter(member => member.id !== me && member.id in names && member.since < message.seq);
  return others.length > 0 && others.every(member => member.read >= message.seq);
}
function Ticks({ read }: { read: boolean }) {
  const Icon = read ? CheckCheck : Check;
  return <span className={read ? "ch-ticks read" : "ch-ticks"} role="img" aria-label={read ? tr("gelesen") : tr("gesendet")}><Icon size={15} aria-hidden="true" /></span>;
}
function Face({ group, icon, person, name, large }: { group: boolean; icon?: string; person?: string; name: string; large?: boolean }) {
  return <span className={"ch-face" + (large ? " large" : "") + (group ? "" : " p" + tint(person ?? ""))} aria-hidden="true">
    {group ? <AppIcon name={"group-" + icon} size={large ? 52 : 30} /> : initial(name)}
  </span>;
}
function Modal({ title, close, action, children }: { title: string; close: () => void; action?: ReactNode; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="ch-dialog" aria-labelledby="ch-dialog-title" onClose={close}>
    <h2 id="ch-dialog-title">{title}</h2>{children}
    <div className="ch-actions">{action}<button type="button" className="secondary" onClick={event => event.currentTarget.closest("dialog")?.close()}>{tr("Abbrechen")}</button></div>
  </dialog>;
}
function Pictures({ value, pick }: { value: string; pick: (icon: string) => void }) {
  return <div className="ch-pictures" role="group" aria-label={tr("Bildzeichen")}>
    {pictures.map(([id, label]) => <button type="button" key={id} aria-pressed={value === id} aria-label={tr(label)} title={tr(label)} onClick={() => pick(id)}>
      <AppIcon name={"group-" + id} size={30} />
    </button>)}
  </div>;
}

export function Chat({ me }: { me: string }) {
  useLanguage();
  const [chats, setChats] = useState<Row[] | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const [open, setOpen] = useState("");
  const [room, setRoom] = useState<Room | null>(null);
  const [filter, setFilter] = useState<"all" | "groups">("all");
  const [side, setSide] = useState(false);
  const [dialog, setDialog] = useState<"chat" | "group" | "add" | "leave" | "">("");
  const [people, setPeople] = useState<Person[]>([]);
  const [picture, setPicture] = useState("house");
  const [text, setText] = useState("");
  const [reply, setReply] = useState<Message | null>(null);
  const [menu, setMenu] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const current = useRef("");
  const shown = useRef<Room | null>(null);
  const drafts = useRef(new Map<string, string>());
  const attempt = useRef({ chat: "", text: "", reply: "", key: "" });
  const stream = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const queue = useRef<ReturnType<typeof refreshQueue> | null>(null);
  // Where the reader is, so that newer or older messages never move what they are reading.
  const place = useRef<"end" | { height: number; top: number } | null>("end");
  current.current = open;
  shown.current = room;

  const failed = useCallback((e: unknown) => setError((e as Error).message), []);
  const named = useCallback((more: Record<string, string>) => setNames(old => ({ ...old, ...more })), []);
  const nameOf = (id: string) => names[id] ?? tr("Abgeschaltetes Konto");

  const loadList = useCallback(async () => {
    const page = await api<{ chats: Row[]; names: Record<string, string> }>("/chats");
    named(page.names); setChats(page.chats);
  }, [named]);

  // The open chat: all of its latest page at first, afterwards only what came after the newest one shown.
  const loadRoom = useCallback(async () => {
    const id = current.current;
    if (!id) return;
    const have = shown.current?.id === id ? shown.current : null;
    const last = have?.messages.at(-1)?.seq;
    try {
      const next = await api<Room>("/chats/" + id + (last ? "?after=" + last : ""));
      if (current.current !== id) return;
      const element = stream.current;
      if (!have || element && element.scrollHeight - element.scrollTop - element.clientHeight < 80) place.current = "end";
      named(next.names);
      setRoom(old => {
        if (!last || old?.id !== id) return next;
        const added = next.messages.filter(message => !old.messages.some(row => row.seq === message.seq));
        return { ...old, ...next, older: old.older, messages: [...old.messages, ...added] };
      });
      setError("");
      if (next.more) queue.current?.request();
    } catch (e) {
      if (current.current !== id) return;
      // Removed from the chat: nothing of it stays on the screen.
      if ((e as { status?: number }).status === 404) {
        setOpen(""); setRoom(null); setSide(false); setDialog(""); setStatus(tr("Du gehörst nicht mehr zu diesem Chat."));
        drafts.current.delete(id);
      } else failed(e);
    }
  }, [named, failed]);

  useEffect(() => {
    const updates = refreshQueue(() => Promise.all([loadList().catch(failed), loadRoom()]).then(() => undefined));
    queue.current = updates;
    updates.request();
    const back = () => { if (document.visibilityState === "visible") updates.request(); };
    document.addEventListener("visibilitychange", back);
    // The event stream says when to read; the slow interval catches an event it may have passed over.
    const stop = liveRefresh(updates.request, 15000, kind => kind.startsWith("chat."), true);
    return () => { stop(); updates.dispose(); queue.current = null; document.removeEventListener("visibilitychange", back); };
  }, [loadList, loadRoom, failed]);

  useLayoutEffect(() => {
    const element = stream.current, at = place.current;
    if (!element || !at || room?.id !== open) return;
    element.scrollTop = at === "end" ? element.scrollHeight : element.scrollHeight - at.height + at.top;
    place.current = null;
  }, [room, open]);

  // An open chat on a visible page is read.
  const newest = room?.id === open ? room.messages.at(-1)?.seq ?? 0 : 0;
  const readTo = room?.members.find(member => member.id === me)?.read ?? 0;
  useEffect(() => {
    if (!open || newest <= readTo) return;
    const mark = () => {
      if (document.visibilityState !== "visible") return;
      void api("/chats/" + open + "/read", { seq: newest }).then(() => queue.current?.request(), () => undefined);
    };
    mark();
    document.addEventListener("visibilitychange", mark);
    return () => document.removeEventListener("visibilitychange", mark);
  }, [open, newest, readTo]);

  function choose(id: string) {
    if (open) drafts.current.set(open, text);
    setText(drafts.current.get(id) ?? "");
    current.current = id; shown.current = null; place.current = "end";
    setOpen(id); setRoom(null); setReply(null); setMenu(""); setSide(false); setDialog(""); setError(""); setStatus("");
    void loadRoom();
  }
  async function older() {
    const element = stream.current, first = room?.messages[0]?.seq;
    if (!room || !first) return;
    try {
      const page = await api<Room>(`/chats/${room.id}?before=${first}`);
      if (current.current !== page.id) return;
      if (element) place.current = { height: element.scrollHeight, top: element.scrollTop };
      named(page.names);
      setRoom(old => old?.id === page.id ? { ...old, older: page.older, messages: [...page.messages, ...old.messages] } : old);
    } catch (e) { failed(e); }
  }
  /** One change of the open chat: send it, then read what the server holds now. */
  async function change(path: string, body?: unknown, method?: string) {
    setBusy(true); setError("");
    try {
      await api("/chats/" + open + path, body, method);
      queue.current?.request();
      return true;
    } catch (e) { failed(e); return false; }
    finally { setBusy(false); }
  }
  async function send(event?: FormEvent) {
    event?.preventDefault();
    const id = open, value = text, quoted = reply?.id ?? "";
    if (!id || !value.trim() || busy) return;
    // The same text again after a failure keeps its key, so a message that did arrive is not stored twice.
    const last = attempt.current;
    if (last.chat !== id || last.text !== value || last.reply !== quoted) attempt.current = { chat: id, text: value, reply: quoted, key: crypto.randomUUID() };
    setBusy(true); setError("");
    try {
      await api(`/chats/${id}/messages`, { text: value, reply_to: quoted || null, key: attempt.current.key });
      attempt.current.key = ""; attempt.current.text = "";
      drafts.current.delete(id);
      if (current.current === id) { setText(""); setReply(null); place.current = "end"; }
      queue.current?.request();
    } catch (e) { failed(e); }
    finally { setBusy(false); field.current?.focus(); }
  }
  async function start(body: unknown) {
    setBusy(true); setError("");
    try {
      const made = await api<{ id: string }>("/chats", body);
      await loadList();
      choose(made.id);
    } catch (e) { failed(e); }
    finally { setBusy(false); }
  }
  async function show(which: "chat" | "group" | "add") {
    setError("");
    try {
      setPeople((await api<{ people: Person[] }>("/chats/people")).people);
      setPicture("house"); setDialog(which);
    } catch (e) { failed(e); }
  }
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const chosen = data.getAll("person"), name = String(data.get("name")).trim();
    if (!name || !chosen.length) { setError(tr("Es braucht einen Namen und mindestens eine Person.")); return; }
    void start({ name, icon: picture, people: chosen });
  }

  /** What happened to a group, said to the reader. */
  function sentence(message: Message, group: string) {
    const mine = message.sender === me, actor = nameOf(message.sender), about = message.about ?? "";
    const other = nameOf(about);
    switch (message.note) {
      case "created": return mine ? say("Du hast die Gruppe „{0}“ erstellt", message.text || group) : say("{0} hat die Gruppe „{1}“ erstellt", actor, message.text || group);
      case "added": return mine ? say("Du hast {0} hinzugefügt", other) : about === me ? say("{0} hat dich hinzugefügt", actor) : say("{0} hat {1} hinzugefügt", actor, other);
      case "removed": return mine ? say("Du hast {0} entfernt", other) : say("{0} hat {1} entfernt", actor, other);
      case "left": return mine ? say("Du hast die Gruppe verlassen") : say("{0} hat die Gruppe verlassen", actor);
      case "renamed": return mine ? say("Du hast die Gruppe in „{0}“ umbenannt", message.text) : say("{0} hat die Gruppe in „{1}“ umbenannt", actor, message.text);
      case "pictured": return mine ? say("Du hast das Gruppenbild geändert") : say("{0} hat das Gruppenbild geändert", actor);
      case "admin": return about === me ? say("Du verwaltest die Gruppe jetzt mit") : say("{0} verwaltet die Gruppe jetzt mit", other);
      default: return "";
    }
  }
  const partner = (members: Member[]) => members.find(member => member.id !== me)?.id ?? "";
  const titleOf = (chat: Row | Room) => chat.kind === "group" ? chat.name : nameOf(partner(chat.members));
  const face = (chat: Row | Room, large?: boolean) => <Face group={chat.kind === "group"} icon={chat.icon} person={partner(chat.members)} name={titleOf(chat)} large={large} />;

  const listed = useMemo(() => (chats ?? []).filter(chat => filter === "all" || chat.kind === "group"), [chats, filter]);
  const view = room?.id === open ? room : null;
  const row = chats?.find(chat => chat.id === open);
  const head = view ?? row;
  const group = head?.kind === "group";
  const members = view?.members ?? [];
  const messages = view?.messages ?? [];
  const absent = people.filter(person => !members.some(member => member.id === person.id));
  const quoteName = (id: string) => id === me ? tr("Du") : nameOf(id);
  function jumpTo(id: string) {
    const element = stream.current?.querySelector<HTMLElement>(`[data-message="${id}"]`);
    element?.scrollIntoView({ block: "center" }); element?.focus();
  }

  return <div className="ch-page" data-open={!!open} data-side={side}>
    <nav className="ch-list" aria-label={tr("Chats")}>
      <div className="ch-listhead">
        <h1 tabIndex={-1}>{tr("Chats")}</h1>
        <button className="secondary" onClick={() => void show("group")}>{tr("Neue Gruppe")}</button>
        <button className="secondary" onClick={() => void show("chat")}>{tr("Neuer Chat")}</button>
      </div>
      <div className="ch-filters" role="group" aria-label={tr("Anzeigen")}>
        <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>{tr("Alle")}</button>
        <button aria-pressed={filter === "groups"} onClick={() => setFilter("groups")}>{tr("Gruppen")}</button>
      </div>
      <p className="ch-status" role="status">{status}</p>
      {error && !open && !dialog && <p className="error ch-status" role="alert">{error}</p>}
      <ul className="ch-rows">
        {listed.map(chat => {
          const last = chat.last;
          return <li key={chat.id}><button aria-current={chat.id === open ? "true" : undefined} onClick={() => choose(chat.id)}>
            {face(chat)}
            <span className="ch-row">
              <span><b>{titleOf(chat)}</b>{last && <small>{stamp(last.created)}</small>}</span>
              <span>
                <small className="ch-preview">
                  {!last ? tr("Noch keine Nachricht") : last.note ? sentence(last, chat.name) : <>
                    {last.sender === me ? <Ticks read={seen(last, chat.members, names, me)} /> : chat.kind === "group" ? nameOf(last.sender) + ": " : ""}
                    {" "}{last.text}</>}
                </small>
                {chat.unread > 0 && <span className="ch-count" aria-label={say("{0} ungelesen", String(chat.unread))}>{chat.unread}</span>}
              </span>
            </span>
          </button></li>;
        })}
      </ul>
      {chats && !listed.length && <p className="ch-empty">{filter === "groups" ? tr("Noch keine Gruppe.") : tr("Noch keine Chats. Schreib jemandem auf diesem Server mit „Neuer Chat“.")}</p>}
    </nav>

    <section className="ch-stage" aria-label={head ? titleOf(head) : tr("Chat")}>
      {!head && <p className="ch-empty">{open ? tr("Wird geladen …") : tr("Wähle links einen Chat.")}</p>}
      {head && <>
        <header className="ch-head">
          <button className="ch-back" aria-label={tr("Zurück zur Chatliste")} onClick={() => { drafts.current.set(open, text); setOpen(""); setRoom(null); setSide(false); }}><ChevronLeft size={20} aria-hidden="true" /></button>
          {face(head)}
          <span className="ch-title">
            <h2>{titleOf(head)}</h2>
            {group && <small>{head.members.map(member => member.id === me ? tr("du") : nameOf(member.id)).join(", ")}</small>}
          </span>
          {group && <button className="secondary ch-panel" aria-expanded={side} aria-controls="ch-side" onClick={() => setSide(!side)}><PanelRight size={18} aria-hidden="true" /><span>{tr("Gruppeninfo")}</span></button>}
        </header>
        <div className="ch-stream" ref={stream} role="log" aria-label={tr("Nachrichten")} tabIndex={0}>
          {view?.older && <button className="secondary ch-older" onClick={() => void older()}>{tr("Ältere Nachrichten laden")}</button>}
          {view && !messages.length && <p className="ch-empty">{tr("Noch keine Nachricht")}</p>}
          {messages.map((message, index) => {
            const previous = messages[index - 1];
            const first = !previous || day(previous.created) !== day(message.created);
            const own = message.sender === me;
            const same = !first && !!previous && !previous.note && !message.note && previous.sender === message.sender;
            const key = message.id ?? String(message.seq);
            return <Fragment key={message.seq}>
              {first && <p className="ch-day">{day(message.created)}</p>}
              {message.note ? <p className="ch-note">{sentence(message, head.name)}</p> :
                <article className={"ch-message" + (own ? " own" : "") + (same ? " same" : "")} data-message={key} tabIndex={-1} aria-label={`${own ? tr("Du") : nameOf(message.sender)}, ${clock(message.created)}`}>
                  <div className="ch-line">
                    <div className="ch-bubble">
                      {!own && group && !same && <span className={"ch-sender p" + tint(message.sender)}>{nameOf(message.sender)}</span>}
                      {message.reply && (message.quote
                        ? <button className={"ch-quote p" + tint(message.quote.sender)} onClick={() => jumpTo(message.reply!)}><b>{quoteName(message.quote.sender)}</b><span>{message.quote.text}</span></button>
                        : <span className="ch-quote"><span>{tr("Nachricht von vor deinem Beitritt")}</span></span>)}
                      <p>{message.text}</p>
                      <span className="ch-meta"><time dateTime={message.created}>{clock(message.created)}</time>{own && <Ticks read={seen(message, members, names, me)} />}</span>
                    </div>
                    <button className="ch-more" aria-label={say("Aktionen: {0}", message.text.slice(0, 60))} aria-expanded={menu === key} onClick={() => setMenu(menu === key ? "" : key)}><MoreHorizontal size={16} aria-hidden="true" /></button>
                  </div>
                  {menu === key && <div className="ch-menu" role="group" aria-label={tr("Aktionen zur Nachricht")}>
                    <button className="secondary" onClick={() => { setReply(message); setMenu(""); field.current?.focus(); }}>{tr("Antworten")}</button>
                  </div>}
                </article>}
            </Fragment>;
          })}
        </div>
        <form className="ch-composer" onSubmit={event => void send(event)}>
          {error && !dialog && <p className="error" role="alert">{error}</p>}
          {reply && <div className="ch-replybar">
            <span className={"ch-quote p" + tint(reply.sender)}><b>{quoteName(reply.sender)}</b><span>{reply.text}</span></span>
            <button type="button" aria-label={tr("Antwort verwerfen")} onClick={() => setReply(null)}><X size={18} aria-hidden="true" /></button>
          </div>}
          <div className="ch-input">
            <textarea ref={field} rows={1} maxLength={8000} aria-label={tr("Nachricht")} placeholder={tr("Nachricht")} value={text}
              onChange={event => setText(event.target.value)}
              onKeyDown={event => {
                // With a keyboard Enter sends and Shift+Enter breaks the line; on a touch screen Enter breaks it.
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && !matchMedia("(pointer: coarse)").matches) { event.preventDefault(); void send(); }
                if (event.key === "Escape") setReply(null);
              }} />
            <button className="primary ch-send" aria-label={tr("Senden")} title={tr("Senden")} disabled={!view || !text.trim() || busy}><SendHorizontal size={20} aria-hidden="true" /></button>
          </div>
        </form>
      </>}
    </section>

    {side && view && group && <aside className="ch-side" id="ch-side" aria-label={tr("Gruppeninfo")}>
      <div className="ch-sidehead"><h2>{tr("Gruppeninfo")}</h2><button aria-label={tr("Nebenansicht schließen")} onClick={() => setSide(false)}><X size={18} aria-hidden="true" /></button></div>
      <div className="ch-sidebody">
        {face(view, true)}
        {view.admin ? <>
          <form key={view.id + view.name} className="ch-rename" onSubmit={event => {
            event.preventDefault();
            const name = String(new FormData(event.currentTarget).get("name")).trim();
            if (name && name !== view.name) void change("", { name }, "PATCH");
          }}>
            <input name="name" maxLength={60} required aria-label={tr("Gruppenname")} defaultValue={view.name} />
            <button className="secondary" disabled={busy}>{tr("Umbenennen")}</button>
          </form>
          <Pictures value={view.icon} pick={icon => { if (icon !== view.icon) void change("", { icon }, "PATCH"); }} />
        </> : <p className="ch-name">{view.name}</p>}
        <h3>{say("{0} Personen", String(members.length))}</h3>
        <ul className="ch-members">
          {members.map(member => <li key={member.id}>
            <Face group={false} person={member.id} name={nameOf(member.id)} />
            <span>{nameOf(member.id)}{member.id === me && ` (${tr("du")})`}{member.admin && <small>{tr("verwaltet")}</small>}</span>
            {view.admin && member.id !== me && <span className="ch-manage">
              {!member.admin && <button className="secondary" disabled={busy} aria-label={say("{0} verwalten lassen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}/admin`, {})}>{tr("Mitverwalten")}</button>}
              <button className="secondary" disabled={busy} aria-label={say("{0} entfernen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}`, undefined, "DELETE")}>{tr("Entfernen")}</button>
            </span>}
          </li>)}
        </ul>
        {view.admin && <button className="secondary" onClick={() => void show("add")}>{tr("Person dazu")}</button>}
        <small>{tr("Wer verwaltet: Name, Bild, Personen dazu und raus, weitere Verwalter. Alle: schreiben und gehen. Wer neu dazukommt, liest ab seinem Beitritt.")}</small>
        <button className="secondary ch-leave" onClick={() => setDialog("leave")}>{tr("Gruppe verlassen")}</button>
      </div>
    </aside>}

    {dialog === "chat" && <Modal title={tr("Neuer Chat")} close={() => setDialog("")}>
      <p className="muted">{tr("Mit einer Person auf diesem Server.")}</p>
      {!people.length && <p className="muted">{tr("Auf diesem Server gibt es noch kein weiteres Konto.")}</p>}
      <ul className="ch-people">{people.map(person => <li key={person.id}><button disabled={busy} onClick={() => void start({ person: person.id })}>
        <Face group={false} person={person.id} name={person.name} /><span>{person.name}</span>
      </button></li>)}</ul>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {dialog === "group" && <Modal title={tr("Neue Gruppe")} close={() => setDialog("")}
      action={<button className="primary" form="ch-new-group" disabled={busy}>{tr("Gruppe anlegen")}</button>}>
      <form id="ch-new-group" onSubmit={create}>
        <label className="ch-field">{tr("Name")}<input name="name" maxLength={60} required placeholder={tr("z. B. Urlaub")} /></label>
        <Pictures value={picture} pick={setPicture} />
        <fieldset><legend>{tr("Personen mit Konto auf diesem Server")}</legend>
          {people.map(person => <label key={person.id} className="ch-check"><input type="checkbox" name="person" value={person.id} />{person.name}</label>)}
        </fieldset>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal>}
    {dialog === "add" && <Modal title={tr("Person dazu")} close={() => setDialog("")}>
      {!absent.length && <p className="muted">{tr("Alle Konten sind schon in der Gruppe.")}</p>}
      <ul className="ch-people">{absent.map(person => <li key={person.id}><button disabled={busy} onClick={async () => { if (await change("/members", { people: [person.id] })) setDialog(""); }}>
        <Face group={false} person={person.id} name={person.name} /><span>{person.name}</span>
      </button></li>)}</ul>
      <p className="muted">{tr("Wer neu dazukommt, liest ab seinem Beitritt.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {dialog === "leave" && view && <Modal title={say("„{0}“ verlassen?", view.name)} close={() => setDialog("")}
      action={<button className="secondary ch-leave" disabled={busy} onClick={async () => {
        const name = view.name;
        if (!await change(`/members/${me}`, undefined, "DELETE")) return;
        current.current = ""; drafts.current.delete(view.id);
        setOpen(""); setRoom(null); setSide(false); setDialog(""); setText(""); setStatus(say("Du hast „{0}“ verlassen.", name));
        void loadList().catch(failed);
      }}>{tr("Verlassen")}</button>}>
      <p>{tr("Du siehst die Gruppe und ihren Verlauf danach nicht mehr.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
  </div>;
}
