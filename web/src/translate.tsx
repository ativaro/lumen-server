import { tr } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { Languages, Copy } from "lucide-react";
import { api, states, type Task } from "./api";
import { Answer, ProviderNote } from "./conversations";
import { PageTitle, Empty } from "./ui";
import { isDesktopPresentation } from "./app-routes";
import { ComposePdf } from './compose-pdf';

export function Translate({
  canCreate,
  openTask,
  initialText = "",
  onDirty,
}: {
  canCreate: boolean;
  openTask?: (task: Task) => void;
  initialText?: string;
  onDirty?: (dirty: boolean) => void;
}) {
  const [desktop] = useState(isDesktopPresentation);
  const [format, setFormat] = useState('text'), [pdfDirty, setPdfDirty] = useState(false);
  const [pdfOpened, setPdfOpened] = useState(false);
  const [mode, setMode] = useState("translate"),
    [text, setText] = useState(initialText),
    [language, setLanguage] = useState("English"),
    [style, setStyle] = useState(""),
    [task, setTask] = useState<Task | null>(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [copied, setCopied] = useState(false),
    [blocked, setBlocked] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    onDirty?.(Boolean(text.trim()) || pdfDirty);
  }, [onDirty, text, pdfDirty]);
  useEffect(() => () => onDirty?.(false), [onDirty]);
  const attempt = useRef({ payload: "", key: "" });
  useEffect(() => {
    if (
      blocked || !task ||
      ["completed", "failed", "cancelled", "interrupted"].includes(task.state)
    )
      return;
    let alive = true;
    const timer = setInterval(
      () =>
        api<Task>("/tasks/" + task.id)
          .then((t) => {
            if (alive) setTask(t);
          })
          .catch((e) => {
            if (alive) {
              setError(e.message);
              if (desktop && [401, 403, 404].includes(e.status)) {
                setTask(null);
                setBlocked(true);
              }
            }
          }),
      1500,
    );
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [task?.id, task?.state, blocked, desktop]);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || blocked || !canCreate) return;
    setError("");
    setBusy(true);
    setCopied(false);
    if (desktop) setTask(null);
    const payload = { text, mode, language, style };
    const serialized = JSON.stringify(payload);
    if (attempt.current.payload !== serialized)
      attempt.current = { payload: serialized, key: crypto.randomUUID() };
    try {
      const result = await api<Task>("/translate", {
        ...payload,
        idempotency_key: attempt.current.key,
      });
      if (desktop && !result.id) throw new Error();
      if (alive.current) setTask(result);
    } catch (e: any) {
      if (!alive.current) return;
      if (desktop && (!e.status || e.status === 408 || e.status >= 500)) {
        setBlocked(true);
        setError(tr("Die Bestätigung ist unklar. Der Text wird nicht erneut gesendet."));
      } else {
        setError(e.message);
        if (desktop && [401, 403].includes(e.status)) {
          setTask(null);
          setBlocked(true);
        }
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  return (
    <>
      <PageTitle eyebrow={tr("DEINE WORTE. DEIN STIL.")} title="Lumen Compose" />
      <div className="compose-formats" role="group" aria-label={tr('Inhalt auswählen')}>
        {[['text', tr('Text')], ['pdf', tr('PDF-Dokument')]].map(([id, label]) => <button key={id} className={format === id ? 'active' : ''}
          aria-pressed={format === id} onClick={() => {setFormat(id);if(id==='pdf')setPdfOpened(true);}}>{label}</button>)}
      </div>
      <div
        className="translate-modes"
        role="group"
        aria-label={tr("Text bearbeiten")}
      >
        {[
          ["translate", tr("Übersetzen")],
          ["rewrite", tr("Umformulieren")],
          ["correct", tr("Korrigieren")],
        ].map(([id, title]) => (
          <button
            key={id}
            className={id === mode ? "active" : ""}
            aria-pressed={id === mode}
            onClick={() => setMode(id)}
          >
            {title}
          </button>
        ))}
      </div>
      {format === 'text' && error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div hidden={format !== 'pdf'}>{pdfOpened&&<ComposePdf canCreate={canCreate} mode={mode} language={language} style={style}
        setLanguage={setLanguage} setStyle={setStyle} onDirty={setPdfDirty}/>}</div>
      <div className="translate-columns" hidden={format !== 'text'}>
        <form className="panel" onSubmit={submit}>
          <h2>{tr("Dein Text")}</h2>
          <label className="sr-only" htmlFor="translation-text">
            {tr("Text")}
          </label>
          <textarea
            id="translation-text"
            value={text}
            onChange={(e) => { setText(e.target.value); }}
            required
            maxLength={18000}
            placeholder={tr("Text einfügen …")}
          />
          {mode === "translate" && (
            <label>
              {tr("Zielsprache")}
              <input
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
                maxLength={100}
                required
                list="translation-languages"
              />
              <datalist id="translation-languages">
                {[
                  tr("Deutsch"),
                  "English",
                  "Français",
                  "Italiano",
                  "Español",
                  "日本語",
                  "العربية",
                ].map((l) => (
                  <option key={l}>{l}</option>
                ))}
              </datalist>
            </label>
          )}
          {mode !== "correct" && (
            <label>
              {tr("Stil")}
              <small>{tr("Optional")}</small>
              <input
                value={style}
                onChange={(e) => setStyle(e.target.value)}
                maxLength={100}
                placeholder={tr("Zum Beispiel sachlich, herzlich oder knapp")}
              />
            </label>
          )}
          <button
            className="primary"
            disabled={busy || blocked || !canCreate || !text.trim() ||
              (desktop && task !== null && !["completed", "failed", "cancelled", "interrupted"].includes(task.state))}
          >
            {tr("Mit Lumen bearbeiten")}
          </button>
          <small>
            {tr(
              "Der gewählte KI-Anbieter verarbeitet diesen Text. Der Auftrag läuft auch bei geschlossenem Browser weiter.",
            )}
          </small>
        </form>
        <section className="panel translation-result" aria-live="polite">
          <div className="section-title">
            <h2>{tr("Ergebnis")}</h2>
            {!desktop && task?.result && (
              <button
                className={desktop ? "secondary" : "text-button"}
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(task.result!);
                    setCopied(true);
                  } catch {
                    setError(
                      tr("Kopieren nicht möglich. Bitte den Text auswählen."),
                    );
                  }
                }}
              >
                <Copy size={17} />
                {copied ? tr("Kopiert") : tr("Kopieren")}
              </button>
            )}
          </div>
          {task ? (
            <>
              <small>{tr(states[task.state])}</small><ProviderNote task={task}/>
              {task.error && (
                <p role="alert" className="error">
                  {tr(task.error)}
                </p>
              )}
              {task.result && (desktop ? (
                <div className="answer" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{task.result}</div>
              ) : <Answer key={task.id} text={task.result} />)}
              <div className="inline-actions">
                {!desktop && openTask && <button className="secondary" onClick={() => openTask(task)}>
                  {tr("Auftrag öffnen")}
                </button>}
                {!desktop && task.artifact_id && (
                  <a
                    className="secondary"
                    href={"/api/files/" + task.artifact_id + "/content"}
                  >
                    {tr("Herunterladen")}
                  </a>
                )}
              </div>
            </>
          ) : (
            <Empty
              icon={Languages}
              title={tr("Platz für deine nächste Fassung")}
              text={tr(
                "Übersetzen, stilistisch überarbeiten oder nur Fehler korrigieren.",
              )}
            />
          )}
        </section>
      </div>
    </>
  );
}
