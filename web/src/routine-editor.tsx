import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { eventOutcomes, type Action, type Routine } from "./routines";

type Connection = { id: string; revision: number; title: string; origin: string; enabled: boolean; routine_ids?: string[] };
type Choice = { id: string; title: string; origin?: string };

const steps = ["Aufgabe", "Start", "Dienste und Zeiten", "Abschluss"];
const kinds = [["summary", "Notizen überblicken"], ["backup_check", "Sicherungen prüfen"], ["household_check", "Haushaltsfristen prüfen"], ["assistant", "Lumen fragen"]];
const starts = [
  ["schedule", "Nach Zeitplan", "Zu einer festen Uhrzeit, täglich oder an bestimmten Tagen."],
  ["interval", "Regelmäßig nachsehen", "Lumen prüft in festen Abständen, ob etwas Aufmerksamkeit braucht."],
  ["document.changed", "Wenn sich eine Notiz ändert", "Startet nach einer Änderung an deinen Notizen."],
  ["file.created", "Wenn eine Datei hochgeladen wird", "Startet nach einer neuen Datei in Drive."],
  ["external", "Wenn dein Haus ein Ereignis meldet", "Ein Dienst wie Home Assistant schickt Lumen eine kleine Meldung."],
];
const templates = [
  ["Licht bei offener Tür", "Haustür", "Wenn die Haustür aufgeht, schalte das Flurlicht für fünf Minuten ein."],
  ["Waschmaschine fertig", "Waschmaschine fertig", "Wenn die Waschmaschine fertig ist, sag mir Bescheid und nenne die Laufzeit."],
  ["Fenster bei Regen", "Fenster bei Regen", "Wenn es regnet und ein Fenster offen ist, sag mir, welches."],
];
const toggled = (set: Set<string>, id: string, on: boolean) => { const next = new Set(set); if (on) next.add(id); else next.delete(id); return next; };

