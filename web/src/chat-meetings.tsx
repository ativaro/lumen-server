// Meetings inside a chat: start, set a time, the bar of what is on, the guest link. The meeting itself (and with it
// LiveKit's library) is loaded only when somebody opens one. Where the server has no meetings, none of this shows.
import { lazy, Suspense, useCallback, useEffect, useState, type FormEvent } from "react";
import { CalendarClock, Link2, Video } from "lucide-react";
import { api } from "./api";
import { calendarInput } from "./calendar-layout";
import { Modal } from "./chat-make";
import { locale, tr } from "./i18n";
import { liveRefresh } from "./live-refresh";
import { Loading } from "./loading";
import { refreshQueue } from "./refresh-queue";
import "./chat-meetings.css";

type Meeting = { id: string; chat: string; title: string; starts: string | null; by: string; host: boolean; key: string };
const MeetingRoom = lazy(() => import("./meeting").then(module => ({ default: module.MeetingRoom })));
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const guestLink = (key: string) => `${location.origin}/gast#${key}`;
const when = (value: string) => new Date(value).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
const tomorrow = () => { const at = new Date(); at.setDate(at.getDate() + 1); at.setHours(18, 0, 0, 0); return calendarInput(at.toISOString()); };

/** What the chat page shows of meetings: header buttons, bars above the messages and the open meeting. */
export function useMeetings(chat: string, title: string, me: string, nameOf: (id: string) => string, entering: () => void) {
  const [on, setOn] = useState(false);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [joined, setJoined] = useState<{ chat: string; meeting?: string; title: string } | null>(null);
  const [talk, setTalk] = useState(false);
  const [dialog, setDialog] = useState<"plan" | Meeting | null>(null);
  const [error, setError] = useState(""), [said, setSaid] = useState(""), [busy, setBusy] = useState(false);

  const load = useCallback(() => api<{ on: boolean; meetings: Meeting[] }>("/meetings").then(page => { setOn(page.on); setMeetings(page.meetings); }, () => undefined), []);
  useEffect(() => { void load(); }, [load]);
  // Meetings travel with the events of their chat; those that come together are read once.
  useEffect(() => {
    if (!on) return;
    const updates = refreshQueue(load);
    const stop = liveRefresh(updates.request, 60000, kind => kind.startsWith("chat."));
    return () => { stop(); updates.dispose(); };
  }, [on, load]);
  useEffect(() => { setError(""); setSaid(""); }, [chat]);
  // A meeting covers the whole window: what lies behind it is out of reach of the keyboard too.
  const inside = !!joined;
  useEffect(() => {
    if (!inside) return;
    const behind: HTMLElement[] = [];
    for (let part = document.querySelector<HTMLElement>(".ch-page"); part?.parentElement && part !== document.body; part = part.parentElement)
      for (const beside of part.parentElement.children as HTMLCollectionOf<HTMLElement>) if (beside !== part && !beside.inert) { beside.inert = true; behind.push(beside); }
    return () => { for (const part of behind) part.inert = false; };
  }, [inside]);

  const here = meetings.filter(row => row.chat === chat);
  const running = here.find(row => !row.starts);

  async function act(work: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await work(); setDialog(null); await load(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  function plan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void act(() => api(`/chats/${chat}/meetings`, { title: String(data.get("title")), starts: new Date(String(data.get("starts"))).toISOString() }));
  }
  async function copy(meeting: Meeting) {
    setError("");
    try { await navigator.clipboard.writeText(guestLink(meeting.key)); setSaid(meeting.id); }
    catch { setError(say("Kopieren ging nicht. Der Gastlink: {0}", guestLink(meeting.key))); }
  }
  const open = (meeting?: Meeting) => { entering(); setTalk(false); setJoined({ chat, meeting: meeting?.id, title: meeting?.title || title }); };

  const head = on && <>
    <button className="secondary ch-panel ch-meet-head" aria-label={tr("Besprechung ansetzen")} onClick={() => { setError(""); setDialog("plan"); }}><CalendarClock size={18} aria-hidden="true" /><span>{tr("Ansetzen")}</span></button>
    {!running && <button className="primary ch-panel ch-meet-head" aria-label={tr("Besprechung starten")} onClick={() => open()}><Video size={18} aria-hidden="true" /><span>{tr("Besprechung starten")}</span></button>}
  </>;

  const bars = on && <>
    {here.map(meeting => <div key={meeting.id} className={"ch-meeting" + (meeting.starts ? " set" : "")}>
      {meeting.starts ? <CalendarClock size={20} aria-hidden="true" /> : <Video size={20} aria-hidden="true" />}
      <span>
        <b>{meeting.starts ? meeting.title || tr("Besprechung") : tr("Besprechung läuft")}</b>
        {" · "}{meeting.starts ? when(meeting.starts) : meeting.by === me ? tr("von dir gestartet") : say("von {0} gestartet", nameOf(meeting.by))}
        {said === meeting.id && <small role="status">{tr("Gastlink kopiert. Wer ihn hat, kommt ohne Konto in diese Besprechung.")}</small>}
      </span>
      <button className="secondary" onClick={() => void copy(meeting)}><Link2 size={18} aria-hidden="true" />{tr("Gastlink kopieren")}</button>
      {meeting.starts && meeting.host && <button className="ch-quiet" onClick={() => { setError(""); setDialog(meeting); }}>{tr("Absagen")}</button>}
      <button className={meeting.starts ? "secondary" : "primary"} onClick={() => open(meeting)}>{tr("Beitreten")}</button>
    </div>)}
    {error && !dialog && <p className="error ch-meeting-error" role="alert">{error}</p>}
  </>;

  const current = joined?.meeting ? meetings.find(row => row.id === joined.meeting) : undefined;
  const room = <>
    {dialog === "plan" && <Modal title={tr("Besprechung ansetzen")} close={() => setDialog(null)}
      action={<button className="primary" form="ch-plan" disabled={busy}>{tr("Ansetzen")}</button>}>
      <form id="ch-plan" onSubmit={plan}>
        <label className="ch-field">{tr("Titel (wenn du magst)")}<input name="title" maxLength={120} /></label>
        <label className="ch-field">{tr("Beginn")}<input name="starts" type="datetime-local" required defaultValue={tomorrow()} /></label>
        <p className="muted">{tr("Alle im Chat bekommen eine Mitteilung. Den Gastlink kannst du kopieren, sobald die Besprechung angesetzt ist.")}</p>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal>}
    {dialog && dialog !== "plan" && <Modal title={tr("Besprechung absagen?")} close={() => setDialog(null)}
      action={<button className="secondary ch-leave" disabled={busy} onClick={() => void act(() => api(`/meetings/${dialog.id}/end`, {}))}>{tr("Absagen")}</button>}>
      <p>{tr("Sie verschwindet für alle, und ihr Gastlink gilt nicht mehr.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {joined && <Suspense fallback={<div className="ch-meet-loading"><Loading /></div>}>
      <MeetingRoom title={joined.title} back={() => { setJoined(null); setTalk(false); void load(); }} talk={talk} setTalk={setTalk}
        link={current && guestLink(current.key)} changed={() => void load()}
        enter={async () => {
          // Starting now creates the meeting only here: leaving the entrance leaves nothing behind.
          const id = joined.meeting ?? (await api<{ id: string }>(`/chats/${joined.chat}/meetings`, {})).id;
          const entry = await api<{ url: string; token: string; host: boolean }>(`/meetings/${id}/join`, {});
          setJoined({ ...joined, meeting: id });
          void load();
          return { ...entry, id };
        }} />
    </Suspense>}
  </>;

  return { head, bars, room, mode: joined ? talk ? "talk" : "on" : undefined, running: (id: string) => meetings.some(row => row.chat === id && !row.starts) };
}
