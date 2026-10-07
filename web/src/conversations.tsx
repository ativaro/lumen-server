import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { api, Task } from "./api";

export { Answer } from "./answer";
import { Answer } from "./answer";

export function ConversationHistory({ task }: { task: Task }) {
  const [rows, setRows] = useState<Task[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setRows([]);
    setError("");
    if (task.parent_id || task.rerun_of)
      api<Task[]>("/tasks/" + task.id + "/history")
        .then((r) => {
          if (active) setRows(r.filter((t) => t.id !== task.id));
        })
        .catch((e) => {
          if (active) setError(e.message);
        });
    return () => {
      active = false;
    };
  }, [task.id]);
  return (
    <>
      {error && <p role="alert">{error}</p>}
      {rows.map((row) => (
        <div className="conversation-turn" key={row.id}>
          <div className="user-message">{row.prompt}</div>
          <Answer text={row.result || ""} />
        </div>
      ))}
    </>
  );
}
export function RecentConversations({
  workspace,
  open,
}: {
  workspace: string;
  open: (task: Task) => void;
}) {
  const [rows, setRows] = useState<Task[]>([]),
    [next, setNext] = useState<string | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    setRows([]);
    setError("");
    api("/conversations?workspace=" + workspace)
      .then((r) => {
        if (active) {
          setRows(r.items);
          setNext(r.next);
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [workspace]);
  async function more() {
    setBusy(true);
    try {
      const r = await api(
        "/conversations?workspace=" + workspace + "&before=" + next,
      );
      setRows((old) => [
        ...old,
        ...r.items.filter((t: Task) => !old.some((o) => o.id === t.id)),
      ]);
      setNext(r.next);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section
      className="recent-conversations"
      aria-label={tr("Letzte Gespräche")}
    >
      {rows.length > 0 && <h3>{tr("Letzte Gespräche")}</h3>}
      {rows.map((row) => (
        <button
          className="list-row"
          key={row.id}
          onClick={async () => {
            try {
              open(await api("/tasks/" + row.id));
            } catch (e) {
              setError((e as Error).message);
            }
          }}
        >
          {row.title}
        </button>
      ))}
      {next && (
        <button disabled={busy} onClick={more}>
          {tr("Mehr laden")}
        </button>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
