import { useEffect, useRef, useState } from "react";
import { Check, Copy, KeyRound } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type Action = (fn: () => Promise<unknown>) => Promise<void>;
type Connection = { id: string; revision: number; title: string; origin: string; enabled: boolean; routine_ids?: string[] };
type Routine = { id: string; revision: number; enabled: boolean; event_key: boolean; event_last?: { at: string; event: string; outcome: string } | null };

const steps = ["Aufgabe", "Dienste", "Zeiten", "Verbinden"];
const templates = [
  ["Licht bei offener Tür", "Haustür", "Wenn die Haustür aufgeht, schalte das Flurlicht für fünf Minuten ein."],
  ["Waschmaschine fertig", "Waschmaschine fertig", "Wenn die Waschmaschine fertig ist, sag mir Bescheid und nenne die Laufzeit."],
  ["Fenster bei Regen", "Fenster bei Regen", "Wenn es regnet und ein Fenster offen ist, sag mir, welches."],
];
/** What the last event did, in the words of the status line. */
export const eventOutcomes: Record<string, string> = {
  started: "Lauf gestartet",
  duplicate: "Bereits bekannt, kein zweiter Lauf",
  closed: "Abgelehnt: Routine ist pausiert",
  busy: "Abgelehnt: Routine lief noch",
  quiet: "Abgelehnt: Ruhezeit",
  burst: "Abgelehnt: zu viele Starts in kurzer Zeit",
  budget: "Abgelehnt: KI-Budget ausgeschöpft",
  invalid: "Abgelehnt: Meldung nicht lesbar",
  too_large: "Abgelehnt: Meldung zu groß",
};

