// Meetings inside a chat: start, set a time, the bar of what is on, the guest link. The meeting itself (and with it
// LiveKit's library) is loaded only when somebody opens one. Where the server has no meetings, none of this shows.
// At its time a set one turns to "hat begonnen" by itself; the server tells everyone then (chat_meetings.rs). Until then
// its card says who is coming, and everyone but who set it answers there.
import { guestLink } from "./invitation-link";
import { Suspense, useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { CalendarCheck, CalendarClock, Check, Link2, Mail, Phone, Video } from "lucide-react";
import { api } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { calendarInput } from "./calendar-layout";
import { CalendarRecurrence, emptyRecurrence, type Recurrence } from "./calendar-recurrence";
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

type Meeting = { id: string; chat: string; title: string; starts: string | null; created: string; by: string; host: boolean; key: string; main_address?: string; script: boolean; recording: boolean; date: { calendar: string; event: string } | null; begins_in?: number | null; ends_in?: number | null; /** The server's word whether a set one is on: its time has come and lasts, or somebody is in it. */ on?: boolean; /** When a set one begins and its time is over, by this page's clock. */ at?: number; until?: number; /** Of a set one: who of the chat is coming, who is not and who has not said. */ answers?: { coming: string[]; not: string[]; open: string[] }; /** Its reminder minute is yet to come: the way leads to its card. */ waits?: boolean; /** Of a repeating one, which stands once, with the time that counts: its series, how often, the rule and the zone it is kept in. */ series?: string | null; repeat?: string | null; recurrence?: Recurrence | null; zone?: string | null; /** Of her own call to one person: whom, what they said and how long it still rings, `until` by this page's clock. */ call?: { name: string | null; answered: boolean | null; seconds: number; until: number } | null; /** Of a call to her that still rings (chat-ring.tsx). */ ring?: { group?: string } | null };
const MeetingRoom = later(() => import("./meeting").then(module => ({ default: module.MeetingRoom })));
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const when = (value: string) => new Date(value).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" });
const each: Record<string, [string, string]> = { daily: ["täglich", "alle {0} Tage"], weekly: ["wöchentlich", "alle {0} Wochen"], monthly: ["monatlich", "alle {0} Monate"], yearly: ["jährlich", "alle {0} Jahre"] };
/** „wöchentlich: Mo, Mi, 10 Mal“, „alle 2 Wochen“: how often a repeating meeting is, on which days and where it ends,
 *  as Lumen's card says it (`repeated` in chat_tool.rs). */
function cadence(repeat: string, { interval, weekdays, count, until }: Recurrence) {
  const often = interval === 1 ? tr(each[repeat][0]) : say(each[repeat][1], String(interval));
  const days = weekdays.map(day => tr(["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"][day])).join(", ");
  return [days ? `${often}: ${days}` : often, count && say("{0} Mal", String(count)), until && tr(`bis ${until.split("-").reverse().join(".")}`)].filter(Boolean).join(", ");
}
/** The day in the zone of a series, as a date field takes it. */
const dayIn = (value: string, zone: string) => new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(value));
/** The first time of the rule from what was entered, as the server takes it: only chosen weekdays move it, to one of the
 *  entry's week at or after it, else to the first of the week `interval` later. */
