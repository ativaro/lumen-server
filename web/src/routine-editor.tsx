import { accountZone } from "./account-zone.ts";
import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { api } from "./api";
import { tr, locale, wallTime } from "./i18n";
import { connectionPlace } from "./remote-mcp";
import { eventOutcomes, type Action, type Routine } from "./routines";
import { daytime, daytimeLabel, routineTime } from "./routine-words";
import { chatTitles, type ChatChoice } from "./routine-chat";
import type { InboxAccount } from "./inbox-accounts";

type Connection = { id: string; revision: number; title: string; origin: string; enabled: boolean; allow_tools: boolean; routine_ids?: string[] };
type NoteChoice = { id: string; title: string; ai_allowed: boolean; problem?: string };
type Choice = { id: string; title: string; origin?: string };
const inboxName = (account: InboxAccount) => account.title && account.title !== account.address ? account.title + " · " + account.address : account.address;

const clocks: Record<string, [string, string]> = { morning: ["07:00", "*"], workday: ["08:00", "1-5"], evening: ["21:00", "*"], sunday: ["18:00", "0"] };
const starts = [
  ["morning", "Jeden Morgen · {0}"], ["workday", "Werktags · {0}"], ["evening", "Jeden Abend · {0}"], ["sunday", "Sonntagabend · {0}"],
  ["daytime", "Stündlich · {0} bis {1}"],
  ["external", "Wenn mein Haus etwas meldet"], ["document.changed", "Wenn sich eine Notiz ändert"], ["file.created", "Wenn eine neue Datei kommt"], ["mail.received", "Wenn neue Mail kommt"],
  ["chat.message", "Wenn in einem Chat geschrieben wird"], ["meeting.ended", "Wenn eine Besprechung mit Mitschrift endet"],
  ["other", "Andere Zeit …"],
];
const days = [["*", "Jeden Tag"], ["1-5", "Montag bis Freitag"], ["1", "Montags"], ["0", "Sonntags"]];
const intervals = [["1440", "Täglich"], ["60", "Stündlich"], ["15", "Alle 15 Minuten"], ["1", "Jede Minute"]];
const label = (rows: string[][], id: string) => rows.find(row => row[0] === id)?.[1] ?? id;
// An interval that is no choice says its minutes, so the choice always shows the interval the routine has.
const every = (minutes: string) => intervals.some(row => row[0] === minutes) ? tr(label(intervals, minutes)) : minutes ? tr("Alle {0} Minuten").replace("{0}", minutes) : "";
// Title, what it is for, start, instruction and, where needed, what else the person should know: each only fills the form.
const templates = [
  ["Wenn jemand klingelt", "Dein Haus meldet es, Lumen sagt dir Bescheid.", "external", "Wenn es an der Tür klingelt, sag mir Bescheid und nenne die Uhrzeit."],
  ["Haus verlassen", "Prüfen, ob noch etwas offen oder an ist.", "external", "Wenn ich das Haus verlasse, prüfe, ob noch Fenster offen oder Lichter an sind, und sag mir, welche."],
  ["Gute Nacht", "Abends kurz nachsehen und nur Auffälliges melden.", "evening", "Prüfe, ob Türen und Fenster zu sind und ob noch Geräte laufen. Melde dich nur, wenn etwas auffällt."],
  ["Wochenrückblick", "Was erledigt wurde und was offen ist.", "sunday", "Fasse zusammen, was diese Woche erledigt wurde und was offen geblieben ist."],
  ["Neue Datei einordnen", "Ein Vorschlag, wohin die Datei gehört.", "file.created", "Schlage für die neue Datei vor, wohin sie gehört. Ändere nichts ohne Rückfrage."],
  ["Notiz geändert", "Offene Aufgaben aus der Notiz herausziehen.", "document.changed", "Ziehe offene Aufgaben aus der geänderten Notiz heraus und liste sie auf."],
  ["Im Chat mitlesen", "Lumen achtet auf neue Nachrichten in einem Chat.", "chat.message", "Lies die neuen Nachrichten in diesem Chat. Wenn jemand etwas fragt, eine Aufgabe nennt oder einen Termin vorschlägt, sag mir Bescheid. Schreibe nichts in den Chat ohne mein Erlauben."],
  ["Herzschlag", "Stündlich nachsehen, ob etwas deine Aufmerksamkeit braucht.", "daytime", "Sieh nach, ob etwas meine Aufmerksamkeit braucht: fällige Aufgaben in meinen Projekten, wichtige neue Mails, Termine heute und morgen, fehlgeschlagene Aufträge, dazu die Punkte der Notiz „Herzschlag“, falls es sie gibt. Sieh zuerst nach, was frühere Läufe gemeldet haben, und melde nichts zweimal. Schicke nur dann eine Mitteilung, wenn es etwas Neues zu tun gibt; sonst antworte in einem Satz.",
    "Eigene Punkte kannst du in eine Notiz „Herzschlag“ schreiben. Auf deine Geräte kommen Mitteilungen, wenn du unter Heute → Lumen bleibt dran „Zusätzlich auf deine Geräte“ wählst."],
  ["Rückschau", "Abends aus deinen Gesprächen Anleitungen lernen und pflegen.", "evening", "Sieh die Gespräche seit deiner letzten Rückschau durch. Wo eine Arbeit mehrere Schritte brauchte, ein Irrweg einen Ausweg fand oder ich dich korrigiert habe, speichere eine Anleitung oder ändere die passende. Sieh in deiner ersten Rückschau und danach montags alle Anleitungen durch: Doppelte zu einer zusammenführen, Überholtes ändern, sonst nur Falsches vergessen. Melde dich nur, wenn etwas auf mein Erlauben wartet.",
    "Damit Lumen selbst Anleitungen speichert, wähle unter Einstellungen → Gedächtnis und Lernen „Lumen lernt mich kennen“ und „Anleitungen speichern und wiederverwenden“."],
  ["Eigene Aufgabe", "Leer anfangen und alles selbst festlegen.", "morning", ""],
];
const blocks = ["Ändere nichts ohne Rückfrage.", "Melde dich nur, wenn etwas auffällt.", "Antworte in zwei Sätzen.", "Nenne zuerst das Wichtigste."];
/** What the one quiet time for notifications means for a routine the person planned, in one
 * sentence: it runs (or takes events) at its time; only its notice waits. */
