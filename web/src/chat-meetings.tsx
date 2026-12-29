// Meetings inside a chat: start, set a time, the bar of what is on, the guest link. The meeting itself (and with it
// LiveKit's library) is loaded only when somebody opens one. Where the server has no meetings, none of this shows.
// At its time a set one turns to "hat begonnen" by itself; the server tells everyone then (chat_meetings.rs). Until then
// its card says who is coming, and everyone but who set it answers there.
import { guestLink } from "./invitation-link";
import { Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { CalendarCheck, CalendarClock, Check, Link2, Mail, Video } from "lucide-react";
import { api } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { calendarInput } from "./calendar-layout";
import { openPage } from "./chat-links";
import type { InboxAccount } from "./inbox-accounts";
import { movedAway } from "./inbox-provider-settings";
import { Modal } from "./chat-make";
import { locale, tr } from "./i18n";
import { liveRefresh } from "./live-refresh";
import { Loading } from "./loading";
import { mayLeaveMeeting } from "./meeting-keys";
import { refreshQueue } from "./refresh-queue";
import { later } from "./ui";
import "./chat-meetings.css";

type Meeting = { id: string; chat: string; title: string; starts: string | null; created: string; by: string; host: boolean; key: string; main_address?: string; script: boolean; recording: boolean; date: { calendar: string; event: string } | null; begins_in?: number | null; ends_in?: number | null; /** The server's word whether a set one is on: its time has come and lasts, or somebody is in it. */ on?: boolean; /** When a set one begins and its time is over, by this page's clock. */ at?: number; until?: number; /** Of a set one: who of the chat is coming, who is not and who has not said. */ answers?: { coming: string[]; not: string[]; open: string[] }; /** Its reminder minute is yet to come: the way leads to its card. */ waits?: boolean };
const MeetingRoom = later(() => import("./meeting").then(module => ({ default: module.MeetingRoom })));
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const when = (value: string) => new Date(value).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
const tomorrow = () => { const at = new Date(); at.setDate(at.getDate() + 1); at.setHours(18, 0, 0, 0); return calendarInput(at.toISOString()); };

/** The Termin of a set meeting in the person's calendar. A window of Lumen Desktop shows its own app only: there it is a link. */
function TermLink({ date }: { date: NonNullable<Meeting["date"]> }) {
  const label = <><CalendarCheck size={14} aria-hidden="true" />{tr("Termin im Kalender")}</>;
  return isDesktopPresentation()
    ? <a className="ch-quiet ch-meeting-date" href={`/?app=inbox&calendar=${date.calendar}&event=${date.event}`} target="_blank" rel="noopener noreferrer">{label}</a>
    : <button type="button" className="ch-quiet ch-meeting-date" onClick={() => openPage("inbox", { kind: "calendar_event", id: date.calendar, task: date.event })}>{label}</button>;
}

/** „Kommt: 3 · Nicht: 1 · Offen: 2“, and opened the names behind each number. */
function Coming({ answers, nameOf }: { answers: NonNullable<Meeting["answers"]>; nameOf: (id: string) => string }) {
  const groups = [["Kommt: {0}", answers.coming], ["Nicht: {0}", answers.not], ["Offen: {0}", answers.open]] as const;
  return <details className="ch-meeting-who">
    <summary>{groups.map(([text, people]) => say(text, String(people.length))).join(" · ")}</summary>
    {groups.map(([text, people]) => people.length > 0 && <p key={text}>{say(text, people.map(nameOf).join(", "))}</p>)}
  </details>;
}

/** What the chat page shows of meetings: header buttons, bars above the messages and the open meeting. */
export function useMeetings(chat: string, title: string, me: string, nameOf: (id: string) => string, entering: () => void, missed: (chat: string, began: string) => void, asking: boolean, reading: (meeting: string) => void) {
  // Undefined until the server has said it: a first read without a connection says nothing.
  const [on, setOn] = useState<boolean>();
  const [hears, setHears] = useState(true);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  // `visit` tells one entrance from the next, so a second call replaces the meeting on screen.
  const [joined, setJoined] = useState<{ visit: number; chat: string; meeting?: string; title: string } | null>(null);
  // The names of the chats she has had open: the meeting keeps that of its own while another chat stands beside it.
  const named = useRef<Record<string, string>>({});
  if (title) named.current[chat] = title;
  const [talk, setTalk] = useState(false);
  const [dialog, setDialog] = useState<"plan" | { failed: string[] } | Meeting | null>(null);
  const [error, setError] = useState(""), [said, setSaid] = useState<{ id: string; text: string }>(), [busy, setBusy] = useState(false);

  // Who may not use this chat (no right "chat") is refused here and so sees no meeting controls.
  const load = useCallback(() => api<{ on: boolean; hears?: boolean; meetings: Meeting[] }>("/meetings").then(page => {
      // As with the ringing (chat-ring.tsx) the server counts the seconds, so this device's clock decides nothing.
      setOn(page.on); setHears(page.hears !== false); setMeetings(page.meetings.map(row => row.begins_in == null ? row : { ...row, at: Date.now() + row.begins_in * 1000, until: Date.now() + row.ends_in! * 1000 }));
    }, (refused: { status?: number }) => { if (refused.status === 403) setOn(false); }), []);
  useEffect(() => { void load(); }, [load]);
  // Meetings travel with the events of their chat; those that come together are read once.
  useEffect(() => {
    if (on === false) return;
    const updates = refreshQueue(load);
    const stop = liveRefresh(updates.request, 60000, kind => kind.startsWith("chat."));
    return () => { stop(); updates.dispose(); };
  }, [on, load]);
  // Nothing arrives when a set one begins or its time is over: the page turns by itself, and asks then whether somebody
  // is still in it. A wait longer than a timer holds is made again.
  const [, turn] = useState(0);
  useEffect(() => {
    const left = Math.min(...meetings.flatMap(row => [row.at ?? 0, row.until ?? 0]).map(time => time - Date.now()).filter(wait => wait > 0));
    if (left === Infinity) return;
    const timer = setTimeout(() => { turn(count => count + 1); void load(); }, Math.min(left, 2 ** 31 - 1));
    return () => clearTimeout(timer);
  });
  const begun = (meeting: Meeting) => meeting.at != null && meeting.at <= Date.now();
  // As `chat_meetings::running` on the server: „Besprechung starten“ leads into such a one, so only „Beitreten“ is offered.
  const live = (meeting: Meeting) => !meeting.starts || (meeting.until! <= Date.now() ? !!meeting.on : begun(meeting));
  useEffect(() => { setError(""); setSaid(undefined); }, [chat]);
  // A meeting covers the whole window: what lies behind it is out of reach of the keyboard too. A dialog is never behind
  // it: it opens in front, like the search (Ctrl+K).
  const inside = !!joined;
  useEffect(() => {
    if (!inside) return;
    const behind: HTMLElement[] = [];
    for (let part = document.querySelector<HTMLElement>(".ch-page"); part?.parentElement && part !== document.body; part = part.parentElement)
      for (const beside of part.parentElement.children as HTMLCollectionOf<HTMLElement>) if (beside !== part && !beside.inert && beside.tagName !== "DIALOG") { beside.inert = true; behind.push(beside); }
    return () => { for (const part of behind) part.inert = false; };
  }, [inside]);

  const here = meetings.filter(row => row.chat === chat);
  const running = here.some(live);

  // The mail account a new draft of hers starts from, as in the Inbox; without one (`null`: none connected, or this window
  // has no Inbox) she copies the invitation instead. Read before she asks for it: a copy needs her tap.
  const [account, setAccount] = useState<InboxAccount | null>();
  const invites = on && here.some(row => row.starts);
  // A read that failed is made again with the next load of the meetings; a refusal (a window without an Inbox) stands.
  const unread = useRef(false), [again, setAgain] = useState(0);
  useEffect(() => { if (unread.current) { unread.current = false; setAgain(count => count + 1); } }, [meetings]);
  useEffect(() => {
    if (!invites) return;
    let gone = false;
    void Promise.all([api<InboxAccount[]>("/inbox/accounts"), api<{ default_account?: string }>("/inbox/preferences").catch(() => null)]).then(([rows, preferred]) => {
      const usable = rows.filter(row => !movedAway(row));
      if (!gone) setAccount(usable.find(row => row.id === preferred?.default_account) ?? usable[0] ?? null);
    }, (refused: { status?: number }) => { if (!gone) { setAccount(null); unread.current = refused.status !== 403; } });
    return () => { gone = true; };
  }, [invites, chat, again]);

  async function act(work: () => Promise<string[] | void>) {
    setBusy(true); setError("");
    try {
      const failed = await work();
      setDialog(failed?.length ? { failed } : null);
      await load();
    }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  // The same meeting sent again (a lost answer, a second click) is one: the Server knows it by its key.
  const asked = useRef<{ what: string; key: string }>(undefined);
  function plan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const meeting = { title: String(data.get("title")), starts: new Date(String(data.get("starts"))).toISOString() };
    const what = JSON.stringify([chat, meeting]);
    if (asked.current?.what !== what) asked.current = { what, key: crypto.randomUUID() };
    const { key } = asked.current;
    void act(async () => {
      const result = await api<{ calendar_failed?: string[] }>(`/chats/${chat}/meetings`, { ...meeting, key });
      asked.current = undefined;
      return result.calendar_failed;
    });
  }
  async function copy(meeting: Meeting) {
    setError("");
    try { await navigator.clipboard.writeText(guestLink(meeting.key, meeting.main_address)); setSaid({ id: meeting.id, text: tr("Gastlink kopiert. Wer ihn hat, kommt ohne Konto in diese Besprechung.") }); }
    catch { setError(say("Kopieren ging nicht. Der Gastlink: {0}", guestLink(meeting.key, meeting.main_address))); }
  }
  // A draft in the Inbox, hers to address and to send; asked again with the same words it is the same draft.
  const drafted = useRef<{ what: string; id: string }>(undefined);
  async function invite(meeting: Meeting) {
    const subject = say("Einladung: {0}", meeting.title || tr("Besprechung"));
    const at = new Date(meeting.starts!).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
    const body = `${subject}\n\n${say("Wann: {0}", at)}\n${say("Teilnehmen, ohne Konto: {0}", guestLink(meeting.key, meeting.main_address))}\n`;
    setError(""); setSaid(undefined);
    if (!account) {
      try { await navigator.clipboard.writeText(body); setSaid({ id: meeting.id, text: tr("Einladung kopiert.") }); }
      catch { setError(say("Kopieren ging nicht. Die Einladung: {0}", body)); }
      return;
    }
    setBusy(true);
    try {
      // As under any new mail of hers: her signature, and of an account with several senders the usual one.
      const { signed } = await import("./inbox-composer");
      const draft = { account_id: account.id, subject, body: signed(body, account.preferences.signature ?? ""), from_address: account.preferences.bridge?.default };
      const what = JSON.stringify(draft);
      if (drafted.current?.what !== what) drafted.current = { what, id: crypto.randomUUID() };
      const { id } = drafted.current;
      await api("/inbox/drafts", { id, ...draft });
      drafted.current = undefined;
      openPage("inbox", { kind: "inbox_draft", id });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  /** The entrance of a meeting of `of`; without one, of a meeting that is yet to be started. */
  const enter = (of: string, meeting?: string, title = "") => { entering(); setTalk(false); setJoined({ visit: Date.now(), chat: of, meeting, title }); };
  const open = (meeting?: Meeting) => enter(chat, meeting?.id, meeting?.title);
  /** From a Mitteilung: `show` opens its chat, and the entrance follows while that meeting is on or about to begin. Before
   *  the reminder minute of a set one the chat with its card is all.
   *  After it (a missed call) the chat alone, where its note stands, and no entrance nobody can pass. The meeting on
   *  screen stays as it is; another one she is in she leaves only after being asked, and declined, the chat beside it
   *  stays too. */
  const arrive = (of: string, meeting: string, show: () => void) => {
    if (!joined) show();
    const beside = () => { if (joined) show(); };
    void api<{ meetings: Meeting[] }>("/meetings").then(page => {
      const found = page.meetings.find(row => row.id === meeting);
      if (joined?.meeting === meeting || !found || found.waits) return beside();
      if (!mayLeaveMeeting()) return;
      beside(); enter(of, meeting);
    }, beside);
  };

  // The time goes back as it was read: moved meanwhile, the server refuses, and the card shows the new one.
  function answer(meeting: Meeting, coming: boolean) {
    setSaid(undefined);
    void act(async () => {
      const result = await api<{ calendar_failed?: boolean }>(`/meetings/${meeting.id}/answer`, { coming, starts: meeting.starts })
        .catch(async refused => { await load(); throw refused; });
      if (result.calendar_failed) setSaid({ id: meeting.id, text: tr("Deine Antwort gilt. Der Kalendereintrag hat nicht geklappt.") });
    });
  }

  const scheduling = () => { setError(""); setDialog("plan"); };
  // A narrow header keeps only the call; planning is in the chat's info too.
  const schedule = on && <button type="button" className="secondary ch-meet-head" onClick={scheduling}><CalendarClock size={18} aria-hidden="true" />{tr("Besprechung ansetzen")}</button>;
  const head = on && <>
    <button className="secondary ch-panel ch-meet-head ch-wide" aria-label={tr("Besprechung ansetzen")} title={tr("Besprechung ansetzen")} onClick={scheduling}><CalendarClock size={18} aria-hidden="true" /><span>{tr("Ansetzen")}</span></button>
    {!running && <button className="primary ch-panel ch-meet-head" aria-label={tr("Besprechung starten")} title={tr("Besprechung starten")} onClick={() => open()}><Video size={18} aria-hidden="true" /><span>{tr("Besprechung starten")}</span></button>}
  </>;

  const bars = on && <>
    {here.map(meeting => <div key={meeting.id} className={"ch-meeting" + (meeting.starts && !begun(meeting) ? " set" : "")}>
      {meeting.starts ? <CalendarClock size={20} aria-hidden="true" /> : <Video size={20} aria-hidden="true" />}
      <span>
        <b>{meeting.starts ? meeting.title || tr("Besprechung") : tr("Besprechung läuft")}</b>
        {" · "}{meeting.starts ? when(meeting.starts) : meeting.by === me ? tr("von dir gestartet") : say("von {0} gestartet", nameOf(meeting.by))}
        {begun(meeting) && <>{" · "}<strong className="ch-live" role="status">{tr("hat begonnen")}</strong></>}
        {meeting.date && <TermLink date={meeting.date} />}
        {meeting.answers && <Coming answers={meeting.answers} nameOf={nameOf} />}
        {said?.id === meeting.id && <small role="status">{said.text}</small>}
      </span>
      {meeting.answers && !begun(meeting) && meeting.by !== me && <span className="ch-meeting-answer" role="group" aria-label={tr("Deine Antwort")}>
        {([["coming", "Ich komme"], ["not", "Ich komme nicht"]] as const).map(([side, label]) => {
          const mine = meeting.answers![side].includes(me);
          return <button key={side} type="button" className="secondary" aria-pressed={mine} disabled={busy} onClick={() => answer(meeting, side === "coming")}>
            {mine && <Check size={16} aria-hidden="true" />}{tr(label)}
          </button>;
        })}
      </span>}
      {meeting.script && <button className="secondary" onClick={() => reading(meeting.id)}>{tr("Mitschrift lesen")}</button>}
      <button className="secondary" onClick={() => void copy(meeting)}><Link2 size={18} aria-hidden="true" />{tr("Gastlink kopieren")}</button>
      {meeting.starts && account !== undefined && <button className="secondary" disabled={busy} onClick={() => void invite(meeting)}><Mail size={18} aria-hidden="true" />{account ? tr("Per Mail einladen") : tr("Einladung kopieren")}</button>}
      {meeting.starts && meeting.host && <button className="ch-quiet" onClick={() => { setError(""); setDialog(meeting); }}>{tr("Absagen")}</button>}
      <button className={live(meeting) ? "primary" : "secondary"} onClick={() => open(meeting)}>{tr("Beitreten")}</button>
    </div>)}
    {error && !dialog && <p className="error ch-meeting-error" role="alert">{error}</p>}
  </>;

  const current = joined?.meeting ? meetings.find(row => row.id === joined.meeting) : undefined;
  const began = current?.starts ?? current?.created ?? "";
  const room = <>
    {dialog === "plan" ? <Modal title={tr("Besprechung ansetzen")} close={() => setDialog(null)}
      action={<button className="primary" form="ch-plan" disabled={busy}>{tr("Ansetzen")}</button>}>
      <form id="ch-plan" onSubmit={plan}>
        <label className="ch-field">{tr("Titel (wenn du magst)")}<input name="title" maxLength={120} /></label>
        <label className="ch-field">{tr("Beginn")}<input name="starts" type="datetime-local" required defaultValue={tomorrow()} /></label>
        <p className="muted">{tr("Die Einladung erscheint im Chat. Falls ein Kalendereintrag fehlt, erfährst du es hier. Den Gastlink kannst du kopieren, sobald die Besprechung angesetzt ist.")}</p>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal> : dialog && "failed" in dialog ? <Modal title={tr("Besprechung angesetzt")} done={tr("Schließen")} close={() => setDialog(null)}>
      <p role="status">{say("Die Einladung ist im Chat angekommen. Bei {0} hat der Kalendereintrag nicht geklappt.", new Intl.ListFormat(locale()).format(dialog.failed))}</p>
    </Modal> : dialog && <Modal title={tr("Besprechung absagen?")} close={() => setDialog(null)}
      action={<button className="secondary ch-leave" disabled={busy} onClick={() => void act(() => api<void>(`/meetings/${dialog.id}/end`, {}))}>{tr("Absagen")}</button>}>
      <p>{tr("Sie verschwindet für alle, auch der Termin im Kalender, und ihr Gastlink gilt nicht mehr.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {joined && <Suspense fallback={<div className="ch-meet-loading"><Loading /></div>}>
      <MeetingRoom key={joined.visit} title={current?.title || joined.title || named.current[joined.chat] || ""} back={() => { setJoined(null); setTalk(false); void load(); }} talk={talk && !asking}
        setTalk={next => { entering(); setTalk(next); }} missed={() => missed(joined.chat, began)}
        link={current && guestLink(current.key, current.main_address)} changed={() => void load()} scripted={current?.script} recorded={current?.recording} hears={hears}
        enter={async () => {
          // Starting now creates the meeting only here: leaving the entrance leaves nothing behind.
          const id = joined.meeting ?? (await api<{ id: string }>(`/chats/${joined.chat}/meetings`, {})).id;
          const entry = await api<{ url: string; token: string; meeting: string; ticket: string; script: boolean; host: boolean }>(`/meetings/${id}/join`, {});
          setJoined({ ...joined, meeting: id });
          void load();
          return { ...entry, id };
        }} />
    </Suspense>}
  </>;

  // Lumen's column stands beside the meeting while it is open; closed, she is where she was before.
  /** The chat beside the meeting, with its input: there goes what she takes over from Lumen's column. */
  const talking = () => { entering(); setTalk(true); };
  return { head, schedule, bars, room, arrive, talking, mode: joined ? talk || asking ? "talk" : "on" : undefined, running: (id: string) => meetings.some(row => row.chat === id && live(row)),
    /** Since when the meeting of this chat she is in has run, while its transcript is written. */
    written: joined?.chat === chat && current?.script ? began : undefined };
}