function firstTime(entered: string, repeat: string, rule: Recurrence) {
  const at = new Date(entered), days = rule.weekdays;
  if (repeat !== "weekly" || !days.length || Number.isNaN(at.getTime())) return at;
  const own = (at.getDay() + 6) % 7;
  at.setDate(at.getDate() + (days.find(day => day >= own) ?? days[0] + 7 * rule.interval) - own);
  return at;
}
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
export function useMeetings(chat: string, title: string, me: string, nameOf: (id: string) => string, entering: () => void, missed: (chat: string, began: string) => void, asking: boolean, reading: (meeting: string) => void, /** The chat of two, where a meeting that begins at once is a call. */ isDirect: (id: string) => boolean) {
  const direct = isDirect(chat);
  // Undefined until the server has said it: a first read without a connection says nothing.
  const [on, setOn] = useState<boolean>();
  const [hears, setHears] = useState(true);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  // `visit` tells one entrance from the next, so a second call replaces the meeting on screen.
  const [joined, setJoined] = useState<{ visit: number; chat: string; meeting?: string; title: string; now?: boolean; calling?: boolean } | null>(null);
  // The names of the chats she has had open: the meeting keeps that of its own while another chat stands beside it.
  const named = useRef<Record<string, string>>({});
  if (title) named.current[chat] = title;
  const [talk, setTalk] = useState(false);
  const [dialog, setDialog] = useState<"plan" | { failed: string[] } | Meeting | null>(null);
  const [planned, setPlanned] = useState({ starts: "", repeat: "none", recurrence: emptyRecurrence() });
  // What „Absagen“ of a repeating meeting takes: one time, the card's own at first, or all still to come.
  const [off, setOff] = useState({ scope: "once", day: "" });
  const [error, setError] = useState(""), [said, setSaid] = useState<{ id: string; text: string }>(), [busy, setBusy] = useState(false);

  // Who may not use this chat (no right "chat") is refused here and so sees no meeting controls.
  const load = useCallback(() => api<{ on: boolean; hears?: boolean; meetings: Meeting[] }>("/meetings").then(page => {
      // As with the ringing (chat-ring.tsx) the server counts the seconds, so this device's clock decides nothing.
      setOn(page.on); setHears(page.hears !== false); setMeetings(page.meetings.map(row => ({ ...row, ...row.call && { call: { ...row.call, until: Date.now() + row.call.seconds * 1000 } }, ...row.begins_in != null && { at: Date.now() + row.begins_in * 1000, until: Date.now() + row.ends_in! * 1000 } })));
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
  // it: it opens in front, like the search (Ctrl+K), and so does the card of a call (`.ring`).
  const inside = !!joined;
  useEffect(() => {
    if (!inside) return;
    const behind: HTMLElement[] = [];
    for (let part = document.querySelector<HTMLElement>(".ch-page"); part?.parentElement && part !== document.body; part = part.parentElement)
      for (const beside of part.parentElement.children as HTMLCollectionOf<HTMLElement>) if (beside !== part && !beside.inert && beside.tagName !== "DIALOG" && !beside.classList.contains("ring")) { beside.inert = true; behind.push(beside); }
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
    const { repeat, recurrence } = planned;
    const meeting = { title: String(data.get("title")), starts: new Date(planned.starts).toISOString(),
      ...repeat !== "none" && { repeat, recurrence, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone } };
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
    try { await navigator.clipboard.writeText(guestLink(meeting.key, meeting.main_address)); setSaid({ id: meeting.id, text: tr(meeting.repeat ? "Gastlink kopiert. Wer ihn hat, kommt ohne Konto zu jedem Mal, bis der Link erneuert wird." : "Gastlink kopiert. Wer ihn hat, kommt ohne Konto in diese Besprechung.") }); }
    catch { setError(say("Kopieren ging nicht. Der Gastlink: {0}", guestLink(meeting.key, meeting.main_address))); }
  }
  // A draft in the Inbox, hers to address and to send; asked again with the same words it is the same draft.
  const drafted = useRef<{ what: string; id: string }>(undefined);
  async function invite(meeting: Meeting) {
    const subject = say("Einladung: {0}", meeting.title || tr("Besprechung"));
    const at = new Date(meeting.starts!).toLocaleString(locale(), { weekday: "long", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
    const often = meeting.repeat ? `, ${cadence(meeting.repeat, meeting.recurrence!)}` : "";
    const body = `${subject}\n\n${say("Wann: {0}", at + often)}\n${say("Teilnehmen, ohne Konto: {0}", guestLink(meeting.key, meeting.main_address))}\n`;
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
  /** The entrance of a meeting of `of`; without one, of a meeting that is yet to be started. With `now` straight into
   *  the room; `calling` is her own call, which ends again when she leaves before anybody came. */
  const enter = (of: string, meeting?: string, title = "", now?: boolean, calling?: boolean) => { entering(); setTalk(false); setJoined({ visit: Date.now(), chat: of, meeting, title, now, calling }); };
  /** Her call nobody took: it ends, and a second try rings anew. */
  const hungUp = (meeting: string) => {
    setJoined(now => now?.meeting === meeting ? { ...now, meeting: undefined } : now);
    void api(`/meetings/${meeting}/end`, {}).then(load, load);
  };
  const open = (meeting?: Meeting) => enter(chat, meeting?.id, meeting?.title);
  /** From a Mitteilung: `show` opens its chat, and the entrance follows while that meeting is on or about to begin. Before
   *  the reminder minute of a set one the chat with its card is all.
   *  After it (a missed call) the chat alone, where its note stands, and no entrance nobody can pass. The meeting on
   *  screen stays as it is; another one she is in she leaves only after being asked, and declined, the chat beside it
   *  stays too. */
  const arrive = (of: string, meeting: string, show: () => void, accept?: true) => {
    if (!joined) show();
    const beside = () => { if (joined) show(); };
    void api<{ meetings: Meeting[] }>("/meetings").then(page => {
      // A link of a repeating one (its Termin, an older Mitteilung) leads to the time that counts now.
      const found = page.meetings.find(row => row.id === meeting) ?? page.meetings.find(row => row.series === meeting);
      // „Annehmen“ of a call of two leads into the room, only while it rings: a later look (Back, an old address) opens no
      // microphone. It does so also from the entrance of that meeting. A group's leads to the entrance.
      const taken = accept && !!found?.ring && !found.ring.group;
      if (!found || joined?.meeting === found.id && !taken || found.waits) return beside();
      if (!mayLeaveMeeting()) return;
      beside(); enter(of, found.id, "", taken);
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

  function callOff(meeting: Meeting) {
    return act(() => api<void>(`/meetings/${meeting.id}/end`, { scope: off.scope, ...off.scope === "once" && { day: off.day } }));
  }
  const absagen = (meeting: Meeting) => {
    setError("");
    if (meeting.repeat) setOff({ scope: "once", day: dayIn(meeting.starts!, meeting.zone!) });
    setDialog(meeting);
  };

  const scheduling = () => { setError(""); setPlanned({ starts: tomorrow(), repeat: "none", recurrence: emptyRecurrence() }); setDialog("plan"); };
  // A narrow header keeps only the call; planning is in the chat's info too.
  const schedule = on && <button type="button" className="secondary ch-meet-head" onClick={scheduling}><CalendarClock size={18} aria-hidden="true" />{tr("Besprechung ansetzen")}</button>;
  const head = on && <>
    <button className="secondary ch-panel ch-meet-head ch-wide" aria-label={tr("Besprechung ansetzen")} title={tr("Besprechung ansetzen")} onClick={scheduling}><CalendarClock size={18} aria-hidden="true" /><span>{tr("Ansetzen")}</span></button>
    {!running && (direct
      ? <button className="primary ch-panel ch-meet-head" aria-label={tr("Anrufen")} title={tr("Anrufen")} onClick={() => enter(chat, undefined, "", true, true)}><Phone size={18} aria-hidden="true" /><span>{tr("Anrufen")}</span></button>
      : <button className="primary ch-panel ch-meet-head" aria-label={tr("Besprechung starten")} title={tr("Besprechung starten")} onClick={() => open()}><Video size={18} aria-hidden="true" /><span>{tr("Besprechung starten")}</span></button>)}
  </>;

  const bars = on && <>
    {here.map(meeting => <div key={meeting.id} className={"ch-meeting" + (meeting.starts && !begun(meeting) ? " set" : "")}>
      {meeting.starts ? <CalendarClock size={20} aria-hidden="true" /> : <Video size={20} aria-hidden="true" />}
      <span>
        <b>{meeting.starts ? meeting.title || tr("Besprechung") : tr(direct ? "Anruf läuft" : "Besprechung läuft")}</b>
        {" · "}{meeting.starts ? when(meeting.starts) : meeting.by === me ? tr("von dir gestartet") : say("von {0} gestartet", nameOf(meeting.by))}
        {meeting.repeat && <>{" · "}{cadence(meeting.repeat, meeting.recurrence!)}</>}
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
      {meeting.starts && meeting.host && <button className="ch-quiet" onClick={() => absagen(meeting)}>{tr("Absagen")}</button>}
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
        <label className="ch-field">{tr("Beginn")}<input name="starts" type="datetime-local" required value={planned.starts} onChange={event => setPlanned({ ...planned, starts: event.target.value })} /></label>
        <label className="ch-field">{tr("Wiederholung")}<select value={planned.repeat} onChange={event => setPlanned({ ...planned, repeat: event.target.value, recurrence: emptyRecurrence() })}>
          {([["none", "Nicht wiederholen"], ["daily", "Täglich"], ["weekly", "Wöchentlich"], ["monthly", "Monatlich"], ["yearly", "Jährlich"]] as const).map(([value, label]) => <option key={value} value={value}>{tr(label)}</option>)}
        </select></label>
        {planned.repeat !== "none" && planned.starts && <>
          <CalendarRecurrence repeat={planned.repeat} value={planned.recurrence} start={planned.starts} onChange={recurrence => setPlanned({ ...planned, recurrence })} />
          <p role="status">{say("Das erste Mal: {0}", when(firstTime(planned.starts, planned.repeat, planned.recurrence).toISOString()))}</p>
        </>}
        <p className="muted">{tr("Die Einladung erscheint im Chat. Falls ein Kalendereintrag fehlt, erfährst du es hier. Den Gastlink kannst du kopieren, sobald die Besprechung angesetzt ist.")}</p>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal> : dialog && "failed" in dialog ? <Modal title={tr("Besprechung angesetzt")} done={tr("Schließen")} close={() => setDialog(null)}>
      <p role="status">{say("Die Einladung ist im Chat angekommen. Bei {0} hat der Kalendereintrag nicht geklappt.", new Intl.ListFormat(locale()).format(dialog.failed))}</p>
    </Modal> : dialog?.repeat ? <Modal title={tr("Besprechung absagen?")} close={() => setDialog(null)}
      action={<button className="secondary ch-leave" form="ch-call-off" disabled={busy}>{tr("Absagen")}</button>}>
      <form id="ch-call-off" onSubmit={event => { event.preventDefault(); void callOff(dialog); }}>
        <fieldset className="ch-call-off"><legend>{tr("Was fällt aus?")}</legend>
          <label className="check"><input type="radio" name="scope" checked={off.scope === "once"} onChange={() => setOff({ ...off, scope: "once" })} />{tr("Nur ein Mal")}</label>
          <label className="ch-field">{tr("Am")}{dialog.zone !== Intl.DateTimeFormat().resolvedOptions().timeZone && ` (${dialog.zone})`}
            <input type="date" name="day" required disabled={off.scope !== "once"} min={dayIn(dialog.starts!, dialog.zone!)} value={off.day} onChange={event => setOff({ ...off, day: event.target.value })} /></label>
          <label className="check"><input type="radio" name="scope" checked={off.scope === "all"} onChange={() => setOff({ ...off, scope: "all" })} />{tr("Alle künftigen")}</label>
        </fieldset>
        <p className="muted">{off.scope === "once" && begun(dialog) && off.day === dayIn(dialog.starts!, dialog.zone!) ? tr("Dieses Mal hat schon begonnen; es wird nur beendet.")
          : tr("Die anderen bekommen eine Mitteilung, sofern sie den Chat nicht stumm geschaltet haben, und was ausfällt, verschwindet aus den Kalendern.")}</p>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal> : dialog && <Modal title={tr("Besprechung absagen?")} close={() => setDialog(null)}
      action={<button className="secondary ch-leave" disabled={busy} onClick={() => void act(() => api<void>(`/meetings/${dialog.id}/end`, {}))}>{tr("Absagen")}</button>}>
      <p>{begun(dialog) ? tr("Dieses Mal hat schon begonnen; es wird nur beendet.") : tr("Sie verschwindet für alle, auch der Termin im Kalender, und ihr Gastlink gilt nicht mehr.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {joined && <Suspense fallback={<div className="ch-meet-loading"><Loading /></div>}>
      <MeetingRoom key={joined.visit} title={current?.title || joined.title || named.current[joined.chat] || ""} back={() => { setJoined(null); setTalk(false); void load(); }} talk={talk && !asking}
        setTalk={next => { entering(); setTalk(next); }} missed={() => missed(joined.chat, began)}
        link={current && guestLink(current.key, current.main_address)} repeats={!!current?.repeat} changed={() => void load()} scripted={current?.script} recorded={current?.recording} hears={hears}
        now={joined.now} pair={joined.now || !!current && !current.starts && isDirect(joined.chat)} calling={joined.calling} call={current?.call ?? undefined} hungUp={hungUp}
        enter={async () => {
          // Starting now creates the meeting only here: leaving the entrance leaves nothing behind.
          const id = joined.meeting ?? (await api<{ id: string }>(`/chats/${joined.chat}/meetings`, {})).id;
          const entry = await api<{ url: string; token: string; meeting: string; ticket: string; script: boolean; host: boolean }>(`/meetings/${id}/join`, {})
            .catch(failed => { if (joined.calling && !joined.meeting) hungUp(id); throw failed; });
          setJoined(now => now?.visit === joined.visit ? { ...now, meeting: id } : now);
          void load();
          return { ...entry, id };
        }} />
    </Suspense>}
  </>;

  // Lumen's column stands beside the meeting while it is open; closed, she is where she was before.
  /** The chat beside the meeting, with its input: there goes what she takes over from Lumen's column. */
  const talking = () => { entering(); setTalk(true); };
  return { head, schedule, bars, room, arrive, talking, series: here.some(row => !!row.series), mode: joined ? talk || asking ? "talk" : "on" : undefined, running: (id: string) => meetings.find(row => row.chat === id && live(row)),
    /** Since when the meeting of this chat she is in has run, while its transcript is written. */
    written: joined?.chat === chat && current?.script ? began : undefined };
}
