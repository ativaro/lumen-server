// Guests of a group (rust/src/chat_guests.rs): somebody without an account who reads from the day of the invitation
// on. Their page (/gast#key), the same view for the members, and the invitation.
import { guestLink } from "./invitation-link";
import { Fragment, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { ChevronDown, Download, FileText, Pin, SendHorizontal, Video } from "lucide-react";
import { api } from "./api";
import { ago, clock, SaidText, tint } from "./chat-face";
import { MESSAGE, overflow } from "./chat-files";
import { bytes } from "./chat-links";
import { Modal } from "./chat-make";
import { Words } from "./chat-words-view";
import { dated, locale, tr } from "./i18n";
import { Loading } from "./loading";
import { later } from "./ui";
import "./chat.css";

const MeetingRoom = later(() => import("./meeting").then(module => ({ default: module.MeetingRoom })));

type Shown = {
  id: string; seq: number; from: string; guest?: boolean; own?: boolean; lumen?: boolean; text: string; created: string;
  edited?: boolean; forwarded?: boolean; file?: { name: string; size: number }; quote?: { from: string; text: string; file?: string };
  /** The words of a voice message. */
  said?: string;
};
/** What a guest sees, and no more: the answer of the one server function behind their page and behind "So sieht … es". */
type Pinned = { id: string; from: string; lumen?: boolean; text: string; file?: string };
type View = { name: string; by: string; you: string; meeting: boolean; script: boolean; recording?: boolean; messages: Shown[]; pins?: Pinned[] };
export type ChatGuest = { id: string; name: string; key?: string; main_address?: string };

const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");

function day(value: string) {
  const days = ago(value);
  return days === 0 ? tr("Heute") : days === 1 ? tr("Gestern") : new Date(value).toLocaleDateString(locale(), { weekday: "long", day: "numeric", month: "long" });
}

/** What is pinned, as far as this guest reads it: seen, never changed. A tap goes to the message where it is loaded. */
function Pins({ view }: { view: View }) {
  const pins = view.pins;
  if (!pins?.length) return null;
  return <details className="ch-pins">
    <summary>
      <Pin size={16} aria-hidden="true" />
      <span><b>{tr("Angeheftet")}</b> {pins[0].text || pins[0].file}</span>
      {pins.length > 1 && <small>{pins.length}</small>}
      <ChevronDown size={16} aria-hidden="true" />
    </summary>
    <ul>{pins.map(pin => <li key={pin.id}>
      <button type="button" className="ch-pin" onClick={event => {
        const list = event.currentTarget.closest("details")!, found = list.parentElement!.querySelector(`[data-id="${pin.id}"]`);
        if (found) { list.open = false; found.scrollIntoView({ block: "center" }); }
      }}><b>{pin.lumen ? "Lumen" : pin.from}</b><span>{pin.text || pin.file}</span></button>
    </li>)}</ul>
  </details>;
}

/** The messages as the guest has them. Without `take` (a member looking) a file is only named. */
function Lines({ view, take }: { view: View; take?: (message: Shown) => void }) {
  return <>
    {!view.messages.length && <p className="ch-empty">{tr("Noch keine Nachricht")}</p>}
    {view.messages.map((message, index) => {
      const previous = view.messages[index - 1];
      const first = !previous || day(previous.created) !== day(message.created);
      const same = !first && previous.from === message.from && !previous.lumen === !message.lumen;
      const file = message.file && <>{take ? <Download size={18} aria-hidden="true" /> : <FileText size={18} aria-hidden="true" />}
        <span><b>{message.file.name}</b><small>{bytes(message.file.size)}</small></span></>;
      return <Fragment key={message.id}>
        {first && <p className="ch-day">{day(message.created)}</p>}
        <article data-id={message.id} className={"ch-message" + (message.own ? " own" : "") + (same ? " same" : "") + (message.lumen ? " lumen" : "")}
          aria-label={`${message.lumen ? "Lumen" : message.own ? tr("Du") : message.from}, ${clock(message.created)}`}>
          <div className="ch-line"><div className="ch-bubble">
            {message.lumen ? <span className="ch-sender ch-by">Lumen<small>{say("auf Bitte von {0}", message.from)}</small></span>
              : !message.own && !same && <span className={"ch-sender p" + tint(message.from)}>{message.from}{message.guest && ` · ${tr("Gast")}`}</span>}
            {message.forwarded && <span className="ch-forwarded">{tr("Weitergeleitet")}</span>}
            {message.quote && <span className={"ch-quote p" + tint(message.quote.from)}><b>{message.quote.from}</b><span>{message.quote.text || message.quote.file}</span></span>}
            {message.text && <Words text={message.text} />}
            {file && (take ? <button type="button" className="ch-file" onClick={() => take(message)}>{file}</button> : <span className="ch-file">{file}</span>)}
            {message.said !== undefined && <SaidText text={message.said} />}
            <span className="ch-meta">{message.edited && <span>{tr("bearbeitet")}</span>}<time dateTime={message.created}>{clock(message.created)}</time></span>
          </div></div>
        </article>
      </Fragment>;
    })}
  </>;
}

/** The page of a guest: this one chat, no account. It asks again every few seconds. */
export function GuestChat({ guestKey }: { guestKey: string }) {
  const [view, setView] = useState<View>();
  const [dead, setDead] = useState(false);
  const [error, setError] = useState("");
  // What a guest is writing stays over a reload of this tab: nothing else keeps it. The key's first part names the guest.
  const draft = "lumen-guest-draft:" + guestKey.split(".")[0];
  const [text, setText] = useState(() => { try { return sessionStorage.getItem(draft) ?? ""; } catch { return ""; } });
  useEffect(() => { try { sessionStorage.setItem(draft, text); } catch { /* no storage: the words stay in the page only */ } }, [draft, text]);
  const [busy, setBusy] = useState(false);
  const [meeting, setMeeting] = useState(false);
  const pending = useRef<{ text: string; id: string }>(undefined);
  const stream = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  // A read that works again takes back only what a failed read said, never why sending did not work.
  const unread = useRef("");
  const load = useCallback(() => api<View>("/guest/chat", { key: guestKey }).then(next => { setView(next); setDead(false); setError(old => old === unread.current ? "" : old); }, e => {
    const status = (e as { status?: number }).status;
    if (status === 404) setDead(true); else if (status !== 429) setError(unread.current = (e as Error).message);
  }), [guestKey]);
  useEffect(() => {
    void load();
    const timer = setInterval(() => { if (!document.hidden) void load(); }, 5000);
    return () => clearInterval(timer);
  }, [load]);
  const newest = view?.messages.at(-1)?.seq;
  useLayoutEffect(() => { const list = stream.current; if (list && atEnd.current) list.scrollTop = list.scrollHeight; }, [newest, meeting]);
  // The input grows under the messages: whoever is at their end stays there.
  useEffect(() => {
    const list = stream.current;
    if (!list) return;
    const watch = new ResizeObserver(() => { if (atEnd.current) list.scrollTop = list.scrollHeight; });
    watch.observe(list);
    return () => watch.disconnect();
  }, [!!view, dead, meeting]);

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const words = text.trim();
    if (!words || busy) return;
    // The same words once more after a failure are the same message.
    if (pending.current?.text !== words) pending.current = { text: words, id: crypto.randomUUID() };
    setBusy(true); setError("");
    try {
      await api("/guest/chat/send", { key: guestKey, ...pending.current });
      pending.current = undefined; setText(""); atEnd.current = true;
      await load();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  // the whole file in memory before it is saved; a streamed download once large files matter to guests.
  async function take(message: Shown) {
    setError("");
    try {
      const response = await fetch("/api/guest/chat/file", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: guestKey, message: message.id }) });
      if (!response.ok) throw new Error(tr(response.status === 429 ? "Gerade werden schon mehrere Dateien geladen. Bitte versuche es gleich noch einmal." : "Diese Datei ist nicht mehr verfügbar."));
      const url = URL.createObjectURL(await response.blob()), link = document.createElement("a");
      link.href = url; link.download = message.file!.name; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (e) { setError((e as Error).message); }
  }
  const enterKey = (event: KeyboardEvent) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && !matchMedia("(pointer: coarse)").matches) { event.preventDefault(); void send(); }
  };

  if (dead || !view) return <main className="mt-page"><div className="mt">
    <p className="mt-brand"><img src="/app-icons/web/lumen-mark.svg" alt="" width="30" height="30" />Lumen</p>
    {!dead && !error ? <Loading /> : <div className="mt-after">
      <h1>{dead ? tr("Dieser Link gilt nicht mehr") : error}</h1>
      {dead ? <p className="mt-hint">{tr("Dein Zugang wurde beendet oder lange nicht benutzt. Frag die Person, die dich eingeladen hat, nach einem neuen.")}</p>
        : <div className="mt-actions"><button type="button" className="mt-primary" onClick={() => location.reload()}>{tr("Erneut versuchen")}</button></div>}
    </div>}
  </div></main>;
  if (meeting) return <main className="mt-page"><Suspense fallback={<Loading />}>
    <MeetingRoom title={view.name} scripted={view.script} recorded={view.recording} invite={{ heading: say("Besprechung in „{0}“", view.name), detail: "", name: view.you }}
      enter={() => api("/guest/chat/meeting", { key: guestKey })} back={() => setMeeting(false)} />
  </Suspense></main>;
  return <main className="panorama ch-page ch-guest">
    <header className="ch-head">
      <span className="ch-title"><h2>{view.name}</h2><small>{tr("Du bist als Gast hier, ohne Konto")}</small></span>
      {view.meeting && <button className="primary" onClick={() => setMeeting(true)}><Video size={18} aria-hidden="true" />{tr("Besprechung")}</button>}
    </header>
    <Pins view={view} />
    <div className="ch-stream" ref={stream} role="log" aria-label={tr("Nachrichten")} tabIndex={0}
      onScroll={event => { const list = event.currentTarget; atEnd.current = list.scrollHeight - list.scrollTop - list.clientHeight < 80; }}>
      <Lines view={view} take={message => void take(message)} />
    </div>
    <form className="ch-composer" onSubmit={send}>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="ch-input">
        <textarea rows={1} maxLength={MESSAGE} aria-label={tr("Nachricht")} placeholder={tr("Nachricht")} value={text} onChange={event => setText(event.target.value)} onKeyDown={enterKey}
          onPaste={event => { if (overflow(event.currentTarget, event.clipboardData)) { event.preventDefault(); setError(tr("Der Text ist zu lang für eine Nachricht. Er wurde nicht eingefügt.")); } }} />
        <button className="primary ch-send" aria-label={tr("Senden")} title={tr("Senden")} disabled={busy || !text.trim()}><SendHorizontal size={20} aria-hidden="true" /></button>
      </div>
    </form>
  </main>;
}

