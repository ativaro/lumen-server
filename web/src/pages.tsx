import { tr } from "./i18n";
import {clockLabel} from "./code-clock-editor";
import { useEffect, useState, useRef } from "react";
import {
  Plus,
  X,
  Folder,
  Clock,
  Trash2,
  Copy,
  KeyRound,
} from "lucide-react";
import { api, states } from "./api";
import { Empty, PageTitle } from "./ui";
import { RoutineEventSetup, eventOutcomes } from "./routine-event-setup";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export { Documents } from "./knowledge";
export { Files } from "./files";
export { Devices } from "./devices";
export { Backups } from "./backups";
export function Routines({
  canCreate,
  action,
  initialKind,
  openCode,
  onDirty,
}: {
  canCreate: boolean;
  action: Action;
  initialKind?: string;
  openCode?: (id:string)=>void;
  onDirty: (dirty: boolean) => void;
}) {
  const [editorOpen, setEditorOpen] = useState(Boolean(initialKind));
  const [dirty, setDirty] = useState(false);
  const editor = useRef<HTMLDialogElement>(null);
  const keySheet = useRef<HTMLDialogElement>(null);
  const [eventSetup, setEventSetup] = useState(false);
  const [eventKey, setEventKey] = useState<{ routine: any; url?: string; token?: string } | null>(null);
  useEffect(() => {
    const dialog = keySheet.current;
    if (eventKey && dialog && !dialog.open) dialog.showModal();
    else if (!eventKey) dialog?.close();
  }, [eventKey]);
  function closeEditor() {
    if (dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    editor.current?.querySelector("form")?.reset();
    setEditorOpen(false); setDirty(false); setEditing(null); setPreview([]);
  }
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => {
    const dialog = editor.current;
    if (editorOpen && dialog && !dialog.open) dialog.showModal();
    else if (!editorOpen) dialog?.close();
  }, [editorOpen]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const scheduleLabel = (routine: any) => {
    if(routine.code_plan?.clock)return clockLabel(routine.code_plan);
    if (routine.trigger === "document.changed") return tr("Bei einer geänderten Notiz");
    if (routine.trigger === "file.created") return tr("Bei einer neuen Datei");
    if (routine.trigger === "external") return tr("Bei einem externen Ereignis");
    if (routine.trigger !== "schedule") return tr("Alle ") + routine.interval_minutes + tr(" Minuten");
    const [minute, hour, day, month, weekday] = String(routine.cron).split(" ");
    const days: Record<string, string> = { "*": "Täglich", "1-5": "Montag bis Freitag", "1": "Montags", "0": "Sonntags" };
    if (/^\d+$/.test(minute) && /^\d+$/.test(hour) && day === "*" && month === "*" && days[weekday])
      return tr(days[weekday]) + ", " + hour.padStart(2, "0") + ":" + minute.padStart(2, "0") + " · " + routine.timezone;
    return tr("Erweiterter Zeitplan") + " · " + routine.cron + " · " + routine.timezone;
  };
  const [preview, setPreview] = useState<string[]>([]);
  const [services, setServices] = useState<any[]>([]);
  const [editing, setEditing] = useState<any>(null),
    [notes, setNotes] = useState<any[]>([]),
    [history, setHistory] = useState<any>(null);
  const schedule = String(editing?.cron || "0 9 * * *").split(" ");
  const simple =
    /^\d+$/.test(schedule[0]) &&
    /^\d+$/.test(schedule[1]) &&
    schedule[2] === "*" &&
    schedule[3] === "*" &&
    ["*", "1-5", "1", "0"].includes(schedule[4]);
  const body = (form: HTMLFormElement) => {
    const { at, days, custom, ...data } = Object.fromEntries(new FormData(form));
    const [hour, minute] = String(at).split(":").map(Number);
    return {
      ...data,
      source_ids: new FormData(form).getAll("source_ids"),
      service_ids: new FormData(form).getAll("service_ids"),
      ...(editing ? { revision: editing.revision } : {}),
      interval_minutes: Number(data.interval_minutes),
      quiet_start: Number(data.quiet_start),
      quiet_end: Number(data.quiet_end),
      cron: custom
        ? String(data.cron)
        : `${minute} ${hour} * * ${days}`,
    };
  };
  const [rows, setRows] = useState<any[]>([]);
  const load = async () =>
    setRows(await api("/routines"));
  useEffect(() => {
    action(async () => {
      await load();
      setNotes(await api("/documents?kind=note&ai_only=true"));
      setServices(
        (await api("/services")).filter((s: any) => s.always_on),
      );
    });
    setEditing(null);
    setHistory(null);
  }, []);
  if (eventSetup)
    return <RoutineEventSetup action={action} onClose={() => { setEventSetup(false); void action(load); }} />;
  return (
    <>
      <PageTitle eyebrow={tr("WIEDERKEHRENDE ARBEIT")} title={tr("Routinen")}>
        <button disabled={!canCreate} onClick={() => setEventSetup(true)}><KeyRound size={17}/>{tr("Auf ein Ereignis reagieren")}</button>
        <button className="primary" disabled={!canCreate} onClick={() => { setEditing(null); setPreview([]); setEditorOpen(true); }}><Plus size={17}/>{tr("Neue Routine")}</button>
      </PageTitle>
      <p className="muted">{tr("Routinen lassen Lumen für dich mitdenken. Änderungsauslöser reagieren auf neue Notizen oder Dateien. Ein Heartbeat prüft regelmäßig, ob neue relevante Funde oder Fristen Aufmerksamkeit brauchen. Unveränderte Funde bleiben still; neue Hinweise erscheinen in Lumen Notification.")}</p>
      <dialog ref={editor} className="routine-editor" aria-label={tr(editing ? "Routine anpassen" : "Routine anlegen")}
        onCancel={event => { event.preventDefault(); closeEditor(); }}>
      <div className="routine-editor-close"><button aria-label={tr("Schließen")} onClick={closeEditor}><X size={20}/></button></div>
      <section className="panel form-panel">
        <h2>
          {editing ? tr("Routine anpassen") : tr("Regelmäßig für dich da")}
        </h2>
        <p>
          {tr(
            "Eine Routine läuft mit deinen Rechten. Neue Ergebnisse erscheinen hier und auf verbundenen Geräten.",
          )}
        </p>
        <form
          key={editing?.id || "new"}
          className="form-grid"
          onChange={() => setDirty(true)}
          onSubmit={(e) => {
            e.preventDefault();
            const f = e.currentTarget;
            action(async () => {
              await api(
                editing ? "/routines/" + editing.id : "/routines",
                body(f),
                editing ? "PUT" : "POST",
              );
              setEditing(null);
              setPreview([]);
              f.reset();
              setDirty(false); setEditorOpen(false);
              await load();
            });
          }}
        >
          <label>
            {tr("Name")}
            <input
              name="name"
              defaultValue={editing?.name || ""}
              placeholder={tr("Mein täglicher Überblick")}
              required
              maxLength={100}
            />
          </label>
          <label>
            {tr("Aufgabe")}
            <select name="kind" defaultValue={editing?.kind || initialKind}>
              <option value="summary">{tr("Notizen überblicken")}</option>
              <option value="backup_check">{tr("Sicherungen prüfen")}</option>
              <option value="household_check">
                {tr("Haushaltsfristen prüfen")}
              </option>
              <option value="assistant">{tr("Lumen fragen")}</option>
            </select>
          </label>
          <label>
            {tr("Auslöser")}
            <select name="trigger" defaultValue={editing?.trigger}>
              <option value="interval">{tr("Regelmäßig nachsehen (Heartbeat)")}</option>
              <option value="schedule">{tr("Zeitplan")}</option>
              <option value="document.changed">{tr("Notiz geändert")}</option>
              <option value="file.created">{tr("Datei hochgeladen")}</option>
              <option value="external">{tr("Externes Ereignis")}</option>
            </select>
          </label>
          <label>
            {tr("Abstand regelmäßiger Prüfungen")}
            <select
              name="interval_minutes"
              defaultValue={editing?.interval_minutes}
            >
              <option value="1440">{tr("Täglich")}</option>
              <option value="60">{tr("Stündlich")}</option>
              <option value="15">{tr("Alle 15 Minuten")}</option>
            </select>
          </label>
          <label>
            {tr("Uhrzeit")}
            <input
              name="at"
              type="time"
              defaultValue={
                simple
                  ? schedule[1].padStart(2, "0") +
                    ":" +
                    schedule[0].padStart(2, "0")
                  : "09:00"
              }
              required
            />
          </label>
          <label>
            {tr("An welchen Tagen?")}
            <select name="days" defaultValue={simple ? schedule[4] : "*"}>
              <option value="*">{tr("Jeden Tag")}</option>
              <option value="1-5">{tr("Montag bis Freitag")}</option>
              <option value="1">{tr("Montags")}</option>
              <option value="0">{tr("Sonntags")}</option>
            </select>
          </label>
          <details className="full" open={editing && !simple}>
            <summary>{tr("Erweiterter Zeitplan")}</summary>
            <label className="check">
              <input
                type="checkbox"
                name="custom"
                defaultChecked={editing && !simple}
              />
              {tr("Eigene Cron-Regel verwenden")}
            </label>
            <input
              aria-label={tr("Cron-Regel")}
              name="cron"
              defaultValue={editing?.cron || "0 9 * * *"}
            />
          </details>
          <label>
            {tr("Zeitzone")}
            <input
              name="timezone"
              defaultValue={
                editing?.timezone ||
                Intl.DateTimeFormat().resolvedOptions().timeZone
              }
            />
          </label>
          <label>
            {tr("Ruhezeit ab (Stunde)")}
            <input
              name="quiet_start"
              type="number"
              min={0}
              max={23}
              defaultValue={editing?.quiet_start ?? 22}
            />
          </label>
          <label>
            {tr("Ruhezeit bis (Stunde)")}
            <input
              name="quiet_end"
              type="number"
              min={0}
              max={23}
              defaultValue={editing?.quiet_end ?? 7}
            />
          </label>
          <label className="full">
            {tr("Anweisung")}
            <textarea
              name="prompt"
              defaultValue={editing?.prompt || ""}
              placeholder={tr("Was soll Lumen prüfen?")}
              maxLength={20000}
            />
          </label>
          <label className="full">
            {tr("Quellen")}
            <select
              multiple
              name="source_ids"
              size={Math.min(5, Math.max(2, notes.length))}
              defaultValue={editing?.source_ids || []}
            >
              {notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </select>
            <small>
              {tr(
                "Ohne Auswahl berücksichtigt der Notizbericht die für Lumen freigegebenen Notizen dieses Projekts. Sicherungsprüfungen bleiben auf deinen privaten Bereich beschränkt.",
              )}
            </small>
          </label>
          {!!services.length && (
            <label className="full">
              {tr("Dienstquellen für KI-Prüfungen")}
              <select
                aria-label={tr("Dienstquellen für KI-Prüfungen")}
                name="service_ids"
                multiple
                size={Math.min(5, Math.max(2, services.length))}
                defaultValue={(editing?.service_refs || []).map(
                  (r: any) => r.id,
                )}
              >
                {services.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} · {s.origin}
                  </option>
                ))}
              </select>
              <small>
                {tr(
                  "Nur ausgewählte, dauerhaft freigegebene Dienste. Routinen verwenden ausschließlich lesende Aktionen.",
                )}
              </small>
            </label>
          )}
          {editing && (
            <p className="full muted">
              {tr(
                "Änderungen pausieren die Routine. Prüfe die Vorschau und aktiviere sie anschließend wieder.",
              )}
            </p>
          )}
          <button className="primary" disabled={!canCreate}>
            <Plus size={17} />
            {editing ? tr("Änderungen speichern") : tr("Routine anlegen")}
          </button>
          <button
            type="button"
            onClick={(e) => {
              const form = e.currentTarget.form;
              if (form && form.reportValidity())
                action(async () =>
                  setPreview(
                    (await api("/routines/preview", body(form))).next_runs,
                  ),
                );
            }}
          >
            {tr("Termine prüfen")}
          </button>
          {editing && (
            <button
              type="button"
              onClick={() => {
                closeEditor();
              }}
            >
              {tr("Bearbeiten abbrechen")}
            </button>
          )}
          {preview.length > 0 && (
            <p className="full muted" role="status">
              {tr("Nächste Prüftermine:")}{" "}
              {preview.map((t) => new Date(t).toLocaleString()).join(" · ")}
            </p>
          )}
        </form>
      </section>
      </dialog>
      <dialog ref={keySheet} className="routine-editor" aria-labelledby="routine-event-key-title"
        onCancel={event => { event.preventDefault(); setEventKey(null); }}>
        <div className="routine-editor-close"><button aria-label={tr("Schließen")} onClick={() => setEventKey(null)}><X size={20}/></button></div>
        {eventKey && (
          <section className="panel form-panel">
            <h2 id="routine-event-key-title">{tr("Externes Ereignis")} · {eventKey.routine.name}</h2>
            <p>{tr("Ein Dienst außerhalb von Lumen, zum Beispiel Home Assistant, startet diese Routine mit einer kleinen Meldung. Die Meldung ist für Lumen nur Information. Was zu tun ist, steht allein in der Anweisung der Routine.")}</p>
            {eventKey.token ? (
              <>
                <div className="secret-once"><strong>{tr("Adresse")}</strong><code>{eventKey.url}</code><button className="secondary" onClick={() => action(() => navigator.clipboard.writeText(eventKey.url!))}><Copy size={16}/>{tr("Kopieren")}</button></div>
                <div className="secret-once"><strong>{tr("Schlüssel")}</strong><code>{eventKey.token}</code><button className="secondary" onClick={() => action(() => navigator.clipboard.writeText(eventKey.token!))}><Copy size={16}/>{tr("Kopieren")}</button></div>
                <p role="status">{tr("Der Schlüssel wird nur jetzt angezeigt. Lumen speichert nur einen Prüfwert. Trage ihn nur in dem Dienst ein, der diese Routine starten soll.")}</p>
                <details>
                  <summary>{tr("Beispiel für Home Assistant")}</summary>
                  <pre>{`rest_command:\n  lumen_ereignis:\n    url: "${eventKey.url}"\n    method: POST\n    headers:\n      authorization: "Bearer ${tr("DEIN-SCHLÜSSEL")}"\n    content_type: "application/json"\n    payload: '{"event":"haustuer_offen","data":{"zustand":"{{ states(''binary_sensor.haustuer'') }}"}}'`}</pre>
                </details>
              </>
            ) : (
              <p role="status">{tr(eventKey.routine.event_key ? "Ein Schlüssel ist eingerichtet. Er lässt sich nicht erneut anzeigen; bei Bedarf einen neuen erzeugen." : "Noch kein Schlüssel eingerichtet. Ohne Schlüssel startet kein Ereignis diese Routine.")}</p>
            )}
            <p className="muted">{tr("Lumen nimmt eine Meldung nur an, wenn die Routine aktiv ist. In der Ruhezeit, während eines laufenden Durchlaufs, nach sechs Starts in fünf Minuten und bei ausgeschöpftem KI-Budget wird sie abgelehnt und nicht nachgeholt. Eine Meldung darf höchstens 4.096 Bytes groß sein.")}</p>
            <div className="form-grid">
              <button className="primary" disabled={!eventKey.routine.can_write} onClick={() => action(async () => {
                const r = eventKey.routine;
                if (r.event_key && !confirm(tr("Neuen Schlüssel erzeugen? Der bisherige gilt dann nicht mehr."))) return;
                const made = await api("/routines/" + r.id + "/event-key", { revision: r.revision }, "POST");
                setEventKey({ routine: { ...r, event_key: true }, url: made.url, token: made.token });
                await load();
              })}><KeyRound size={17}/>{tr(eventKey.routine.event_key ? "Schlüssel erneuern" : "Schlüssel erzeugen")}</button>
              {eventKey.routine.event_key && (
                <button disabled={!eventKey.routine.can_write} onClick={() => action(async () => {
                  if (!confirm(tr("Schlüssel entziehen? Ereignisse starten diese Routine dann nicht mehr."))) return;
                  await api("/routines/" + eventKey.routine.id + "/event-key", undefined, "DELETE");
                  setEventKey({ routine: { ...eventKey.routine, event_key: false } });
                  await load();
                })}>{tr("Schlüssel entziehen")}</button>
              )}
            </div>
          </section>
        )}
      </dialog>
      <section className="panel routine-list">
        {rows.length ? (
          rows.map((r) => (
            <div className="list-row" key={r.id}>
              <Clock />
              <span>
                <strong>{r.name}</strong>
                {r.project_error && <small role="status">{tr(r.project_error)}</small>}
                <small>
                  {r.enabled ? tr("Aktiv") : tr("Pausiert")} ·{" "}
                  {scheduleLabel(r)}
                </small>
                <small>
                  Server ·{" "}
                  {r.enabled
                    ? (r.trigger === "external" && !r.code_plan?.clock ? tr(r.event_key ? "Wartet auf ein Ereignis" : "Wartet auf ein Ereignis · noch kein Schlüssel") + (r.event_last ? " · " + tr("Letztes Ereignis:") + " " + tr(eventOutcomes[r.event_last.outcome] || r.event_last.outcome) + ", " + new Date(r.event_last.at).toLocaleString() : "") : r.next_run ? tr("Nächster Lauf: ") + new Date(r.next_run).toLocaleString() : tr("Kein weiterer automatischer Start"))
                    : tr("Kein geplanter Lauf")}
                </small>
              </span>
              <button
                disabled={!r.can_write||!!r.code_plan?.steps&&!r.code_entry_id}
                onClick={() => {
                  if(r.code_plan?.steps&&r.code_entry_id){openCode?.(r.code_entry_id);return;}
                  setEditing(r);
                  setPreview([]);
                  setEditorOpen(true);
                }}
              >
                {tr("Bearbeiten")}
              </button>
              {r.trigger === "external" && (
                <button disabled={!r.can_write} onClick={() => setEventKey({ routine: r })}>
                  <KeyRound size={17} />
                  {tr("Ereignisadresse")}
                </button>
              )}
              <button
                onClick={() =>
                  action(async () =>
                    setHistory({
                      name: r.name,
                      runs: await api("/routines/" + r.id + "/history"),
                      findings: await api("/routines/" + r.id + "/findings"),
                    }),
                  )
                }
              >
                {tr("Verlauf")}
              </button>
              <button
                className="secondary"
                disabled={!r.can_write}
                onClick={() =>
                  action(async () => {
                    await api(
                      "/routines/" + r.id,
                      { enabled: !r.enabled, revision: r.revision },
                      "PATCH",
                    );
                    await load();
                  })
                }
              >
                {r.enabled ? tr("Pausieren") : tr("Aktivieren")}
              </button>
              <button
                aria-label={tr("Routine löschen")}
                disabled={!r.can_write}
                onClick={() =>
                  action(async () => {
                    if (confirm(tr("Routine löschen?"))) {
                      await api("/routines/" + r.id, undefined, "DELETE");
                      await load();
                    }
                  })
                }
              >
                <Trash2 size={17} />
              </button>
            </div>
          ))
        ) : (
          <Empty
            icon={Clock}
            title={tr("Dein Rhythmus. Deine Regeln.")}
            text={tr(
              "Neue Routinen starten pausiert. Aktiviere sie, wenn alles passt.",
            )}
          />
        )}
      </section>
      {history && (
        <section className="panel">
          <div className="section-title">
            <h2>{history.name}</h2>
            <button
              aria-label={tr("Verlauf schließen")}
              onClick={() => setHistory(null)}
            >
              <X />
            </button>
          </div>
          {history.findings.map((f: any) => (
            <article key={f.key}>
              <h3>{f.title}</h3>
              <p>{f.detail}</p>
              {f.due && (
                <small>
                  {tr("Fällig:")}
                  {new Date(f.due).toLocaleString()}
                </small>
              )}
            </article>
          ))}
          {history.runs.length === 0 && <p>{tr("Noch keine Ausführung.")}</p>}
          {history.runs.map((run: any) => (
            <div className="list-row" key={run.id}>
              <span>
                {new Date(run.created).toLocaleString()} ·{" "}
                {tr(states[run.state]) || run.state}
                {run.error && <small>{run.error}</small>}
              </span>
              {run.artifact_id && (
                <a href={"/api/files/" + run.artifact_id + "/content"}>
                  {tr("Ergebnis")}
                </a>
              )}
            </div>
          ))}
        </section>
      )}
    </>
  );
}
export { SettingsPage } from "./settings";