/** The one way to create or change a routine: task, start, services and times, then saving and, for events, connecting. */
export function RoutineEditor({ action, routine, initialKind, onDirty, onClose }: {
  action: Action; routine?: Routine; initialKind?: string; onDirty: (dirty: boolean) => void; onClose: (id?: string) => void;
}) {
  const cron = String(routine?.cron || "0 9 * * *").split(" ");
  const simple = /^\d+$/.test(cron[0]) && /^\d+$/.test(cron[1]) && cron[2] === "*" && cron[3] === "*" && ["*", "1-5", "1", "0"].includes(cron[4]);
  const [step, setStep] = useState(0);
  const [form, setForm] = useState({
    name: routine?.name ?? "", kind: routine?.kind ?? initialKind ?? "summary", prompt: routine?.prompt ?? "",
    trigger: routine?.trigger ?? "schedule", interval: String(routine?.interval_minutes ?? 1440),
    at: simple ? cron[1].padStart(2, "0") + ":" + cron[0].padStart(2, "0") : "09:00", days: simple ? cron[4] : "*",
    custom: !!routine && !simple, cron: routine?.cron ?? "0 9 * * *",
    timezone: routine?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
    quiet: !routine ? "night" : routine.quiet_start === routine.quiet_end ? "none" : routine.quiet_start === 22 && routine.quiet_end === 7 ? "night" : "custom",
    quietStart: String(routine?.quiet_start ?? 22), quietEnd: String(routine?.quiet_end ?? 7),
  });
  const [sources, setSources] = useState(new Set(routine?.source_ids ?? []));
  const [serviceIds, setServiceIds] = useState(new Set((routine?.service_refs ?? []).map(ref => ref.id)));
  const [notes, setNotes] = useState<Choice[]>([]);
  const [services, setServices] = useState<Choice[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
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
  const mayGrant = form.kind === "assistant" && serviceIds.size === 0;
  const used = mayGrant ? connections.filter(c => chosen.has(c.id)) : [];
  const quiet = form.quiet === "none" ? [0, 0] : form.quiet === "night" ? [22, 7] : [Number(form.quietStart), Number(form.quietEnd)];
  const body = () => {
    const [hour, minute] = form.at.split(":").map(Number);
    return {
      name: form.name.trim(), kind: form.kind, prompt: form.prompt.trim(), trigger: form.trigger,
      interval_minutes: Number(form.interval), cron: form.custom ? form.cron : `${minute} ${hour} * * ${form.days}`,
      timezone: form.timezone, quiet_start: quiet[0], quiet_end: quiet[1],
      source_ids: form.kind === "household_check" ? [] : [...sources], service_ids: form.kind === "assistant" ? [...serviceIds] : [],
    };
  };
  const ready = [
    form.name.trim() !== "" && (form.kind !== "assistant" || form.prompt.trim() !== ""),
    form.trigger !== "schedule" || form.custom || /^\d\d:\d\d$/.test(form.at),
    (used.length === 0 || consent) && quiet.every(hour => Number.isInteger(hour) && hour >= 0 && hour <= 23),
  ];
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

  const choice = (name: string, value: string, label: string, hint: string, key: "trigger" | "quiet") => (
    <label className="routine-flow-choice" key={value}>
      <input type="radio" name={name} checked={form[key] === value} onChange={() => set({ [key]: value })} />
      <span><strong>{tr(label)}</strong><small>{tr(hint)}</small></span>
    </label>
  );
  return (
    <section className="routine-flow" aria-labelledby="routine-flow-title">
      <div className="routine-flow-main">
        <div>
          <p className="eyebrow">{tr(routine ? "ROUTINEN · BEARBEITEN" : "ROUTINEN · NEUE ROUTINE")}</p>
          <h1 id="routine-flow-title">{routine ? routine.name : tr("Neue Routine")}</h1>
          <p className="muted">{tr(routine ? "Im letzten Schritt entscheidest du, ob die Routine nach dem Speichern aktiv ist." : "Vier kurze Schritte an einem Ort: was Lumen tun soll, wann, womit, und ob alles funktioniert.")}</p>
        </div>
        <nav className="routine-flow-steps" aria-label={tr("Schritte")}>
          {steps.map((label, index) => (
            <button key={label} type="button" aria-current={step === index ? "step" : undefined}
              disabled={busy || (saved ? index !== 3 : ready.slice(0, index).includes(false))} onClick={() => setStep(index)}>
              <small>{tr("Schritt")} {index + 1}{step > index || (saved && index < 3) ? " · " + tr("erledigt") : ""}</small>
              <strong>{tr(label)}</strong>
            </button>
          ))}
        </nav>

        {step === 0 && (
          <div className="routine-flow-step">
            <h2>{tr("Was soll Lumen tun?")}</h2>
            <label>{tr("Name")}
              <input value={form.name} maxLength={100} required onChange={event => set({ name: event.target.value })} placeholder={tr("Mein täglicher Überblick")} />
            </label>
            <label>{tr("Aufgabe")}
              <select value={form.kind} onChange={event => set({ kind: event.target.value })}>
                {kinds.map(([value, label]) => <option key={value} value={value}>{tr(label)}</option>)}
              </select>
            </label>
            <label>{tr("Anweisung an Lumen")}
              <textarea value={form.prompt} maxLength={20000} rows={4} onChange={event => set({ prompt: event.target.value })}
                placeholder={tr("Was soll Lumen prüfen oder erledigen?")} />
            </label>
            {!routine && (
              <div className="routine-flow-templates">
                <small className="muted">{tr("Vorlagen für dein Haus")}</small>
                <div>
                  {templates.map(([label, title, text]) => (
                    <button key={label} type="button" className="secondary"
                      onClick={() => set({ name: tr(title), prompt: tr(text), kind: "assistant", trigger: "external", quiet: "none" })}>{tr(label)}</button>
                  ))}
                </div>
              </div>
            )}
            {form.kind !== "household_check" && notes.length > 0 && (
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
          </div>
        )}

        {step === 1 && (
          <div className="routine-flow-step">
            <h2>{tr("Wann soll sie starten?")}</h2>
            <fieldset>
              <legend>{tr("Start")}</legend>
              {starts.map(([value, label, hint]) => choice("routine-flow-start", value, label, hint, "trigger"))}
            </fieldset>
            {form.trigger === "schedule" && (
              <div className="routine-flow-fields">
                <label>{tr("Uhrzeit")}<input type="time" value={form.at} disabled={form.custom} onChange={event => set({ at: event.target.value })} /></label>
                <label>{tr("An welchen Tagen?")}
                  <select value={form.days} disabled={form.custom} onChange={event => set({ days: event.target.value })}>
                    <option value="*">{tr("Jeden Tag")}</option><option value="1-5">{tr("Montag bis Freitag")}</option>
                    <option value="1">{tr("Montags")}</option><option value="0">{tr("Sonntags")}</option>
                  </select>
                </label>
                <label>{tr("Zeitzone")}<input value={form.timezone} onChange={event => set({ timezone: event.target.value })} /></label>
                <details open={form.custom}>
                  <summary>{tr("Erweiterter Zeitplan")}</summary>
                  <label className="routine-flow-choice"><input type="checkbox" checked={form.custom} onChange={event => set({ custom: event.target.checked })} /><span>{tr("Eigene Cron-Regel verwenden")}</span></label>
                  <input aria-label={tr("Cron-Regel")} value={form.cron} disabled={!form.custom} onChange={event => set({ cron: event.target.value })} />
                </details>
              </div>
            )}
            {form.trigger === "interval" && (
              <label>{tr("Abstand regelmäßiger Prüfungen")}
                <select value={form.interval} onChange={event => set({ interval: event.target.value })}>
                  <option value="1440">{tr("Täglich")}</option><option value="60">{tr("Stündlich")}</option><option value="15">{tr("Alle 15 Minuten")}</option>
                </select>
              </label>
            )}
            {external && <p className="muted">{tr("Was das Haus meldet, ist für Lumen nur Information. Was zu tun ist, steht allein in der Anweisung. Adresse und Schlüssel bekommst du im letzten Schritt.")}</p>}
          </div>
        )}

        {step === 2 && (
          <div className="routine-flow-step">
            <h2>{tr("Womit darf sie arbeiten, und wann nicht?")}</h2>
            {form.kind === "assistant" && (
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
            {form.kind === "assistant" && services.length > 0 && (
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
            <fieldset>
              <legend>{tr("Ruhezeit")}</legend>
              {choice("routine-flow-quiet", "none", external ? "Rund um die Uhr reagieren" : "Keine Ruhezeit", external ? "Sinnvoll für Tür, Alarm oder Wasser." : "Die Routine darf zu jeder Stunde laufen.", "quiet")}
              {choice("routine-flow-quiet", "night", "Zwischen 22 und 7 Uhr nicht", external ? "Ereignisse in dieser Zeit werden abgelehnt und nicht nachgeholt." : "Läufe in dieser Zeit werden auf 7 Uhr verschoben.", "quiet")}
              {choice("routine-flow-quiet", "custom", "Eigene Zeiten", "Volle Stunden, von und bis.", "quiet")}
              {form.quiet === "custom" && (
                <div className="routine-flow-fields">
                  <label>{tr("Ruhezeit ab (Stunde)")}<input type="number" min={0} max={23} value={form.quietStart} onChange={event => set({ quietStart: event.target.value })} /></label>
                  <label>{tr("Ruhezeit bis (Stunde)")}<input type="number" min={0} max={23} value={form.quietEnd} onChange={event => set({ quietEnd: event.target.value })} /></label>
                </div>
              )}
            </fieldset>
            {external && <p className="muted">{tr("Läuft die Routine noch, wenn das nächste Ereignis kommt, wird es abgelehnt. Nach sechs Starts in fünf Minuten pausiert Lumen kurz.")}</p>}
          </div>
        )}

        {step === 3 && !saved && (
          <div className="routine-flow-step">
            <h2>{tr("Speichern")}</h2>
            <p className="muted">{tr(external ? "Beim Speichern legt Lumen die Routine an, speichert die Freigaben und erzeugt Adresse und Schlüssel für dein Haus." : "Beim Speichern legt Lumen die Routine an und speichert die Freigaben.")}</p>
            {!external && (
              <div className="routine-flow-check">
                <div><span><strong>{tr("Nächste Termine")}</strong><small>{tr("So würde die Routine mit diesen Angaben starten.")}</small></span>
                  <button type="button" className="secondary" disabled={busy} onClick={() => action(async () =>
                    setPreview((await api<{ next_runs: string[] }>("/routines/preview", body())).next_runs))}>{tr("Termine prüfen")}</button></div>
                {preview.length > 0 && <p role="status">{preview.map(time => new Date(time).toLocaleString()).join(" · ")}</p>}
              </div>
            )}
          </div>
        )}

        {step === 3 && saved && (
          <div className="routine-flow-step">
            <h2>{tr(external ? "Mit deinem Haus verbinden" : "Gespeichert")}</h2>
            {!external && <p role="status">{tr(saved.enabled ? "Die Routine ist aktiv." : "Die Routine ist gespeichert und pausiert.")} {saved.enabled && saved.next_run ? tr("Nächster Lauf: ") + new Date(saved.next_run).toLocaleString() : ""}</p>}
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
                if (step > 0) setStep(step - 1);
                else if (!created.current || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) onClose(routine?.id);
              }}>{tr(step === 0 ? "Abbrechen" : "Zurück")}</button>
              {step < 3
                ? <button type="button" className="primary" disabled={!ready[step]} onClick={() => setStep(step + 1)}>{tr("Weiter")}</button>
                : <span className="routine-flow-save">
                  <button type="button" className="secondary" disabled={busy || ready.includes(false)} onClick={() => void save(false)}>{tr("Nur speichern, pausiert")}</button>
                  <button type="button" className="primary" disabled={busy || ready.includes(false)} onClick={() => void save(true)}>{tr("Speichern und aktivieren")}</button>
                </span>}
            </>}
        </div>
      </div>

      <aside className="routine-flow-summary" aria-label={tr("Zusammenfassung")}>
        <p className="eyebrow">{tr("SO LÄUFT ES AB")}</p>
        <dl>
          <dt>{tr("Start")}</dt><dd>{tr(starts.find(([value]) => value === form.trigger)![1])}</dd>
          <dt>{tr("Routine")}</dt><dd><strong>{form.name || tr("Noch ohne Namen")}</strong><span className="muted">{form.prompt}</span></dd>
          <dt>{tr("Darf benutzen")}</dt><dd>{used.length ? used.map(c => c.title).join(", ") : tr("Keinen Dienst im Hintergrund")}</dd>
          <dt>{tr("Ruhezeit")}</dt><dd>{quiet[0] === quiet[1] ? tr("Keine") : quiet[0] + "–" + quiet[1] + " " + tr("Uhr")}</dd>
          <dt>{tr("Stand")}</dt><dd>{tr(!saved ? "Noch nicht gespeichert" : !saved.enabled ? "Gespeichert, pausiert" : external ? (arrived ? "Aktiv, Ereignis angekommen" : "Aktiv, wartet auf ein Ereignis") : "Aktiv")}</dd>
        </dl>
      </aside>
    </section>
  );
}
