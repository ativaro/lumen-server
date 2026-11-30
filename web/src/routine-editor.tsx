import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { eventOutcomes, type Action, type Routine } from "./routines";

type Connection = { id: string; revision: number; title: string; origin: string; enabled: boolean; routine_ids?: string[] };
type Choice = { id: string; title: string; origin?: string };

const kinds = [["assistant", "Lumen fragen"], ["summary", "Notizen überblicken"], ["backup_check", "Sicherungen prüfen"], ["household_check", "Haushaltsfristen prüfen"]];
const clocks: Record<string, [string, string]> = { morning: ["07:00", "*"], workday: ["08:00", "1-5"], evening: ["21:00", "*"], sunday: ["18:00", "0"] };
const starts = [
  ["morning", "Jeden Morgen · 7 Uhr"], ["workday", "Werktags · 8 Uhr"], ["evening", "Jeden Abend · 21 Uhr"], ["sunday", "Sonntagabend · 18 Uhr"],
  ["external", "Wenn mein Haus etwas meldet"], ["document.changed", "Wenn sich eine Notiz ändert"], ["file.created", "Wenn eine neue Datei kommt"],
  ["other", "Andere Zeit …"],
];
const days = [["*", "Jeden Tag"], ["1-5", "Montag bis Freitag"], ["1", "Montags"], ["0", "Sonntags"]];
const intervals = [["1440", "Täglich"], ["60", "Stündlich"], ["15", "Alle 15 Minuten"]];
const label = (rows: string[][], id: string) => rows.find(row => row[0] === id)?.[1] ?? id;
// Title, what it is for, start, instruction. All of them are "Lumen fragen" with a prepared instruction.
const templates = [
  ["Wenn jemand klingelt", "Dein Haus meldet es, Lumen sagt dir Bescheid.", "external", "Wenn es an der Tür klingelt, sag mir Bescheid und nenne die Uhrzeit."],
  ["Haus verlassen", "Prüfen, ob noch etwas offen oder an ist.", "external", "Wenn ich das Haus verlasse, prüfe, ob noch Fenster offen oder Lichter an sind, und sag mir, welche."],
  ["Gute Nacht", "Abends kurz nachsehen und nur Auffälliges melden.", "evening", "Prüfe, ob Türen und Fenster zu sind und ob noch Geräte laufen. Melde dich nur, wenn etwas auffällt."],
  ["Wochenrückblick", "Was erledigt wurde und was offen ist.", "sunday", "Fasse zusammen, was diese Woche erledigt wurde und was offen geblieben ist."],
  ["Neue Datei einordnen", "Ein Vorschlag, wohin die Datei gehört.", "file.created", "Schlage für die neue Datei vor, wohin sie gehört. Ändere nichts ohne Rückfrage."],
  ["Notiz geändert", "Offene Aufgaben aus der Notiz herausziehen.", "document.changed", "Ziehe offene Aufgaben aus der geänderten Notiz heraus und liste sie auf."],
  ["Eigene Aufgabe", "Leer anfangen und alles selbst festlegen.", "morning", ""],
];
const reports = [
  ["summary", "Notizen überblicken", "Listet ausgewählte Notizen mit Titel und Anfang auf.", "morning"],
  ["backup_check", "Sicherungen prüfen", "Zeigt je Gerät, wann zuletzt gesichert wurde.", "sunday"],
  ["household_check", "Haushaltsfristen prüfen", "Meldet Einträge, deren Erinnerungsfrist begonnen hat.", "morning"],
];
// The Morgen- and the Abendüberblick are prepared routines of their own: their rule is Lumen's skill, not an instruction here.
const morning = { trigger: "schedule", at: "07:30", days: "*", custom: false, other: false, template: "morning_overview", kind: "assistant", prompt: "" };
const evening = { ...morning, at: "19:00", template: "evening_overview" };
const blocks = ["Ändere nichts ohne Rückfrage.", "Melde dich nur, wenn etwas auffällt.", "Antworte in zwei Sätzen.", "Nenne zuerst das Wichtigste."];
/** What the one quiet time of Lumen Notification means for a routine the person planned, in one
 * sentence: it runs (or takes events) at its time; only its notice waits. */
