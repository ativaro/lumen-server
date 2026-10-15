import { locale, tr } from "./i18n";

export type AutomationState = {
  enabled: boolean;
  revision: number;
  next_run: string;
  user_id: string;
  project_error: string;
};

export function ProjectAutomation({
  operation,
  fixedOperation = false,
  interval,
  schedule,
  locked,
  readOnly,
  busy,
  dirty,
  hasGoal,
  change,
  toggle,
}: {
  operation: "analysis" | "research";
  fixedOperation?: boolean;
  interval: number;
  schedule: AutomationState | null;
  locked: boolean;
  readOnly: boolean;
  busy: boolean;
  dirty: boolean;
  hasGoal: boolean;
  change: (patch: { operation?: "analysis" | "research"; interval_minutes?: number }) => void;
  toggle: (enabled: boolean) => void;
}) {
  return (
    <section className="lp-automation" aria-label={tr(fixedOperation ? "Wiederholung" : "Automation")}>
      <h3>{tr(fixedOperation ? "Wiederholung" : "Automation")}</h3>
      <fieldset className="lp-fields" disabled={locked || busy}>
        <label>
          {tr("Ausführen als")}
          <select
            disabled={fixedOperation}
            value={operation}
            onChange={(event) => change({ operation: event.target.value as "analysis" | "research" })}
          >
            <option value="analysis">{tr("Analyse")}</option>
            <option value="research">{tr("Recherche")}</option>
          </select>
        </label>
        <label>
          {tr("Wiederholung")}
          <select
            value={interval}
            onChange={(event) => change({ interval_minutes: Number(event.target.value) })}
          >
            <option value={60}>{tr("Alle 60 Minuten")}</option>
            <option value={1440}>{tr("Alle 24 Stunden")}</option>
            <option value={10080}>{tr("Alle 7 Tage")}</option>
            {![60, 1440, 10080].includes(interval) && (
              <option value={interval}>
                {interval} {tr("Minuten")}
              </option>
            )}
          </select>
        </label>
      </fieldset>
      <label className="lp-check">
        <input
          type="checkbox"
          checked={schedule?.enabled || false}
          disabled={readOnly || busy || dirty || (!schedule?.enabled && (locked || !hasGoal))}
          onChange={(event) => toggle(event.target.checked)}
        />
        {tr("Automatisch ausführen")}
      </label>
      <p className="muted" role="status">
        {schedule?.enabled
          ? tr("Nächster Lauf") + ": " + new Date(schedule.next_run).toLocaleString(locale())
          : tr("Pausiert")}
      </p>
      {schedule?.project_error && (
        <p role="status" className="lp-context-note">
          {tr(schedule.project_error)}
        </p>
      )}
      <small>
        {tr("Beim Aktivieren wird dein Lumen-Zugang verwendet. Änderungen pausieren die Automation.")}
      </small>
      <small>{tr("Höchstens 24 automatische Läufe pro Tag für dein Konto.")}</small>
    </section>
  );
}
