import { useEffect, useRef, useState } from "react";
import {
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  Star,
  Trash2,
  Undo2,
  Plus,
  RefreshCw,
  Check,
} from "lucide-react";
import { tr, locale } from "./i18n";
import { VaultWorker } from "./vault-client";
const labels: Record<string, string> = {
  Title: "Titel",
  UserName: "Benutzername",
  Password: "Passwort / Token",
  URL: "Webseite",
  Notes: "Notizen",
  LumenCollection: "Sammlung",
};
type Reveal = { timer?: ReturnType<typeof setTimeout> };
export function VaultEntry({
  id,
  chatText,
  worker,
  writable,
  busy,
  dirty,
  save,
  flag,
  purge,
}: {
  id: string;
  chatText?: string;
  worker: VaultWorker;
  writable: boolean;
  busy: boolean;
  dirty: (dirty: boolean) => void;
  save: (id: string | null, fields: Record<string, string>) => Promise<void>;
  flag: (id: string, key: string, value: boolean) => Promise<void>;
  /** Only for an entry that lies in the bin. */
  purge?: () => void;
}) {
  const [fields, setFields] = useState<Record<string, string>>({
      Title: chatText === undefined ? "" : tr("Aus dem Chat"),
      UserName: "",
      Password: "",
      URL: "",
      Notes: chatText ?? "",
      ...(chatText === undefined ? {} : { LumenHidden: "1" }),
      LumenCollection: "",
      LumenType: chatText === undefined ? "login" : "note",
    }),
    [loaded, setLoaded] = useState(id === "new"),
    [editing, setEditing] = useState(id === "new"),
    [error, setError] = useState(""),
    [shown, setShown] = useState<string[]>([]),
    [copied, setCopied] = useState(""),
    [meta, setMeta] = useState({ modified: "", history: 0 });
  const reveals = useRef(new Map<string, Reveal>());
  const view = useRef(0);
  useEffect(() => {
    setShown([]);
    const pending = reveals.current;
    return () => {
      // Ends every copy started for this entry, mode or mounted view.
      view.current++;
      for (const request of pending.values()) clearTimeout(request.timer);
      pending.clear();
    };
  }, [id, worker, editing]);
  useEffect(() => {
    let live = true;
    if (id !== "new")
      worker
        .call("get", id)
        .then((v) => {
          if (live) {
            setFields(v.fields);
            setMeta(v);
            setLoaded(true);
          }
        })
        .catch(() => {
          if (live) setError(tr("Eintrag konnte nicht geladen werden."));
        });
    return () => {
      live = false;
    };
  }, [id]);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(""), 4000);
    return () => clearTimeout(timer);
  }, [copied]);
  const change = (key: string, value: string) => {
    setFields({ ...fields, [key]: value });
    dirty(true);
  };
  const copy = async (key: string) => {
    const current = view.current;
    try {
      const value = editing ? fields[key] || "" : await worker.call<string>("field", id, key);
      // Another entry or mode is shown now: its secret must not land in the clipboard.
      if (view.current !== current) return;
      await navigator.clipboard.writeText(value);
      if (view.current === current) setCopied(key);
    } catch {
      if (view.current === current) setError(tr("Kopieren wurde vom Browser nicht erlaubt."));
    }
  };
  function hide(key: string) {
    const request = reveals.current.get(key);
    if (!request) return;
    clearTimeout(request.timer);
    reveals.current.delete(key);
    setShown(keys => keys.filter(k => k !== key));
    if (!editing) setFields(fields => ({...fields, [key]: "••••••••••••"}));
  }
  async function reveal(key: string) {
    if (reveals.current.has(key)) { hide(key); return; }
    const request: Reveal = {};
    reveals.current.set(key, request);
    try {
      const value = !editing ? await worker.call<string>("field", id, key) : undefined;
      if (reveals.current.get(key) !== request) return;
      if (value !== undefined)
        setFields(fields => ({...fields, [key]: value}));
      setShown(keys => [...keys, key]);
      request.timer = setTimeout(() => {
        if (reveals.current.get(key) === request) hide(key);
      }, 10000);
    } catch {
      if (reveals.current.get(key) !== request) return;
      reveals.current.delete(key);
      setError(tr("Eintrag konnte nicht geladen werden."));
    }
  }
  if (!loaded)
    return <p role="status">{error || tr("Eintrag wird geladen …")}</p>;
  const keys = [
    ...new Set([
      "URL",
      "UserName",
      "Password",
      "Notes",
      ...Object.keys(fields).filter(
        (k) =>
          !["Title", "LumenCollection"].includes(k) && !k.startsWith("Lumen"),
      ),
    ]),
  ];
  return (
    <>
      <div className="vault-detail-heading">
        <div className="vault-emblem">
          <KeyRound size={30} />
        </div>
        <span>
          <h2>{fields.Title || tr("Neuer Eintrag")}</h2>
          <p>{fields.LumenCollection || tr("Dein geschützter Eintrag")}</p>
        </span>
        {id !== "new" && (
          <button
            className="icon-button"
            disabled={!writable}
            aria-label={tr("Favorit umschalten")}
            aria-pressed={fields.LumenFavorite === "1"}
            onClick={() =>
              void flag(id, "LumenFavorite", fields.LumenFavorite !== "1")
            }
          >
            <Star />
          </button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {fields.LumenConflict === "1" && (
        <div className="vault-notice">
          <p>
            {tr(
              "Konfliktkopie: Vergleiche diesen Eintrag mit dem ursprünglichen Eintrag. Beide Werte bleiben erhalten.",
            )}
          </p>
          <button
            disabled={!writable}
            onClick={() => void flag(id, "LumenConflict", false)}
          >
            <Check size={16} />
            {tr("Als geprüft markieren")}
          </button>
        </div>
      )}
      <form
        className="vault-fields"
        onSubmit={(e) => {
          e.preventDefault();
          if (editing && writable) void save(id === "new" ? null : id, fields);
        }}
      >
        {editing && (
          <>
            <label>
              {tr("Titel")}
              <input
                required
                maxLength={1024}
                value={fields.Title || ""}
                onChange={(e) => change("Title", e.target.value)}
                disabled={!writable}
              />
            </label>
            <label>
              {tr("Art")}
              <select
                value={fields.LumenType || "login"}
                onChange={(e) => change("LumenType", e.target.value)}
                disabled={!writable}
              >
                <option value="login">{tr("Anmeldung")}</option>
                <option value="token">{tr("API-Token")}</option>
                <option value="note">{tr("Sichere Notiz")}</option>
              </select>
            </label>
            <label>
              {tr("Sammlung")}
              <input
                maxLength={1024}
                value={fields.LumenCollection || ""}
                onChange={(e) => change("LumenCollection", e.target.value)}
                disabled={!writable}
              />
            </label>
          </>
        )}
        <label className="vault-visibility">
          <input
            type="checkbox"
            checked={fields.LumenHidden === "1"}
            disabled={!editing || !writable || busy}
            onChange={(e) => change("LumenHidden", e.target.checked ? "1" : "0")}
          />
          {tr("Für Lumen nicht freigeben")}
        </label>
        <small>{tr("Ausgeblendet: Lumen sieht weder diesen Eintrag noch seinen Namen. Sonst erlaubst du jede Verwendung einzeln.")}</small>
        {keys
          .filter((key) => editing || fields[key])
          .map((key) => {
            const secret = !["URL", "UserName", "Notes"].includes(key);
            return (
              <label key={key}>
                {tr(labels[key] || key)}
                <span className="vault-value">
                  {key === "Notes" ? (
                    <textarea
                      aria-label={tr(labels[key] || key)}
                      rows={4}
                      readOnly={!editing}
                      maxLength={16384}
                      value={fields[key] || ""}
                      onChange={(e) => change(key, e.target.value)}
                      disabled={editing && !writable}
                    />
                  ) : (
                    <input
                      aria-label={tr(labels[key] || key)}
                      type={
                        secret && !shown.includes(key) ? "password" : "text"
                      }
                      autoComplete="off"
                      spellCheck={false}
                      readOnly={!editing}
                      maxLength={16384}
                      value={fields[key] || ""}
                      onChange={(e) => change(key, e.target.value)}
                      disabled={editing && !writable}
                    />
                  )}
                  {secret && (
                    <button
                      type="button"
                      aria-label={tr(
                        shown.includes(key)
                          ? "Wert verbergen"
                          : "Wert anzeigen",
                      )}
                      disabled={busy}
                      onClick={() => void reveal(key)}
                    >
                      {shown.includes(key) ? (
                        <EyeOff size={19} />
                      ) : (
                        <Eye size={19} />
                      )}
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label={tr("Kopieren") + ": " + tr(labels[key] || key)}
                    disabled={busy}
                    onClick={() => void copy(key)}
                  >
                    {copied === key ? <Check size={19} /> : <Copy size={19} />}
                  </button>
                </span>
              </label>
            );
          })}
        {copied && (
          <small role="status">
            {tr("Kopiert. Der Browser verwaltet die Zwischenablage.")}
          </small>
        )}
        {editing && (
          <div className="vault-inline">
            <button
              type="button"
              disabled={!writable}
              onClick={() => {
                const data = crypto.getRandomValues(new Uint8Array(24));
                change(
                  "Password",
                  btoa(String.fromCharCode(...data))
                    .replaceAll("+", "-")
                    .replaceAll("/", "_"),
                );
              }}
            >
              <RefreshCw size={16} />
              {tr("Passwort erzeugen")}
            </button>
            <button
              type="button"
              disabled={!writable}
              onClick={() => {
                const key = prompt(tr("Name des zusätzlichen Feldes"));
                if (
                  key &&
                  key.length <= 128 &&
                  !key.startsWith("Lumen") &&
                  !Object.hasOwn(fields, key)
                )
                  change(key, "");
              }}
            >
              <Plus size={16} />
              {tr("Zusätzliches Feld")}
            </button>
          </div>
        )}
        <div className="vault-detail-actions">
          {editing ? (
            <>
              <button className="primary" disabled={!writable}>
                {tr("Verschlüsselt speichern")}
              </button>
              {id !== "new" && (
                <button
                  type="button"
                  onClick={() => {
                    void worker
                      .call("get", id)
                      .then((v) => {
                        setFields(v.fields);
                        dirty(false);
                        setEditing(false);
                        setShown([]);
                      })
                      .catch(() =>
                        setError(tr("Eintrag konnte nicht geladen werden.")),
                      );
                  }}
                >
                  {tr("Abbrechen")}
                </button>
              )}
            </>
          ) : (
            <button
              className="primary"
              type="button"
              disabled={!writable}
              onClick={() =>
                void worker
                  .call("get", id, true)
                  .then((v) => {
                    setFields(v.fields);
                    setShown([]);
                    setEditing(true);
                  })
                  .catch(() =>
                    setError(tr("Eintrag konnte nicht geladen werden.")),
                  )
              }
            >
              {tr("Bearbeiten")}
            </button>
          )}
          {id !== "new" && (
            <button
              type="button"
              disabled={!writable}
              onClick={() =>
                void flag(id, "LumenTrash", fields.LumenTrash !== "1")
              }
            >
              {fields.LumenTrash === "1" ? (
                <Undo2 size={18} />
              ) : (
                <Trash2 size={18} />
              )}{" "}
              {tr(
                fields.LumenTrash === "1"
                  ? "Wiederherstellen"
                  : "In den Papierkorb",
              )}
            </button>
          )}
          {purge && (
            <button type="button" disabled={!writable} onClick={purge}>
              <Trash2 size={18} /> {tr("Endgültig löschen")}
            </button>
          )}
        </div>
      </form>
      {id !== "new" && (
        <small className="vault-entry-meta">
          {tr("Zuletzt geändert")} ·{" "}
          {meta.modified
            ? new Date(meta.modified).toLocaleString(locale())
            : "—"}{" "}
          · {meta.history} {tr("Fassungen im Tresor")}
        </small>
      )}
    </>
  );
}
