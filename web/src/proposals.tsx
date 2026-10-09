import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { Check, X, FilePenLine, Brain } from "lucide-react";
import { api } from "./api";

type Change = {
  id: string;
  document_id: string | null;
  operation: "remember" | "forget";
  title: string;
  body: string;
  before: { title?: string; body?: string; kind?: string };
  state: string;
  expired: boolean;
  applied_automatically: boolean;
};
export function TaskChanges({
  taskId,
  writable,
}: {
  taskId: string;
  writable: boolean;
}) {
  const [rows, setRows] = useState<Change[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState("");
  useEffect(() => {
    let active = true;
    const load = () =>
      api<Change[]>("/tasks/" + taskId + "/proposals")
        .then((data) => {
          if (active) {
            setRows(data);
            setError("");
          }
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    load();
    const timer = window.setInterval(load, 4000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [taskId]);
  const decide = async (row: Change, approve: boolean) => {
    setBusy(row.id);
    setError("");
    try {
      await api(
        "/proposals/" + row.id + (approve ? "/approve" : ""),
        approve ? {} : undefined,
        approve ? "POST" : "DELETE",
      );
      setRows(await api("/tasks/" + taskId + "/proposals"));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  return (
    <section className="proposals" aria-label={tr("Änderungsvorschläge")}>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {rows.map((row) => (
        <article className="panel" key={row.id}>
          <div className="section-title">
            <h3>
              {row.document_id ? (
                <FilePenLine size={18} />
              ) : (
                <Brain size={18} />
              )}{" "}
              {row.operation === "forget" ? tr("Erinnerung vergessen") : row.document_id
                ? tr(
                    row.before.kind === "memory"
                      ? "Erinnerung aktualisieren"
                      : "Notiz überarbeiten",
                  )
                : tr("Für Lumen merken")}
            </h3>
            <small>
              {row.state === "applied"
                ? tr(row.applied_automatically ? "Durch Sammlungsfreigabe übernommen" : "Übernommen")
                : row.state === "undone" ? tr("Rückgängig gemacht") : row.state === "revoked"
                  ? tr("Abgelehnt")
                  : row.expired
                    ? tr("Abgelaufen")
                    : tr("Wartet auf deine Freigabe")}
            </small>
          </div>
          {row.document_id && (
            <details>
              <summary>
                {tr("Bisher:")}
                {row.before.title}
              </summary>
              <p className="proposal-text">{row.before.body}</p>
            </details>
          )}
          <h4>{row.title}</h4>
          <p className="proposal-text">{row.body}</p>
          {row.state === "applied" && row.before.kind === "note" && writable && <button disabled={!!busy}
            onClick={async () => {
              setBusy(row.id); setError("");
              try { await api("/proposals/"+row.id+"/undo", {}); setRows(await api("/tasks/"+taskId+"/proposals")); }
              catch (e) { setError((e as Error).message); }
              finally { setBusy(""); }
            }}>{tr("Änderung rückgängig machen")}</button>}
          {row.state === "pending" && !row.expired && writable && (
            <div className="inline-actions">
              <button
                className="primary"
                disabled={!!busy}
                onClick={() => decide(row, true)}
              >
                <Check size={16} />
                {tr(row.operation === "forget" ? "Erinnerung vergessen" : "Genau so übernehmen")}
              </button>
              <button disabled={!!busy} onClick={() => decide(row, false)}>
                <X size={16} />
                {tr("Ablehnen")}
              </button>
            </div>
          )}
        </article>
      ))}
    </section>
  );
}