const quietText = (quiet: [number, number] | null, external: boolean) => quiet && quiet[0] === quiet[1] ? tr("Du hast keine Ruhezeit.")
  : (quiet ? tr("In deiner Ruhezeit") + " (" + quiet[0] + "–" + quiet[1] + " " + tr("Uhr") + ") " : tr("In deiner Ruhezeit") + " ")
    + tr(external ? "nimmt die Routine Ereignisse trotzdem an; nur ihre Meldung erscheint erst danach." : "läuft die Routine trotzdem; nur ihre Meldung erscheint erst danach.");
const kicker = (start: string) => start === "external" ? "Meldung aus dem Haus" : start.includes(".") ? "Änderung" : "Zeitplan";
const startPatch = (start: string) => clocks[start]
  ? { trigger: "schedule", at: clocks[start][0], days: clocks[start][1], custom: false, other: false }
  : { trigger: start, other: false };
const toggled = (set: Set<string>, id: string, on: boolean) => { const next = new Set(set); if (on) next.add(id); else next.delete(id); return next; };

/** The one way to create or change a routine: pick a template, adjust everything on one page by click, save and, for events, connect. */
export function RoutineEditor({ action, routine, initialKind, ask, onDirty, onClose }: {
  action: Action; routine?: Routine; initialKind?: string; ask?: (text: string) => void; onDirty: (dirty: boolean) => void; onClose: (id?: string) => void;
}) {
  const cron = String(routine?.cron || "0 9 * * *").split(" ");
  const simple = /^\d+$/.test(cron[0]) && /^\d+$/.test(cron[1]) && cron[2] === "*" && cron[3] === "*" && ["*", "1-5", "1", "0"].includes(cron[4]);
  const [picked, setPicked] = useState(routine ? routine.name : initialKind ? " " : "");
  const [sentence, setSentence] = useState("");
  const [form, setForm] = useState({
    name: routine?.name ?? "", kind: routine?.kind ?? initialKind ?? "summary", prompt: routine?.prompt ?? "",
    trigger: routine?.trigger ?? "schedule", interval: String(routine?.interval_minutes ?? 1440),
    at: simple ? cron[1].padStart(2, "0") + ":" + cron[0].padStart(2, "0") : "09:00", days: simple ? cron[4] : "*",
    custom: !!routine && !simple, other: false, cron: routine?.cron ?? "0 9 * * *",
    timezone: routine?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    template: routine?.template ?? "",
  });
  const [sources, setSources] = useState(new Set(routine?.source_ids ?? []));
  const [serviceIds, setServiceIds] = useState(new Set((routine?.service_refs ?? []).map(ref => ref.id)));
  const [notes, setNotes] = useState<Choice[]>([]);
  const [services, setServices] = useState<Choice[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [quiet, setQuiet] = useState<[number, number] | null>(null);
  useEffect(() => { void api<{ quiet_from: number; quiet_until: number }>("/notifications/delivery").then(d => setQuiet([d.quiet_from, d.quiet_until]), () => setQuiet(null)); }, []);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [consent, setConsent] = useState(false);
  const [preview, setPreview] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<Routine | null>(null);
  const [secret, setSecret] = useState<{ url: string; token: string } | null>(null);
  const [arrived, setArrived] = useState<Routine["event_last"]>(null);
  const [tested, setTested] = useState("");
  const [copied, setCopied] = useState("");
  const created = useRef(routine?.id ?? "");
  const set = (patch: Partial<typeof form>) => { setForm(old => ({ ...old, ...patch })); onDirty(true); };

  useEffect(() => {
    api<Choice[]>("/documents?kind=note&ai_only=true").then(setNotes, () => setNotes([]));
    api<(Choice & { always_on?: boolean })[]>("/services").then(rows => setServices(rows.filter(row => row.always_on)), () => setServices([]));
    api<Connection[]>("/services/mcp").then(rows => {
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
  const brief = form.template === "morning_overview" || form.template === "evening_overview";
  const briefName = form.template === "evening_overview" ? "Abendüberblick" : "Morgenüberblick";
  const mayGrant = form.kind === "assistant" && serviceIds.size === 0 && !brief;
  const used = mayGrant ? connections.filter(c => chosen.has(c.id)) : [];
  const body = () => {
    const [hour, minute] = form.at.split(":").map(Number);
    return {
      name: form.name.trim(), kind: form.kind, prompt: form.prompt.trim(), trigger: form.trigger,
      interval_minutes: Number(form.interval), cron: form.custom ? form.cron : `${minute} ${hour} * * ${form.days}`,
      timezone: form.timezone,
      source_ids: form.kind === "household_check" || brief ? [] : [...sources], service_ids: form.kind === "assistant" && !brief ? [...serviceIds] : [],
      template: form.template,
    };
  };
  const missing = [
    form.name.trim() === "" && "ein Name",
    form.kind === "assistant" && !brief && form.prompt.trim() === "" && "die Anweisung",
    form.trigger === "schedule" && !form.custom && !/^\d\d:\d\d$/.test(form.at) && "die Uhrzeit",
    used.length > 0 && !consent && "deine Zustimmung zur Freigabe",
  ].filter(Boolean) as string[];
  // Which start button is pressed: one of the prepared times only while the form still says exactly that.
  const start = !["schedule", "interval"].includes(form.trigger) ? form.trigger
    : form.other || form.custom || form.trigger === "interval" ? "other"
    : Object.keys(clocks).find(id => clocks[id][0] === form.at && clocks[id][1] === form.days) ?? "other";
  const startText = form.trigger === "interval" ? tr(label(intervals, form.interval))
    : form.trigger !== "schedule" ? tr(label(starts, form.trigger))
    : form.custom ? form.cron : tr(label(days, form.days)) + ", " + form.at;
  const fixed = form.kind !== "assistant";
  const use = (title: string, patch: Partial<typeof form>) => { set(patch); setPicked(tr(title)); };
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

  const chips = (name: string, options: string[][], current: string, pick: (id: string) => void) => (
    <div className="routine-chips" role="group" aria-label={tr(name)}>
      {options.map(([id, text]) => <button key={id} type="button" aria-pressed={current === id} onClick={() => pick(id)}>{tr(text)}</button>)}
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
            <button type="button" onClick={() => use("Morgenüberblick", { ...morning, name: tr("Morgenüberblick") })}>
              <small>{tr("Zeitplan")}</small><strong>{tr("Morgenüberblick")}</strong><span>{tr("Was heute ansteht und was seit gestern neu ist, in wenigen Sätzen.")}</span>
            </button>
            <button type="button" onClick={() => use("Abendüberblick", { ...evening, name: tr("Abendüberblick") })}>
              <small>{tr("Zeitplan")}</small><strong>{tr("Abendüberblick")}</strong><span>{tr("Was heute erledigt wurde, was offen bleibt und was morgen ansteht, in wenigen Sätzen.")}</span>
            </button>
            {templates.map(([title, text, begin, prompt]) => (
              <button key={title} type="button" onClick={() => use(title, { name: prompt && tr(title), prompt: prompt && tr(prompt), kind: "assistant", ...startPatch(begin) })}>
                <small>{tr(prompt ? kicker(begin) : "Frei")}</small><strong>{tr(title)}</strong><span>{tr(text)}</span>
              </button>
            ))}
          </div>
        </div>
        <div className="routine-flow-step">
          <h2>{tr("Fertige Berichte")}</h2>
          <p className="muted">{tr("Immer derselbe Bericht, ohne KI und ohne eigene Anweisung.")}</p>
          <div className="routine-cards">
            {reports.map(([kind, title, text, begin]) => (
              <button key={kind} type="button" onClick={() => use(title, { name: tr(title), prompt: "", kind, ...startPatch(begin) })}>
                <strong>{tr(title)}</strong><span>{tr(text)}</span>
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
            {routine && !brief && chips("Aufgabe", kinds, form.kind, id => set({ kind: id }))}

            <h2>{tr("Wann soll sie starten?")}</h2>
            {chips("Start", brief ? starts.filter(([id]) => clocks[id] || id === "other") : starts, start, id => set(id === "other" ? { trigger: form.trigger === "interval" ? "interval" : "schedule", other: true } : startPatch(id)))}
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
                  <label>{tr("Abstand regelmäßiger Prüfungen")}
                    <select value={form.interval} onChange={event => set({ interval: event.target.value })}>
                      {intervals.map(([value, text]) => <option key={value} value={value}>{tr(text)}</option>)}
                    </select>
                  </label>
                )}
              </div>
            )}
            {external
              ? <p className="muted">{tr("Was das Haus meldet, ist für Lumen nur Information. Was zu tun ist, steht allein in der Anweisung. Adresse und Schlüssel bekommst du nach dem Speichern.")}</p>
              : (
              <div className="routine-flow-check">
                <div><span><strong>{tr("Nächste Termine")}</strong><small>{tr("So würde die Routine mit diesen Angaben starten.")}</small></span>
                  <button type="button" className="secondary" disabled={busy} onClick={() => action(async () =>
                    setPreview((await api<{ next_runs: string[] }>("/routines/preview", body())).next_runs))}>{tr("Termine prüfen")}</button></div>
                {preview.length > 0 && <p role="status">{preview.map(time => new Date(time).toLocaleString()).join(" · ")}</p>}
              </div>
              )}

            {brief
              ? <p role="note" className="routine-flow-note">{tr(form.template === "evening_overview"
                ? "Lumen liest dafür, was seit dem letzten Überblick erledigt wurde und offen ist, was morgen ansteht und was deine Entscheidung braucht. Es ändert nichts und zählt als ein Modellauftrag im KI-Budget. Die Uhrzeit liegt vor deiner Ruhezeit."
                : "Lumen liest dafür, was seit dem letzten Überblick neu ist und was heute ansteht: Mails, Termine, Aufgaben, Notizen, Projekte, Haus, Infrastruktur und gescheiterte Aufträge. Es ändert nichts und zählt als ein Modellauftrag im KI-Budget.")}</p>
              : fixed
              ? <p role="note" className="routine-flow-note">{tr("Fertiger Bericht:")} {tr(reports.find(([kind]) => kind === form.kind)![2])} {tr("Er braucht keine Anweisung und benutzt keine KI.")}</p>
              : (
                <>
                  <h2 id="routine-flow-prompt">{tr("Was soll Lumen tun?")}</h2>
                  <textarea aria-labelledby="routine-flow-prompt" value={form.prompt} maxLength={20000} rows={4} onChange={event => set({ prompt: event.target.value })}
                    placeholder={tr("Was soll Lumen prüfen oder erledigen?")} />
                  <div className="routine-chips" role="group" aria-label={tr("Sätze anhängen")}>
                    <small className="muted">{tr("Per Klick anhängen:")}</small>
                    {blocks.map(block => {
                      const text = tr(block), on = form.prompt.includes(text);
                      return <button key={block} type="button" aria-pressed={on}
                        onClick={() => set({ prompt: on ? form.prompt.replace(text, "").replace(/ {2,}/g, " ").trim() : (form.prompt.trim() + " " + text).trim() })}>{text}</button>;
                    })}
                  </div>
                  <h2>{tr("Was darf sie dabei benutzen?")}</h2>
                </>
              )}
            {form.kind !== "household_check" && !brief && notes.length > 0 && (
              <fieldset>
                <legend>{tr("Notizen, die Lumen dabei lesen darf")}</legend>
                <div className="routine-flow-list">
                  {notes.map(note => (
                    <label className="routine-flow-choice" key={note.id}>
                      <input type="checkbox" checked={sources.has(note.id)} onChange={event => { setSources(toggled(sources, note.id, event.target.checked)); onDirty(true); }} />
                      <span>{note.title}</span>
                    </label>
                  ))}
                </div>
                <small className="muted">{tr("Ohne Auswahl berücksichtigt der Notizbericht die für Lumen freigegebenen Notizen. Sicherungsprüfungen bleiben auf deinen privaten Bereich beschränkt.")}</small>
              </fieldset>
            )}
            {form.kind === "assistant" && !brief && (
              <fieldset>
                <legend>{tr("Dienste, die sie ohne offenes Gespräch benutzen darf")}</legend>
                {mayGrant && connections.map(c => (
                  <label className="routine-flow-choice" key={c.id}>
                    <input type="checkbox" checked={chosen.has(c.id)} disabled={!c.enabled && !chosen.has(c.id)} onChange={event => { setChosen(toggled(chosen, c.id, event.target.checked)); onDirty(true); }} />
                    <span><strong>{c.title}</strong><small>{c.origin}{c.enabled ? "" : " · " + tr("deaktiviert")}</small></span>
                  </label>
                ))}
                {mayGrant && !connections.length && <p role="status" className="muted">{tr("Noch kein Dienst verbunden. Eine Remote-MCP-Verbindung legst du unter Einstellungen → Dienstzugänge an.")}</p>}
                {!mayGrant && <p role="status" className="muted">{tr("Mit festen Dienstquellen kann eine Routine keine Hintergrundfreigabe erhalten.")}</p>}
                {mayGrant && used.length === 0 && <p role="status" className="muted">{tr("Ohne Dienst kann Lumen nur berichten, aber nichts im Haus schalten.")}</p>}
                {used.length > 0 && (
                  <label className="routine-flow-choice">
                    <input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} />
                    <span>{tr("Ich erlaube den ausgewählten Routinen alle Werkzeuge dieses Dienstes im Hintergrund, auch Änderungen ohne offenen Chat.")}</span>
                  </label>
                )}
                {used.length > 0 && <small className="muted">{tr("Das Speichern der Freigabe beendet den Dienstzugriff gerade laufender Aufträge.")}</small>}
              </fieldset>
            )}
            {form.kind === "assistant" && !brief && services.length > 0 && (
              <fieldset>
                <legend>{tr("Dienstquellen für KI-Prüfungen")}</legend>
                <div className="routine-flow-list">
                  {services.map(service => (
                    <label className="routine-flow-choice" key={service.id}>
                      <input type="checkbox" checked={serviceIds.has(service.id)} onChange={event => { setServiceIds(toggled(serviceIds, service.id, event.target.checked)); onDirty(true); }} />
                      <span><strong>{service.title}</strong><small>{service.origin}</small></span>
                    </label>
                  ))}
                </div>
                <small className="muted">{tr("Nur ausgewählte, dauerhaft freigegebene Dienste. Routinen verwenden ausschließlich lesende Aktionen.")}</small>
              </fieldset>
            )}

            <h2>{tr("Ruhezeit")}</h2>
            <p className="muted">{quietText(quiet, external)} {tr("Du stellst sie unter Heute → Lumen bleibt dran ein.")}</p>
            {external && <p className="muted">{tr("Läuft die Routine noch, wenn das nächste Ereignis kommt, wird es abgelehnt. Nach sechs Starts in fünf Minuten pausiert Lumen kurz.")}</p>}
            {missing.length > 0 && <p role="status">{tr("Zum Speichern fehlt noch:")} {missing.map(tr).join(", ")}</p>}
          </div>
        )}

        {saved && (
          <div className="routine-flow-step">
            <h2>{tr(external ? "Mit deinem Haus verbinden" : "Gespeichert")}</h2>
            {!external && <p role="status">{tr(saved.enabled && saved.schedule_invalid ? "Zeitplan ungültig – bitte korrigieren. Die Routine startet erst wieder mit einem neuen Zeitplan." : saved.enabled ? "Die Routine ist aktiv." : "Die Routine ist gespeichert und pausiert.")} {saved.enabled && !saved.schedule_invalid && saved.next_run ? tr("Nächster Lauf: ") + new Date(saved.next_run).toLocaleString() : ""}</p>}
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
                      ? tr("Zuletzt angekommen:") + " " + (arrived.event || tr("Ereignis ohne Namen")) + " · " + tr(eventOutcomes[arrived.outcome] || arrived.outcome) + " · " + new Date(arrived.at).toLocaleTimeString()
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
          <dt>{tr("Start")}</dt><dd>{startText}</dd>
          <dt>{tr("Routine")}</dt><dd><strong>{form.name || tr("Noch ohne Namen")}</strong><span className="muted">{fixed ? tr(label(kinds, form.kind)) : brief ? tr(briefName) : form.prompt}</span></dd>
          <dt>{tr("Darf benutzen")}</dt><dd>{fixed ? tr("Nichts, fertiger Bericht ohne KI") : brief ? tr("Nur lesen, was neu ist") : used.length ? used.map(c => c.title).join(", ") : tr("Keinen Dienst im Hintergrund")}</dd>
          <dt>{tr("Ruhezeit")}</dt><dd>{quietText(quiet, external)}</dd>
          <dt>{tr("Stand")}</dt><dd>{tr(!saved ? "Noch nicht gespeichert" : !saved.enabled ? "Gespeichert, pausiert" : saved.schedule_invalid ? "Zeitplan ungültig – bitte korrigieren" : external ? (arrived ? "Aktiv, Ereignis angekommen" : "Aktiv, wartet auf ein Ereignis") : "Aktiv")}</dd>
        </dl>
      </aside>
    </section>
  );
}
