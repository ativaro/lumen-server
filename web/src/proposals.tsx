import { tr, locale } from "./i18n";
import { useEffect, useState } from "react";
import { Check, X, FilePenLine, Brain } from "lucide-react";
import { api } from "./api";
import { DECIDED } from "./task-steps";
import "./proposal-review.css";

export type Change = {
  id: string;
  document_id: string | null;
  operation: "remember" | "forget";
  title: string;
  body: string;
  /** `kind` of the memory: what the proposal sets (`memory_meta`), else what the entry is (`before.memory_kind`). */
  memory_meta?: { kind?: string };
  before: { chat?: object; title?: string; body?: string; kind?: string; memory_kind?: string; revision?: number; decision?: {action: string; at: string}; review?: { reason: string; audience_expanded?: boolean; targets: {id: string; title: string; revision: number}[] } };
  created: string;
  task_id: string;
  state: string;
  expired: boolean;
  applied_automatically: boolean;
};

/** Both texts of a long change, without the lines they start and end with but for two beside the change; null when the
 * whole texts are short enough to stand there.
 * by lines only, so a long text without line ends still stands whole. */
function around(before: string, after: string): [string, string] | null {
  if (Math.max(before.length, after.length) <= 1500) return null;
  const a = before.split("\n"), b = after.split("\n"), most = Math.min(a.length, b.length);
  let head = 0, tail = 0;
  while (head < most && a[head] === b[head]) head++;
  while (tail < most - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  const from = Math.max(0, head - 2), cut = Math.max(0, tail - 2);
  if (!from && !cut) return null;
  const part = (lines: string[]) =>
    [...(from ? ["…"] : []), ...lines.slice(from, lines.length - cut), ...(cut ? ["…"] : [])].join("\n");
  return [part(a), part(b)];
}

/** The one card of a proposal, wherever it is decided: at its task and in „Gedächtnis-Einträge prüfen“. Why a decision
 * failed stands on the card itself, until the next decision on it. */
export function ChangeCards({ rows, writable, navigation, decided }: {
  rows: Change[];
  writable: boolean;
  navigation: boolean;
  /** Reload after a decision that went through. */
  decided: (done: "allowed" | "declined" | "undone") => Promise<void>;
}) {
  const [busy, setBusy] = useState(""),
    [failed, setFailed] = useState({ id: "", text: "" }),
    [whole, setWhole] = useState("");
  const act = async (row: Change, done: "allowed" | "declined" | "undone") => {
    setBusy(row.id);
    setFailed({ id: "", text: "" });
    try {
      await api(
        "/proposals/" + row.id + (done === "allowed" ? "/approve" : done === "undone" ? "/undo" : ""),
        done === "declined" ? undefined : {},
        done === "declined" ? "DELETE" : "POST",
      );
      await decided(done);
    } catch (e) {
      setFailed({ id: row.id, text: (e as Error).message });
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      {rows.map((row) => {
        const guide = (row.memory_meta?.kind ?? row.before.memory_kind) === "solution";
        const part = row.operation === "forget" ? null : around(row.before.body ?? "", row.body);
        const [before, after] = part && whole !== row.id ? part : [row.before.body, row.body];
        return <article className="panel" key={row.id}>
          <div className="section-title">
            <h3>
              {row.document_id ? (
                <FilePenLine size={18} />
              ) : (
                <Brain size={18} />
              )}{" "}
              {row.operation === "forget" ? tr(guide ? "Anleitung vergessen" : "Gedächtnis-Eintrag vergessen") : row.document_id
                ? tr(
                    guide ? "Anleitung ändern" : row.before.kind === "memory"
                      ? "Gedächtnis-Eintrag aktualisieren"
                      : "Notiz überarbeiten",
                  )
                : tr(guide ? "Anleitung speichern" : "Für Lumen merken")}
            </h3>
            <small>
              {row.state === "applied"
                ? tr(row.applied_automatically ? "Durch Sammlungsfreigabe übernommen" : "Übernommen")
                : row.state === "undone" ? tr("Zurückgenommen") : row.state === "revoked"
                  ? tr("Abgelehnt")
                  : row.expired
                    ? tr("Abgelaufen")
                    : tr("Wartet auf deine Erlaubnis")}
            </small>
          </div>
          {row.before.review?.audience_expanded && row.state === "pending" && <p role="note">
            {tr("Diese Änderung wird für weitere Personen sichtbar. Prüfe den Inhalt vor der Übernahme.")}{" "}
            {navigation && !row.before.chat ? <a href={"/?document=" + row.document_id}>{row.before.title}</a> : <span>{row.before.title}</span>}
          </p>}
          <div className="proposal-comparison" aria-label={tr("Was würde passieren?")}>
            <section><span className="proposal-eyebrow">{tr("Bisher")}</span>
              <h4>{row.before.title || tr("Noch kein Eintrag")}</h4>
              <p className="proposal-text">{before || "—"}</p></section>
            <section><span className="proposal-eyebrow">{tr(row.state === "applied" ? "Übernommene Fassung" : "Vorgeschlagene Fassung")}</span>
              <h4>{row.title}</h4><p className="proposal-text">{row.operation === "forget" ? tr("Eintrag wird vergessen") : after}</p></section>
          </div>
          {part && <button type="button" className="text-button" onClick={() => setWhole(whole === row.id ? "" : row.id)}>
            {tr(whole === row.id ? "Nur die Änderung zeigen" : "Ganzen Text zeigen")}
          </button>}
          <details className="proposal-history"><summary>{tr("Warum ist das so?")}</summary>
            {row.before.review?.reason && <><strong>{tr("Begründung des Vorschlags")}</strong><p>{row.before.review.reason}</p></>}
            <p>{tr("Erstellt")}: {new Date(row.created).toLocaleString(locale())}</p>
            {row.before.decision && <p>{tr("Letzte Entscheidung")}: {new Date(row.before.decision.at).toLocaleString(locale())}</p>}
            <p>{tr("Ausgangsfassung")}: {row.before.revision ?? "—"}</p>
            {navigation ? <a href={"/?task=" + row.task_id}>{tr("Ursprünglichen Auftrag öffnen")}</a> : <p>{tr("Ursprung: dieser Durchlauf")}</p>}
            {!!row.before.review?.targets.length && <><h4>{tr("Das gehört zusammen")}</h4>
              {row.before.review.targets.map(target => <p key={target.id}>{navigation ? <a href={"/?document=" + target.id}>{target.title}</a> : <span>{target.title}</span>} · {tr("Fassung")} {target.revision}</p>)}
              {!navigation && <p className="muted">{tr("Verknüpfte Notizen kannst du in Lumen Notes öffnen.")}</p>}
              <p className="muted">{tr("Verknüpfungen, keine Kopien. Die Freigaben der Originale bleiben unverändert.")}</p></>}
          </details>
          {failed.id === row.id && <p className="error" role="alert">{failed.text}</p>}
          {row.state === "applied" && row.before.kind === "note" && writable && !row.before.chat && <button type="button" disabled={!!busy}
            onClick={() => act(row, "undone")}>{tr("Änderung zurücknehmen")}</button>}
          {row.state === "pending" && !row.expired && writable && (
            <div className="inline-actions">
              <button
                type="button"
                className="primary"
                disabled={!!busy}
                onClick={() => act(row, "allowed")}
              >
                <Check size={16} />
                {tr("Einmal erlauben")}
              </button>
              <button type="button" disabled={!!busy} onClick={() => act(row, "declined")}>
                <X size={16} />
                {tr("Ablehnen")}
              </button>
            </div>
          )}
        </article>;
      })}
    </>
  );
}

export function TaskChanges({
  taskId,
  writable,
  navigation = true,
  changed,
  at,
  waiting,
}: {
  taskId: string;
  writable: boolean;
  navigation?: boolean;
  /** Called after a decision changed the stored entry (applied or undone). */
  changed?: () => void;
  /** For a page that reads on its events anyway (a chat with many answers): the card reads when this changes, and
   *  has no clock of its own. */
  at?: string;
  /** A change of this run waits for her and only these cards would show it: where this session may read none of them
   *  (a device without the right), it says that something waits, as `TaskSteps` does. */
  waiting?: boolean;
}) {
  const [rows, setRows] = useState<Change[]>([]),
    [error, setError] = useState(""),
    [read, setRead] = useState(false);
  useEffect(() => {
    let active = true;
    const load = () =>
      api<Change[]>("/tasks/" + taskId + "/proposals")
        .then((data) => {
          if (active) {
            setRows(data);
            setError("");
            setRead(true);
          }
        })
        .catch((e) => {
          // A window or device that may not read proposals here is no failure of this page.
          if (!active) return;
          setRead(true);
          setError(e.status === 403 ? "" : e.message);
        });
    load();
    const timer = at === undefined ? window.setInterval(load, 4000) : undefined;
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [taskId, at]);
  return (
    <section className="proposals" aria-label={tr("Änderungsvorschläge")}>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {waiting && read && !rows.length && !error && <p role="status">{tr("Wartet auf deine Erlaubnis im Browser oder am Handy")}</p>}
      <ChangeCards rows={rows} writable={writable} navigation={navigation} decided={async (done) => {
        setRows(await api("/tasks/" + taskId + "/proposals"));
        window.dispatchEvent(new Event(DECIDED));
        if (done !== "declined") changed?.();
      }} />
    </section>
  );
}
