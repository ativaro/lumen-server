import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { api, type Task } from "./api";

export function TaskHandoff({
  task,
  refresh,
}: {
  task: Task;
  refresh: () => Promise<void>;
}) {
  const [devices, setDevices] = useState<any[]>([]);
  const [history, setHistory] = useState<any[]>([]);
  const [target, setTarget] = useState("");
  const [checkpoint, setCheckpoint] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setTarget("");
    setCheckpoint("");
    setError("");
    Promise.all([api("/devices"), api("/tasks/" + task.id + "/handoffs")])
      .then(([d, h]) => {
        setDevices(d);
        setHistory(h);
      })
      .catch((e) => setError(e.message));
  }, [task.id, task.generation]);
  async function run(operation: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await operation();
      await refresh();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  const safe = ["completed", "paused", "interrupted"].includes(task.state);
  return (
    <details className="task-handoff">
      <summary>
        {tr("Ausführung ·")}{" "}
        {task.target === "server"
          ? tr("Server")
          : devices.find((d) => d.id === task.target)?.name || "Desktop"}{" "}
        {tr("· Stand")}
        {task.generation || 1}
      </summary>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {["running", "queued", "device_running", "waiting_device"].includes(
        task.state,
      ) && (
        <button
          disabled={busy}
          className="secondary"
          onClick={() => run(() => api("/tasks/" + task.id + "/pause", {}))}
        >
          {tr("Für Übergabe anhalten")}
        </button>
      )}
      {task.state === "pause_requested" && (
        <p>
          {tr(
            "Die laufende Ausführung wird angehalten. Erst danach ist eine Übergabe möglich.",
          )}
        </p>
      )}
      {safe && task.kind === "assistant" && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            run(() =>
              api("/tasks/" + task.id + "/handoff", {
                revision: task.revision,
                target,
                checkpoint,
                idempotency_key: crypto.randomUUID(),
              }),
            );
          }}
        >
          <p>
            {tr(
              "Bestätige, was die nächste Ausführung übernehmen soll. Bisherige Ergebnisse bleiben im Verlauf erhalten. Nur ausdrücklich angehängter Kontext wird an den Desktop übertragen.",
            )}
          </p>
          <label>
            {tr("Weiterarbeiten auf")}
            <select
              required
              value={target}
              onChange={(e) => setTarget(e.target.value)}
            >
              <option value="">{tr("Ziel wählen")}</option>
              {task.target !== "server" && (
                <option value="server">Lumen Server</option>
              )}
              {devices
                .filter(
                  (d) =>
                    !d.revoked &&
                    d.id !== task.target &&
                    d.capabilities?.includes("desktop") &&
                    d.capabilities?.includes("tasks"),
                )
                .map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            {tr("Bestätigter Zwischenstand")}
            <textarea
              required
              maxLength={20000}
              value={checkpoint}
              onChange={(e) => setCheckpoint(e.target.value)}
              placeholder={tr(
                "Was ist erledigt und was soll als Nächstes geschehen?",
              )}
            />
          </label>
          <button
            className="primary"
            disabled={busy || !target || !checkpoint.trim()}
          >
            {tr("Übergabe bestätigen")}
          </button>
        </form>
      )}
      {history.length > 0 && (
        <ol>
          {history.map((h) => (
            <li key={h.id}>
              <strong>
                {tr("Stand")}
                {h.generation} ·{" "}
                {h.target === "server"
                  ? tr("Server")
                  : devices.find((d) => d.id === h.target)?.name || "Desktop"}
              </strong>
              <p className="preserve-lines">{h.checkpoint}</p>
              {h.artifact_id && (
                <a href={"/api/files/" + h.artifact_id + "/content"}>
                  {tr("Vorherige Ergebnisdatei")}
                </a>
              )}
            </li>
          ))}
        </ol>
      )}
    </details>
  );
}