/** The guided setup of a routine that reacts to an outside event: task, services, times, connection. */
export function RoutineEventSetup({ action, onClose }: { action: Action; onClose: () => void }) {
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [connections, setConnections] = useState<Connection[]>([]);
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [consent, setConsent] = useState(false);
  const [quiet, setQuiet] = useState(false);
  const [busy, setBusy] = useState(false);
  const [routine, setRoutine] = useState<Routine | null>(null);
  const [secret, setSecret] = useState<{ url: string; token: string } | null>(null);
  const [copied, setCopied] = useState("");
  const [tested, setTested] = useState("");
  // The last event that came from outside; Lumen's own test run says nothing about the sender's side.
  const [arrived, setArrived] = useState<Routine["event_last"]>(null);
  const created = useRef("");

  useEffect(() => {
    api<Connection[]>("/services/mcp").then(setConnections, () => setConnections([]));
  }, []);
  // The connection check: what the last event from the house did.
  useEffect(() => {
    if (!secret) return;
    const timer = setInterval(() => {
      void api<Routine[]>("/routines").then(rows => {
        const current = rows.find(row => row.id === created.current);
        if (current) setRoutine(current);
        if (current?.event_last && current.event_last.event !== "testereignis") setArrived(current.event_last);
      }, () => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [secret]);

  const used = connections.filter(c => chosen.has(c.id));
  const ready = [name.trim() !== "" && prompt.trim() !== "", chosen.size === 0 || consent, true];
  const slug = "lumen_" + (name.toLowerCase().replace(/ä/g, "ae").replace(/ö/g, "oe").replace(/ü/g, "ue").replace(/ß/g, "ss")
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "ereignis");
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
  const connect = () => {
    setBusy(true);
    return action(async () => {
      if (!created.current) {
        const made = await api<Routine>("/routines", {
          name: name.trim(), kind: "assistant", prompt: prompt.trim(), trigger: "external",
          quiet_start: quiet ? 22 : 0, quiet_end: quiet ? 7 : 0,
          timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        });
        created.current = made.id;
      }
      const id = created.current;
      if (chosen.size) {
        for (const c of await api<Connection[]>("/services/mcp")) {
          const ids = c.routine_ids ?? [];
          if (chosen.has(c.id) && !ids.includes(id))
            await api(`/services/mcp/${c.id}/routines`, { revision: c.revision, ids: [...ids, id], allow_tools: true }, "PUT");
        }
      }
      const find = async () => (await api<Routine[]>("/routines")).find(row => row.id === id)!;
      let current = await find();
      if (!current.enabled) {
        await api("/routines/" + id, { enabled: true, revision: current.revision }, "PATCH");
        current = await find();
      }
      const key = await api<{ url: string; token: string }>("/routines/" + id + "/event-key", { revision: current.revision }, "POST");
      setRoutine({ ...current, event_key: true });
      setSecret(key);
      setStep(3);
    }).finally(() => setBusy(false));
  };

  const last = arrived;
  return (
    <section className="routine-event-setup" aria-labelledby="routine-event-setup-title">
      <div className="routine-event-main">
        <div>
          <p className="eyebrow">{tr("ROUTINEN · NEUE ROUTINE")}</p>
          <h1 id="routine-event-setup-title">{tr("Auf ein Ereignis reagieren")}</h1>
          <p className="muted">{tr("Vier kurze Schritte an einem Ort. Am Ende siehst du, ob die Meldung aus deinem Haus wirklich ankommt.")}</p>
        </div>
        <nav className="routine-event-steps" aria-label={tr("Schritte")}>
          {steps.map((label, index) => (
            <button key={label} type="button" aria-current={step === index ? "step" : undefined}
              disabled={busy || (secret ? index !== 3 : index === 3 || ready.slice(0, index).includes(false))}
              onClick={() => setStep(index)}>
              <small>{tr("Schritt")} {index + 1}{step > index || (secret && index < 3) ? " · " + tr("erledigt") : ""}</small>
              <strong>{tr(label)}</strong>
            </button>
          ))}
        </nav>

        {step === 0 && (
          <div className="routine-event-step">
            <h2>{tr("Was soll passieren?")}</h2>
            <label>{tr("Name")}
              <input value={name} maxLength={100} required onChange={event => setName(event.target.value)} placeholder={tr("Haustür")} />
            </label>
            <label>{tr("Anweisung an Lumen")}
              <textarea value={prompt} maxLength={20000} rows={4} required onChange={event => setPrompt(event.target.value)}
                placeholder={tr("Was soll Lumen tun, wenn das Ereignis eintrifft?")} />
            </label>
            <div className="routine-event-templates">
              <small className="muted">{tr("Vorlagen")}</small>
              <div>
                {templates.map(([label, title, text]) => (
                  <button key={label} type="button" className="secondary" onClick={() => { setName(tr(title)); setPrompt(tr(text)); }}>{tr(label)}</button>
                ))}
              </div>
            </div>
            <p className="muted">{tr("Was das Haus meldet, ist für Lumen nur Information. Was zu tun ist, steht allein in dieser Anweisung.")}</p>
          </div>
        )}

        {step === 1 && (
          <div className="routine-event-step">
            <h2>{tr("Womit darf Lumen dabei handeln?")}</h2>
            <p className="muted">{tr("Wähle die verbundenen Dienste, die diese Routine ohne offenes Gespräch benutzen darf.")}</p>
            {connections.map(c => (
              <label className="routine-event-choice" key={c.id}>
                <input type="checkbox" checked={chosen.has(c.id)} disabled={!c.enabled} onChange={event => {
                  const checked = event.target.checked;
                  setChosen(previous => { const value = new Set(previous); if (checked) value.add(c.id); else value.delete(c.id); return value; });
                }} />
                <span><strong>{c.title}</strong><small>{c.origin}{c.enabled ? "" : " · " + tr("deaktiviert")}</small></span>
              </label>
            ))}
            {!connections.length && <p role="status">{tr("Noch kein Dienst verbunden. Eine Remote-MCP-Verbindung legst du unter Einstellungen → Dienstzugänge an.")}</p>}
            {chosen.size === 0 && <p role="status" className="muted">{tr("Ohne Dienst kann Lumen nur berichten, aber nichts im Haus schalten.")}</p>}
            {chosen.size > 0 && (
              <label className="routine-event-choice">
                <input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} />
                <span>{tr("Ich erlaube den ausgewählten Routinen alle Werkzeuge dieses Dienstes im Hintergrund, auch Änderungen ohne offenen Chat.")}</span>
              </label>
            )}
            {chosen.size > 0 && <p className="muted">{tr("Das Speichern der Freigabe beendet den Dienstzugriff gerade laufender Aufträge.")}</p>}
          </div>
        )}

        {step === 2 && (
          <div className="routine-event-step">
            <h2>{tr("Wann darf sie reagieren?")}</h2>
            <fieldset>
              <legend>{tr("Ruhezeit")}</legend>
              <label className="routine-event-choice">
                <input type="radio" name="routine-event-quiet" checked={!quiet} onChange={() => setQuiet(false)} />
                <span><strong>{tr("Rund um die Uhr reagieren")}</strong><small>{tr("Sinnvoll für Tür, Alarm oder Wasser.")}</small></span>
              </label>
              <label className="routine-event-choice">
                <input type="radio" name="routine-event-quiet" checked={quiet} onChange={() => setQuiet(true)} />
                <span><strong>{tr("Zwischen 22 und 7 Uhr nicht reagieren")}</strong><small>{tr("Ereignisse in dieser Zeit werden abgelehnt und nicht nachgeholt.")}</small></span>
              </label>
            </fieldset>
            <p className="muted">{tr("Läuft die Routine noch, wenn das nächste Ereignis kommt, wird es abgelehnt. Nach sechs Starts in fünf Minuten pausiert Lumen kurz.")}</p>
          </div>
        )}

        {step === 3 && secret && (
          <div className="routine-event-step">
            <h2>{tr("Mit deinem Haus verbinden")}</h2>
            <div className="routine-event-secrets">
              <div className="secret-once"><strong>{tr("Adresse")}</strong><code>{secret.url}</code>
                <button type="button" className="secondary" onClick={() => copy("url", secret.url)}><Copy size={16} />{tr(copied === "url" ? "Kopiert" : "Kopieren")}</button></div>
              <div className="secret-once"><strong>{tr("Schlüssel · nur jetzt sichtbar")}</strong><code>{secret.token}</code>
                <button type="button" className="secondary" onClick={() => copy("token", secret.token)}><Copy size={16} />{tr(copied === "token" ? "Kopiert" : "Kopieren")}</button></div>
            </div>
            <div className="routine-event-snippet">
              <div><span>{tr("Fertiger Eintrag für Home Assistant (configuration.yaml und secrets.yaml)")}</span>
                <button type="button" className="secondary" onClick={() => copy("snippet", snippet)}><Copy size={16} />{tr(copied === "snippet" ? "Kopiert" : "Kopieren")}</button></div>
              <pre>{snippet}</pre>
            </div>
            <div className="routine-event-check">
              <div>
                <span><strong>{tr("Verbindung prüfen")}</strong><small>{tr("Löse das Ereignis im Haus aus. Diese Anzeige aktualisiert sich von selbst.")}</small></span>
                <button type="button" className="secondary" disabled={busy || !routine} onClick={() => {
                  setBusy(true);
                  void action(async () => {
                    const result = await api<{ outcome: string }>("/routines/" + routine!.id + "/event-test", { revision: routine!.revision }, "POST");
                    setTested(result.outcome);
                  }).finally(() => setBusy(false));
                }}>{tr("Routine jetzt einmal ausführen")}</button>
              </div>
              <p role="status" className={last ? undefined : "muted"}>
                {last && last.outcome === "started" && <Check size={16} aria-hidden="true" />}
                {last
                  ? tr("Zuletzt angekommen:") + " " + (last.event || tr("Ereignis ohne Namen")) + " · " + tr(eventOutcomes[last.outcome] || last.outcome) + " · " + new Date(last.at).toLocaleTimeString()
                  : tr("Noch nichts angekommen. Lumen wartet auf das erste Ereignis.")}
              </p>
              {tested && <p role="status">{tr("Testlauf:")} {tr(eventOutcomes[tested] || tested)}. {tr("Er führt die Anweisung wirklich aus, auch im Haus.")}</p>}
            </div>
          </div>
        )}

        <div className="routine-event-actions">
          {secret
            ? <button type="button" className="primary" onClick={onClose}>{tr("Fertig, zur Übersicht")}</button>
            : <>
              <button type="button" className="secondary" disabled={busy} onClick={() => (step === 0 ? onClose() : setStep(step - 1))}>{tr(step === 0 ? "Abbrechen" : "Zurück")}</button>
              {step < 2
                ? <button type="button" className="primary" disabled={!ready[step]} onClick={() => setStep(step + 1)}>{tr("Weiter")}</button>
                : <button type="button" className="primary" disabled={busy || ready.includes(false)} onClick={() => void connect()}><KeyRound size={17} />{tr("Routine anlegen und verbinden")}</button>}
            </>}
        </div>
      </div>

      <aside className="routine-event-summary" aria-label={tr("Zusammenfassung")}>
        <p className="eyebrow">{tr("SO LÄUFT ES AB")}</p>
        <dl>
          <dt>{tr("Auslöser")}</dt><dd>{tr("Dein Haus meldet ein Ereignis.")}</dd>
          <dt>{tr("Routine")}</dt><dd><strong>{name || tr("Noch ohne Namen")}</strong><span className="muted">{prompt}</span></dd>
          <dt>{tr("Darf benutzen")}</dt><dd>{used.length ? used.map(c => c.title).join(", ") : tr("Keinen Dienst, nur berichten")}</dd>
          <dt>{tr("Reagiert")}</dt><dd>{tr(quiet ? "Nicht zwischen 22 und 7 Uhr" : "Rund um die Uhr")}</dd>
          <dt>{tr("Verbindung")}</dt><dd>{tr(!secret ? "Noch nicht eingerichtet" : last ? "Geprüft: Ereignis angekommen" : "Eingerichtet, noch kein Ereignis")}</dd>
        </dl>
      </aside>
    </section>
  );
}