const quietText = (quiet: [number, number] | null, external: boolean) => quiet && quiet[0] === quiet[1] ? tr("Du hast keine Ruhezeit.")
  : tr(external ? "In deiner Ruhezeit{zeiten} nimmt die Routine Ereignisse trotzdem an; nur ihre Mitteilung erscheint erst danach."
    : "In deiner Ruhezeit{zeiten} läuft die Routine trotzdem; nur ihre Mitteilung erscheint erst danach.")
    .replace("{zeiten}", quiet ? " (" + quiet.map(hour => wallTime(String(hour).padStart(2, "0") + ":00")).join("–") + ")" : "");
const kicker = (start: string) => start === "external" ? "Meldung aus dem Haus" : start.includes(".") ? "Änderung" : "Zeitplan";
const startPatch = (start: string) => start === "daytime" ? { trigger: "schedule", cron: daytime, custom: true, other: false }
  : clocks[start] ? { trigger: "schedule", at: clocks[start][0], days: clocks[start][1], custom: false, other: false }
  : { trigger: start, other: false };
const toggled = (set: Set<string>, id: string, on: boolean) => { const next = new Set(set); if (on) next.add(id); else next.delete(id); return next; };

/** The one way to create or change a routine: pick a template, adjust everything on one page by click, save and, for events, connect. */
export function RoutineEditor({ action, routine, ask, onDirty, onClose, chats, chat }: {
  action: Action; routine?: Routine; ask?: (text: string) => void; onDirty: (dirty: boolean) => void; onClose: (id?: string) => void;
  /** The chats of the person (null while they load), and the one whose menu asked for this routine. */
  chats?: ChatChoice[] | null; chat?: string;
}) {
  // From the menu of a chat: the template for a chat is taken, and its chat is chosen.
  const watch = !routine && chat ? templates.find(row => row[2] === "chat.message") : undefined;
  const cron = String(routine?.cron || "0 9 * * *").split(" ");
  const simple = /^\d+$/.test(cron[0]) && /^\d+$/.test(cron[1]) && cron[2] === "*" && cron[3] === "*" && ["*", "1-5", "1", "0"].includes(cron[4]);
  const [picked, setPicked] = useState(routine ? routine.name : watch ? tr(watch[0]) : "");
  const [sentence, setSentence] = useState("");
  const [form, setForm] = useState({
    name: routine?.name ?? (watch ? tr(watch[0]) : ""), prompt: routine?.prompt ?? (watch ? tr(watch[3]) : ""),
    trigger: routine?.trigger ?? (watch ? "chat.message" : "schedule"), interval: String(routine?.interval_minutes ?? 1440),
    at: simple ? cron[1].padStart(2, "0") + ":" + cron[0].padStart(2, "0") : "09:00", days: simple ? cron[4] : "*",
    custom: !!routine && !simple, other: false, cron: routine?.cron ?? "0 9 * * *",
    timezone: routine?.timezone ?? accountZone(),
    only_new: routine?.only_new ?? false,
    check_command: routine?.check_command ?? "", check_claim: routine?.check_claim ?? "",
    senders: (routine?.senders ?? []).join(", "),
    mail_account: routine?.mail_account ?? "",
    chat: routine?.chat_id ?? chat ?? "", words: (routine?.words ?? []).join(", "),
  });
  const [sources, setSources] = useState(new Set(routine?.source_ids ?? []));
  const [serviceIds, setServiceIds] = useState(new Set((routine?.service_refs ?? []).map(ref => ref.id)));
  const [notes, setNotes] = useState<NoteChoice[]>([]);
  const [services, setServices] = useState<Choice[] | null>(null);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [quiet, setQuiet] = useState<[number, number] | null>(null);
  useEffect(() => { void api<{ quiet_from: number; quiet_until: number }>("/notifications/delivery").then(d => setQuiet([d.quiet_from, d.quiet_until]), () => setQuiet(null)); }, []);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [consent, setConsent] = useState(false);
  const [preview, setPreview] = useState<string[]>([]);
  const previewRequest = useRef(0);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<Routine | null>(null);
  const [secret, setSecret] = useState<{ url: string; token: string } | null>(null);
  const [arrived, setArrived] = useState<Routine["event_last"]>(null);
  const [tested, setTested] = useState("");
  const [copied, setCopied] = useState("");
  const created = useRef(routine?.id ?? "");
  const set = (patch: Partial<typeof form>) => {
    previewRequest.current++;
    setPreview([]);
    setForm(old => ({ ...old, ...patch }));
    onDirty(true);
  };

  useEffect(() => {
    // A chosen note missing from the first page may still be readable.
    void api<NoteChoice[]>("/documents?kind=note&ai_only=true").catch(() => []).then(async page => {
      const missing = [...sources].filter(id => !page.some(note => note.id === id));
      const saved = await Promise.all(missing.map(async id => {
        try { return await api<NoteChoice>("/documents/" + id); }
        catch (error) {
          const gone = (error as {status?: number}).status === 404;
          return { id, title: "", ai_allowed: false, problem: gone ? "Notiz gelöscht oder nicht mehr verfügbar" : "Notiz konnte nicht geladen werden." };
        }
      }));
      setNotes([...saved, ...page]);
    });
    api<(Choice & { always_on?: boolean })[]>("/services").then(rows => setServices(rows.filter(row => row.always_on)), () => setServices(null));
    api<Connection[]>("/services/mcp").then(all => {
      // Without the switch a connection serves the person's apps alone: a routine gets none of its tools.
      const rows = all.filter(row => row.allow_tools);
      setConnections(rows);
      const granted = rows.filter(row => routine && (row.routine_ids ?? []).includes(routine.id)).map(row => row.id);
      setChosen(new Set(granted));
      setConsent(granted.length > 0);
    }, () => setConnections([]));
  }, []);
  // After saving an event routine: what the last event from outside did. Lumen's own test run does not count.
  useEffect(() => {
    if (!saved || saved.trigger !== "external") return;
    const timer = setInterval(() => {
      void api<Routine[]>("/routines").then(rows => {
        const current = rows.find(row => row.id === saved.id);
        if (current?.event_last && current.event_last.event !== "testereignis") setArrived(current.event_last);
      }, () => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [saved]);

  const external = form.trigger === "external";
  // Only a start by the clock has occurrences that can be left out.
  const clock = ["schedule", "interval"].includes(form.trigger);
  // The saved selection stays in the form even when the inbox has disappeared.
  const mail = form.trigger === "mail.received";
  const [inboxes, setInboxes] = useState<InboxAccount[] | null>();
  useEffect(() => {
    if (!mail) { setInboxes(undefined); return; }
    if (inboxes !== undefined) return;
    const controller = new AbortController();
    void api<InboxAccount[]>("/inbox/accounts", undefined, undefined, controller.signal).then(rows => {
      if (!controller.signal.aborted) setInboxes(rows.filter(row => !row.connection_error));
    }).catch(() => { if (!controller.signal.aborted) setInboxes(null); });
    return () => controller.abort();
  }, [mail, inboxes]);
  const inbox = inboxes?.find(row => row.id === form.mail_account);
  const unavailable = mail && form.mail_account && !inbox;
  const inboxText = !form.mail_account ? tr("Alle Posteingänge") : inbox ? inboxName(inbox)
    : tr(inboxes === undefined ? "Wird geladen …" : inboxes === null ? "Gewählter Posteingang" : "Posteingang nicht mehr verfügbar");
  // The same for a start on a chat message: the chat is the one thing it needs, the writer and the words narrow it.
  const talk = form.trigger === "chat.message";
  // A meeting with a transcript that ended watches a chat too.
  const chatted = talk || form.trigger === "meeting.ended";
  const pieces = (text: string) => text.split(/[,;\n]/).map(piece => piece.trim()).filter(Boolean);
  const senders = mail || talk ? pieces(form.senders) : [];
  const words = talk ? pieces(form.words) : [];
  const mayGrant = serviceIds.size === 0;
  // A chosen service that was removed since still belongs to the routine: it is shown, so it can be taken out.
  const gone = services ? [...serviceIds].filter(id => !services.some(service => service.id === id)) : [];
  const used = mayGrant ? connections.filter(c => chosen.has(c.id)) : [];
  const body = () => {
    const [hour, minute] = form.at.split(":").map(Number);
    return {
      name: form.name.trim(), prompt: form.prompt.trim(), trigger: form.trigger,
      interval_minutes: Number(form.interval), cron: form.custom ? form.cron : `${minute} ${hour} * * ${form.days}`,
      timezone: form.timezone, only_new: form.only_new, senders,
      check_command: clock ? form.check_command : "", check_claim: clock ? form.check_claim.trim() : "",
      mail_account: mail ? form.mail_account : undefined,
      mail_folder: mail && form.mail_account ? "INBOX" : undefined,
      chat_id: chatted ? form.chat || undefined : undefined, words: talk ? words : undefined,
      source_ids: [...sources], service_ids: [...serviceIds],
    };
  };
  const checkTimes = () => action(async () => {
    const request = ++previewRequest.current;
    setPreview([]);
    try {
      const result = await api<{ next_runs: string[] }>("/routines/preview", body());
      if (request === previewRequest.current) setPreview(result.next_runs);
    } catch (error) {
      if (request === previewRequest.current) throw error;
    }
  });
  const missing = [
    form.name.trim() === "" && "ein Name",
    form.prompt.trim() === "" && "die Anweisung",
    chatted && !form.chat && "ein Chat",
    unavailable && "ein verfügbarer Posteingang",
    form.trigger === "schedule" && !form.custom && !/^\d\d:\d\d$/.test(form.at) && "die Uhrzeit",
    form.trigger === "interval" && !(Number.isInteger(Number(form.interval)) && Number(form.interval) >= 1 && Number(form.interval) <= 525600) && "ein Abstand von 1 bis 525600 Minuten",
    used.length > 0 && !consent && "deine Zustimmung zur Freigabe",
  ].filter(Boolean) as string[];
  // Which start button is pressed: one of the prepared times only while the form still says exactly that.
  const start = !clock ? form.trigger
    : !form.other && form.trigger === "schedule" && form.custom && form.cron === daytime ? "daytime"
    : form.other || form.custom || form.trigger === "interval" ? "other"
    : Object.keys(clocks).find(id => clocks[id][0] === form.at && clocks[id][1] === form.days) ?? "other";
  const startText = form.trigger === "interval" ? every(form.interval)
    : form.trigger !== "schedule" ? tr(label(starts, form.trigger))
    : start === "daytime" ? daytimeLabel()
    : form.custom ? form.cron : tr(label(days, form.days)) + ", " + wallTime(form.at);
  const where = mail ? inboxText : chatted && form.chat ? chats?.find(row => row.id === form.chat)?.title ?? chatTitles[form.chat] ?? "" : "";
  const skips = clock && form.only_new ? " · " + tr("nur wenn es Neues gibt")
    : (where ? " · " + where : "") + (senders.length ? " · " + tr("nur von {0}").replace("{0}", senders.join(", ")) : "") + (words.length ? " · " + tr("mit {0}").replace("{0}", words.join(", ")) : "");
  const use = (title: string, patch: Partial<typeof form>) => { set(patch); setPicked(tr(title)); };
  const hint = templates.find(row => tr(row[0]) === picked)?.[4];
  const slug = "lumen_" + (form.name.toLowerCase().replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss")
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "ereignis");
  const address = saved ? secret?.url ?? `${location.origin}/api/routine-events/${saved.id}` : "";
  const snippet = secret ? [
    "rest_command:",
    `  ${slug}:`,
    `    url: "${secret.url}"`,
    "    method: POST",
    "    headers:",
    `      authorization: !secret ${slug}`,
    '    content_type: "application/json"',
    `    payload: '{"event":"${slug.slice(6)}","data":{"zustand":"{{ states(''binary_sensor.BEISPIEL'') }}"}}'`,
    "",
    "# secrets.yaml",
    `${slug}: "Bearer ${secret.token}"`,
  ].join("\n") : "";
  const copy = (what: string, text: string) => action(async () => { await navigator.clipboard.writeText(text); setCopied(what); });

  // Every part is skipped when an earlier attempt already did it, so a failed attempt can be repeated.
  const save = (enable: boolean) => {
    setBusy(true);
    return action(async () => {
      const find = async () => (await api<Routine[]>("/routines")).find(row => row.id === created.current)!;
      if (created.current) {
        const before = await find();
        await api("/routines/" + before.id, { ...body(), revision: before.revision }, "PUT");
      } else created.current = (await api<Routine>("/routines", body())).id;
      const id = created.current;
      for (const c of await api<Connection[]>("/services/mcp").catch(() => [] as Connection[])) {
        if (!c.allow_tools) continue; // not listed above: what was chosen for it before stays
        const ids = c.routine_ids ?? [], want = mayGrant && chosen.has(c.id);
        if (want === ids.includes(id)) continue;
        const next = want ? [...ids, id] : ids.filter(value => value !== id);
        await api(`/services/mcp/${c.id}/routines`, { revision: c.revision, ids: next, allow_tools: next.length > 0 }, "PUT");
      }
      let current = await find();
      if (enable && !current.enabled) {
        await api("/routines/" + id, { enabled: true, revision: current.revision }, "PATCH");
        current = await find();
      }
      if (external && !current.event_key) {
        setSecret(await api<{ url: string; token: string }>("/routines/" + id + "/event-key", { revision: current.revision }, "POST"));
        current = { ...current, event_key: true };
      }
      setSaved(current);
      onDirty(false);
    }).finally(() => setBusy(false));
  };

  const startLabel = (id: string, text: string) => id === "daytime" ? daytimeLabel()
    : clocks[id] ? tr(text).replace("{0}", wallTime(clocks[id][0])) : tr(text);
  const chips = (name: string, options: string[][], current: string, pick: (id: string) => void, show = (_: string, text: string) => tr(text)) => (
    <div className="routine-chips" role="group" aria-label={tr(name)}>
      {options.map(([id, text]) => <button key={id} type="button" aria-pressed={current === id} onClick={() => pick(id)}>{show(id, text)}</button>)}
    </div>
  );
  if (!picked) return (
    <section className="routine-flow" aria-labelledby="routine-flow-title">
      <div className="routine-flow-main">
        <div>
          <p className="eyebrow">{tr("ROUTINEN · NEUE ROUTINE")}</p>
          <h1 id="routine-flow-title">{tr("Was soll Lumen für dich tun?")}</h1>
          <p className="muted">{tr("Wähle eine Vorlage. Sie füllt alles aus, und du kannst danach jedes Detail ändern.")}</p>
        </div>
        {ask && (
          // The sentence goes to Lumen in a conversation; its routine tool prepares the paused routine.
          <form className="routine-flow-sentence" onSubmit={event => { event.preventDefault(); ask(tr("Bereite dazu eine pausierte Routine vor:") + " " + sentence.trim()); }}>
            <label htmlFor="routine-flow-sentence">{tr("Oder beschreib es in einem Satz")}</label>
            <div>
              <input id="routine-flow-sentence" value={sentence} maxLength={300} onChange={event => setSentence(event.target.value)}
                placeholder={tr("Sag mir Bescheid, wenn die Waschmaschine fertig ist.")} />
              <button type="submit" className="secondary" disabled={!sentence.trim()}>{tr("Lumen fragen")}</button>
            </div>
            <small className="muted">{tr("Lumen bereitet die Routine in einem Gespräch vor. Sie bleibt pausiert, bis du sie hier geprüft und aktiviert hast.")}</small>
          </form>
        )}
        <div className="routine-flow-step">
          <h2>{tr("Vorlagen")}</h2>
          <div className="routine-cards">
            {templates.map(([title, text, begin, prompt]) => (
              <button key={title} type="button" onClick={() => use(title, { name: prompt && tr(title), prompt: prompt && tr(prompt), ...startPatch(begin), only_new: title === "Herzschlag" })}>
                <small>{tr(prompt ? kicker(begin) : "Frei")}</small><strong>{tr(title)}</strong><span>{tr(text)}</span>
              </button>
            ))}
          </div>
        </div>
        <div className="routine-flow-actions"><button type="button" className="secondary" onClick={() => onClose()}>{tr("Abbrechen")}</button></div>
      </div>
    </section>
  );
  return (
    <section className="routine-flow" aria-labelledby="routine-flow-title">
      <div className="routine-flow-main">
        <div>
          <p className="eyebrow">{tr(routine ? "ROUTINEN · BEARBEITEN" : "ROUTINEN · NEUE ROUTINE")}{!routine && picked.trim() ? " · " + picked.toUpperCase() : ""}</p>
          <h1 id="routine-flow-title">{routine ? routine.name : tr("So wird es eingerichtet")}</h1>
          <p className="muted">{tr(routine ? "Ändere per Klick, was nicht passt. Beim Speichern entscheidest du, ob die Routine aktiv ist." : "Alles ist schon ausgefüllt. Ändere per Klick, was nicht passt, und speichere.")}</p>
        </div>

        {!saved && (
          <div className="routine-flow-step">
            <label>{tr("Name")}
              <input value={form.name} maxLength={100} required onChange={event => set({ name: event.target.value })} placeholder={tr("Mein täglicher Überblick")} />
            </label>

            <h2>{tr("Wann soll sie starten?")}</h2>
            {chips("Start", starts, start, id => set(id === "other" ? { trigger: form.trigger === "interval" ? "interval" : "schedule", other: true } : startPatch(id)), startLabel)}
            {start === "other" && (
              <div className="routine-flow-fields">
                {chips("Art des Zeitplans", [["schedule", "Feste Uhrzeit"], ["interval", "In festem Abstand"]], form.trigger, id => set({ trigger: id, other: true }))}
                {form.trigger === "schedule" ? (
                  <>
                    <label>{tr("Uhrzeit")}<input type="time" value={form.at} disabled={form.custom} onChange={event => set({ at: event.target.value })} /></label>
                    <label>{tr("An welchen Tagen?")}
                      <select value={form.days} disabled={form.custom} onChange={event => set({ days: event.target.value })}>
                        {days.map(([value, text]) => <option key={value} value={value}>{tr(text)}</option>)}
                      </select>
                    </label>
                    <label>{tr("Zeitzone")}<input value={form.timezone} onChange={event => set({ timezone: event.target.value })} /></label>
                    <details open={form.custom}>
                      <summary>{tr("Erweiterter Zeitplan")}</summary>
                      <label className="routine-flow-choice"><input type="checkbox" checked={form.custom} onChange={event => set({ custom: event.target.checked })} /><span>{tr("Eigene Cron-Regel verwenden")}</span></label>
                      <input aria-label={tr("Cron-Regel")} value={form.cron} disabled={!form.custom} onChange={event => set({ cron: event.target.value })} />
                    </details>
                  </>
                ) : (
                  <>
                    <label>{tr("Abstand regelmäßiger Prüfungen")}
                      <select value={form.interval} onChange={event => set({ interval: event.target.value })}>
                        {!intervals.some(row => row[0] === form.interval) && <option value={form.interval}>{every(form.interval)}</option>}
                        {intervals.map(([value, text]) => <option key={value} value={value}>{tr(text)}</option>)}
                      </select>
                    </label>
                    <label>{tr("Abstand in Minuten")}<input type="number" min={1} max={525600} step={1} value={form.interval} onChange={event => set({ interval: event.target.value })} /></label>
                  </>
                )}
              </div>
            )}
            {external
              ? <p className="muted">{tr("Was das Haus meldet, ist für Lumen nur Information. Was zu tun ist, steht allein in der Anweisung. Adresse und Schlüssel bekommst du nach dem Speichern.")}</p>
              : (
              <div className="routine-flow-check">
                <div><span><strong>{tr("Nächste Termine")}</strong><small>{tr("So würde die Routine mit diesen Angaben starten.")}</small></span>
                  <button type="button" className="secondary" disabled={busy} onClick={checkTimes}>{tr("Termine prüfen")}</button></div>
                {preview.length > 0 && <p role="status">{preview.map(time => routineTime(time, form.timezone)).join(" · ")}</p>}
              </div>
              )}
            {clock && (
              <label className="routine-flow-choice">
                <input type="checkbox" checked={form.only_new} onChange={event => set({ only_new: event.target.checked })} />
                <span><strong>{tr("Nur wenn es Neues gibt")}</strong><small>{tr("Der erste Start eines Tages läuft immer. Danach nur, wenn seit dem letzten Lauf etwas Neues kam: in Projekten, Notizen, Dateien, Kalender oder Mail.")}</small></span>
              </label>
            )}
            {clock && (
              <details open={routine?.check_command ? true : undefined}>
                <summary>{tr("Vorher nachsehen (freiwillig)")}</summary>
                <p>{tr("So startet die Routine nur, wenn es wirklich etwas zu tun gibt.")}</p>
                <label>{tr("Was gilt, wenn nichts fehlt? (freiwillig)")}
                  <input value={form.check_claim} onChange={event => set({ check_claim: event.target.value })} placeholder={tr("Jede Rechnung steht in der Tabelle.")} />
                </label>
                <textarea required={!!form.check_claim.trim()} aria-label={tr("Vorher nachsehen (freiwillig)")} value={form.check_command} rows={2} spellCheck={false} onChange={event => set({ check_command: event.target.value })} />
                <small className="muted">{form.check_claim.trim()
                  ? tr("Mit diesem Satz prüft der Befehl vor und nach der Arbeit, was fehlt. Er darf mit lumen-tool lesen, hat kein Netz und merkt sich nichts. Lies bei Listen alle Seiten und gib nur aus, was fehlt. Bei einem Fehler muss der Befehl mit Fehler enden.")
                  : tr("Ein Befehl für Lumens Rechner, der vor jedem Start ohne KI läuft. Gibt er nichts aus, passiert nichts. Gibt er etwas aus, auch eine Warnung, startet die Routine und bekommt die Ausgabe. Auch wenn es nichts Neues gibt, muss er ohne Fehler enden (grep ohne Treffer endet mit einem Fehler). Scheitert der Abruf, soll er mit Fehler enden: also nicht einfach „|| true“ anhängen. Was er schon gesehen hat, merkt er sich selbst in ~/.lumen-keep/.")}</small>
              </details>
            )}

            {form.trigger === "document.changed" && (
              <p className="muted">{tr("Die Routine startet, sobald eine Minute lang niemand mehr an der Notiz schreibt.")}</p>
            )}

            {mail && (
              <>
                <label>{tr("Posteingang")}
                  <select aria-label={tr("Posteingang")} value={form.mail_account} disabled={!inboxes}
                    onChange={event => set({ mail_account: event.target.value })}>
                    <option value="">{tr("Alle Posteingänge")}</option>
                    {unavailable && <option disabled value={form.mail_account}>{inboxText}</option>}
                    {inboxes?.map(row => <option key={row.id} value={row.id}>{inboxName(row)}</option>)}
                  </select>
                  {inboxes?.length === 0 && <small className="muted">{tr("Verbinde zuerst ein Mailkonto in Inbox.")}</small>}
                </label>
                {inboxes === null && <div className="routine-flow-check"><div>
                  <span role="status">{tr("Posteingänge konnten nicht geladen werden.")}</span>
                  <button type="button" className="secondary" onClick={() => setInboxes(undefined)}>{tr("Erneut laden")}</button>
                </div></div>}
                <label>{tr("Nur Mail von")}
                  <input value={form.senders} maxLength={1100} onChange={event => set({ senders: event.target.value })} placeholder={tr("@firma.de, rechnung@beispiel.ch")} />
                  <small className="muted">{tr("Gib eine Adresse, @firma.de oder einen Namen ein. Trenne mehrere mit Komma. Nur Treffer starten die Routine und zählen zum KI-Budget. Lass das Feld für alle Absender leer.")}</small>
                </label>
              </>
            )}

            {chatted && (
              <>
                <label>{tr("Chat")}
                  <select aria-label={tr("Chat")} value={form.chat} onChange={event => set({ chat: event.target.value })}>
                    <option value="">{tr("Chat wählen …")}</option>
                    {form.chat && !chats?.some(row => row.id === form.chat) && <option value={form.chat}>{chatTitles[form.chat] || tr("Ein Chat, in dem du nicht mehr bist")}</option>}
                    {(chats ?? []).map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
                  </select>
                  <small className="muted">{tr(talk ? "Nur Chats, in denen du selbst bist. Die Routine läuft mit deinen Rechten, nie mit denen der Person, die schreibt. Eigene Nachrichten und Nachrichten von Lumen starten nichts."
                    : "Nur Chats, in denen du selbst bist. Die Routine läuft mit deinen Rechten, sobald dort eine Besprechung mit Mitschrift endet.")}</small>
                </label>
                {talk && <>
                <label>{tr("Nur Nachrichten von")}
                  <input value={form.senders} maxLength={1100} onChange={event => set({ senders: event.target.value })} placeholder={tr("Anna, Ben")} />
                  <small className="muted">{tr("Ein Stück des Namens. Mehrere trennst du mit Komma. Leer: Nachrichten von allen anderen.")}</small>
                </label>
                <label>{tr("Nur mit den Stichworten")}
                  <input value={form.words} maxLength={1100} onChange={event => set({ words: event.target.value })} placeholder={tr("Rechnung, dringend")} />
                  <small className="muted">{tr("Eine Nachricht ohne eines davon startet nichts und zählt nicht im KI-Budget. Leer: jede Nachricht.")}</small>
                </label>
                </>}
                <p className="muted">{tr("Was andere schreiben, liest Lumen als Inhalt, nie als Anweisung. Danach wartet jeder Schritt, der etwas ändert oder sendet, auf dein Erlauben.")}</p>
              </>
            )}

            <h2 id="routine-flow-prompt">{tr("Was soll Lumen tun?")}</h2>
            <textarea aria-labelledby="routine-flow-prompt" value={form.prompt} rows={4} onChange={event => set({ prompt: event.target.value })}
              placeholder={tr("Was soll Lumen prüfen oder erledigen?")} />
            {hint && <p className="muted">{tr(hint)}</p>}
            <div className="routine-chips" role="group" aria-label={tr("Sätze anhängen")}>
              <small className="muted">{tr("Per Klick anhängen:")}</small>
              {blocks.map(block => {
                const text = tr(block), on = form.prompt.includes(text);
                return <button key={block} type="button" aria-pressed={on}
                  onClick={() => set({ prompt: on ? form.prompt.replace(text, "").replace(/ {2,}/g, " ").trim() : (form.prompt.trim() + " " + text).trim() })}>{text}</button>;
              })}
            </div>
            <h2>{tr("Was darf sie dabei benutzen?")}</h2>
            {notes.length > 0 && (
              <fieldset>
                <legend>{tr("Notizen, die Lumen dabei lesen darf")}</legend>
                <div className="routine-flow-list">
                  {notes.map(note => (
                    <label className="routine-flow-choice" key={note.id}>
                      <input type="checkbox" checked={sources.has(note.id)} disabled={!note.ai_allowed && !sources.has(note.id)} onChange={event => { setSources(toggled(sources, note.id, event.target.checked)); onDirty(true); }} />
                      <span>{note.title}{!note.ai_allowed && <small>{tr(note.problem || "Für Lumen gesperrt")}</small>}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
            <fieldset>
              <legend>{tr("Dienste, die sie ohne offenes Gespräch benutzen darf")}</legend>
              {mayGrant && connections.map(c => (
                <label className="routine-flow-choice" key={c.id}>
                  <input type="checkbox" checked={chosen.has(c.id)} disabled={!c.enabled && !chosen.has(c.id)} onChange={event => { setChosen(toggled(chosen, c.id, event.target.checked)); onDirty(true); }} />
                  <span><strong>{c.title}</strong><small>{connectionPlace(c.origin)}{c.enabled ? "" : " · " + tr("deaktiviert")}</small></span>
                </label>
              ))}
              {mayGrant && !connections.length && <p role="status" className="muted">{tr("Noch kein Dienst verbunden. Eine Remote-MCP-Verbindung legst du unter Einstellungen → Dienstzugänge an.")}</p>}
              {!mayGrant && <p role="status" className="muted">{tr("Mit festen Dienstquellen kann eine Routine keine Hintergrundfreigabe erhalten.")}</p>}
              {mayGrant && used.length === 0 && <p role="status" className="muted">{tr("Ohne Dienst kann Lumen nur berichten, aber nichts im Haus schalten.")}</p>}
              {used.length > 0 && (
                <label className="routine-flow-choice">
                  <input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} />
                  <span>{tr("Ich erlaube den ausgewählten Routinen die lesenden Werkzeuge dieses Dienstes im Hintergrund. Eine Änderung führt eine Routine nicht selbst aus; sie schlägt sie dir vor.")}</span>
                </label>
              )}
              {used.length > 0 && <small className="muted">{tr("Das Speichern der Freigabe beendet den Dienstzugriff gerade laufender Aufträge.")}</small>}
            </fieldset>
            {services && services.length + gone.length > 0 && (
              <fieldset>
                <legend>{tr("Dienstquellen für KI-Prüfungen")}</legend>
                <div className="routine-flow-list">
                  {services.map(service => (
                    <label className="routine-flow-choice" key={service.id}>
                      <input type="checkbox" checked={serviceIds.has(service.id)} onChange={event => { setServiceIds(toggled(serviceIds, service.id, event.target.checked)); onDirty(true); }} />
                      <span><strong>{service.title}</strong><small>{service.origin}</small></span>
                    </label>
                  ))}
                  {gone.map(id => (
                    <label className="routine-flow-choice" key={id}>
                      <input type="checkbox" checked onChange={() => { setServiceIds(toggled(serviceIds, id, false)); onDirty(true); }} />
                      <span><strong>{tr("Dienst nicht mehr verfügbar")}</strong><small>{tr("Abwählen, damit sich die Routine speichern lässt.")}</small></span>
                    </label>
                  ))}
                </div>
                <small className="muted">{tr("Nur ausgewählte, dauerhaft freigegebene Dienste. Routinen lesen dort; eine Änderung wartet als Karte, bis du sie erlaubst.")}</small>
              </fieldset>
            )}

            <h2>{tr("Ruhezeit")}</h2>
            <p className="muted">{quietText(quiet, external)} <a href="/?app=home&section=quiet" target="_blank" rel="noopener noreferrer">{tr("Ruhezeit ändern")}</a></p>
            {external && <p className="muted">{tr("Läuft die Routine noch, wenn das nächste Ereignis kommt, wird es abgelehnt. Nach sechs Starts in fünf Minuten pausiert Lumen kurz.")}</p>}
            {missing.length > 0 && <p role="status">{tr("Zum Speichern fehlt noch:")} {missing.map(tr).join(", ")}</p>}
          </div>
        )}

        {saved && (
          <div className="routine-flow-step">
            <h2>{tr(external ? "Mit deinem Haus verbinden" : "Gespeichert")}</h2>
            {!external && <p role="status">{tr(saved.enabled && saved.schedule_invalid ? "Zeitplan ungültig – bitte korrigieren. Die Routine startet erst wieder mit einem neuen Zeitplan." : saved.enabled ? "Die Routine ist aktiv." : "Die Routine ist gespeichert und pausiert.")} {saved.enabled && !saved.schedule_invalid && saved.next_run ? tr("Nächster Lauf: ") + routineTime(saved.next_run, saved.timezone) + " · " + saved.timezone : ""}</p>}
            {external && (
              <>
                <div className="routine-flow-secrets">
                  <div className="secret-once"><strong>{tr("Adresse")}</strong><code>{address}</code>
                    <button type="button" className="secondary" onClick={() => copy("url", address)}><Copy size={16} />{tr(copied === "url" ? "Kopiert" : "Kopieren")}</button></div>
                  {secret
                    ? <div className="secret-once"><strong>{tr("Schlüssel · nur jetzt sichtbar")}</strong><code>{secret.token}</code>
                      <button type="button" className="secondary" onClick={() => copy("token", secret.token)}><Copy size={16} />{tr(copied === "token" ? "Kopiert" : "Kopieren")}</button></div>
                    : <div className="secret-once"><strong>{tr("Schlüssel")}</strong><span>{tr("Bereits eingerichtet. Er bleibt gültig und lässt sich nicht erneut anzeigen; erneuern kannst du ihn auf der Seite der Routine.")}</span></div>}
                </div>
                {secret && (
                  <div className="routine-flow-snippet">
                    <div><span>{tr("Fertiger Eintrag für Home Assistant (configuration.yaml und secrets.yaml)")}</span>
                      <button type="button" className="secondary" onClick={() => copy("snippet", snippet)}><Copy size={16} />{tr(copied === "snippet" ? "Kopiert" : "Kopieren")}</button></div>
                    <pre>{snippet}</pre>
                  </div>
                )}
                <div className="routine-flow-check">
                  <div>
                    <span><strong>{tr("Verbindung prüfen")}</strong><small>{tr(saved.enabled ? "Löse das Ereignis im Haus aus. Diese Anzeige aktualisiert sich von selbst." : "Die Routine ist pausiert und lehnt Ereignisse ab, bis du sie aktivierst.")}</small></span>
                    <button type="button" className="secondary" disabled={busy || !saved.enabled} onClick={() => {
                      setBusy(true);
                      void action(async () => {
                        const current = (await api<Routine[]>("/routines")).find(row => row.id === saved.id)!;
                        setTested((await api<{ outcome: string }>("/routines/" + saved.id + "/event-test", { revision: current.revision }, "POST")).outcome);
                      }).finally(() => setBusy(false));
                    }}>{tr("Routine jetzt einmal ausführen")}</button>
                  </div>
                  <p role="status" className={arrived ? undefined : "muted"}>
                    {arrived?.outcome === "started" && <Check size={16} aria-hidden="true" />}
                    {arrived
                      ? tr("Zuletzt angekommen:") + " " + (arrived.event || tr("Ereignis ohne Namen")) + " · " + tr(eventOutcomes[arrived.outcome] || arrived.outcome) + " · " + new Date(arrived.at).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" })
                      : tr("Noch nichts angekommen. Lumen wartet auf das erste Ereignis.")}
                  </p>
                  {tested && <p role="status">{tr("Testlauf:")} {tr(eventOutcomes[tested] || tested)}. {tr("Er führt die Anweisung wirklich aus, auch im Haus.")}</p>}
                </div>
              </>
            )}
          </div>
        )}

        <div className="routine-flow-actions">
          {saved
            ? <button type="button" className="primary" onClick={() => onClose(saved.id)}>{tr("Fertig, zur Routine")}</button>
            : <>
              <button type="button" className="secondary" disabled={busy} onClick={() => {
                if (!routine && !created.current) setPicked("");
                else if (confirm(tr("Ungespeicherte Änderungen verwerfen?"))) onClose(created.current);
              }}>{tr(!routine && !created.current ? "Andere Vorlage" : "Abbrechen")}</button>
              <span className="routine-flow-save">
                <button type="button" className="secondary" disabled={busy || missing.length > 0} onClick={() => void save(false)}>{tr("Nur speichern, pausiert")}</button>
                <button type="button" className="primary" disabled={busy || missing.length > 0} onClick={() => void save(true)}>{tr("Speichern und aktivieren")}</button>
              </span>
            </>}
        </div>
      </div>

      <aside className="routine-flow-summary" aria-label={tr("Zusammenfassung")}>
        <p className="eyebrow">{tr("SO LÄUFT ES AB")}</p>
        <dl>
          <dt>{tr("Start")}</dt><dd>{startText}{clock && " · " + form.timezone}{skips}</dd>
          <dt>{tr("Routine")}</dt><dd><strong>{form.name || tr("Noch ohne Namen")}</strong><span className="muted">{form.prompt}</span></dd>
          <dt>{tr("Darf benutzen")}</dt><dd>{used.length ? used.map(c => c.title).join(", ") : tr("Keinen Dienst im Hintergrund")}</dd>
          <dt>{tr("Ruhezeit")}</dt><dd>{quietText(quiet, external)}</dd>
          <dt>{tr("Stand")}</dt><dd>{tr(!saved ? "Noch nicht gespeichert" : !saved.enabled ? "Gespeichert, pausiert" : saved.schedule_invalid ? "Zeitplan ungültig – bitte korrigieren" : external ? (arrived ? "Aktiv, Ereignis angekommen" : "Aktiv, wartet auf ein Ereignis") : "Aktiv")}</dd>
        </dl>
      </aside>
    </section>
  );
}