/** What one guest has right now, for a member. */
export function GuestSees({ chat, guest, close }: { chat: string; guest: ChatGuest; close: () => void }) {
  const [view, setView] = useState<View>();
  const [error, setError] = useState("");
  useEffect(() => { void api<View>(`/chats/${chat}/guests/${guest.id}/view`).then(setView, e => setError((e as Error).message)); }, [chat, guest.id]);
  return <Modal title={say("So sieht {0} es", guest.name)} done={tr("Schließen")} close={close}>
    {error && <p className="error" role="alert">{error}</p>}
    {!view ? !error && <Loading /> : <><Pins view={view} /><div className="ch-stream ch-seen" tabIndex={0} aria-label={tr("Nachrichten")}><Lines view={view} /></div></>}
  </Modal>;
}

type Preview = { name: string; since: number; today: string; view: View };

/** Three steps: the name, what that guest will see (from the server, by the same function as their page), the link. */
export function InviteGuest({ chat, changed, close }: { chat: string; changed: () => void; close: () => void }) {
  const [name, setName] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [link, setLink] = useState("");
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(step: () => Promise<void>) {
    setBusy(true); setError("");
    try { await step(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const look = () => run(async () => setPreview(await api<Preview>(`/chats/${chat}/guests/preview`, { name })));
  const allow = () => run(async () => {
    try {
      const guest = await api<{ key: string; main_address?: string }>(`/chats/${chat}/guests`, { name: preview!.name, since: preview!.since });
      setLink(guestLink(guest.key, guest.main_address)); changed();
    } catch (e) {
      // A new day since the preview: show it again and let her look before she allows.
      if ((e as { status?: number }).status === 409) setPreview(await api<Preview>(`/chats/${chat}/guests/preview`, { name }));
      throw e;
    }
  });
  const copy = () => navigator.clipboard.writeText(link).then(() => setSaid(tr("Link kopiert.")), () => setSaid(tr("Kopieren ging nicht. Markiere den Link und kopiere ihn.")));
  if (link) return <Modal title={say("{0} ist eingeladen", preview!.name)} done={tr("Fertig")} close={close}
    action={<button type="button" className="primary" onClick={() => void copy()}>{tr("Link kopieren")}</button>}>
    <p>{tr("Der Link gilt ohne Konto. Wer ihn hat, ist dieser Gast. Gib ihn nur der Person selbst.")}</p>
    <input className="ch-link" readOnly value={link} aria-label={tr("Link für den Gast")} onFocus={event => event.currentTarget.select()} />
    <p className="muted" role="status">{said}</p>
  </Modal>;
  if (preview) {
    const files = preview.view.messages.filter(message => message.file).length;
    return <Modal title={tr("Zur Einladung")} close={close}
      action={<button type="button" className="primary" disabled={busy} onClick={() => void allow()}>{tr("Erlauben")}</button>}>
      <h3>{say("Das sieht {0}", preview.name)}</h3>
      <ul className="ch-sees">
        <li>{say("Nachrichten ab heute ({0}): {1}", dated(preview.today), String(preview.view.messages.length))}</li>
        {files > 0 && <li>{say("Dateien: {0}", String(files))}</li>}
        <li className="muted">{tr("Nicht zu sehen: Früheres, andere Chats, Aufgaben, Kalender, Drive")}</li>
      </ul>
      <Pins view={preview.view} />
      <div className="ch-stream ch-seen" tabIndex={0} aria-label={tr("Nachrichten")}><Lines view={preview.view} /></div>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>;
  }
  return <Modal title={tr("Gast dazu")} close={close}
    action={<button className="primary" form="ch-invite" disabled={busy || !name.trim()}>{tr("Weiter")}</button>}>
    <form id="ch-invite" onSubmit={event => { event.preventDefault(); void look(); }}>
      <label className="ch-field">{tr("Name des Gastes")}<input maxLength={60} required autoFocus autoComplete="off" value={name} onChange={event => setName(event.target.value)} /></label>
    </form>
    <p className="muted">{tr("Ohne Konto: Der Gast liest ab heute mit, schreibt Text, öffnet die Dateien ab heute und kann einer laufenden Besprechung beitreten.")}</p>
    {error && <p className="error" role="alert">{error}</p>}
  </Modal>;
}
