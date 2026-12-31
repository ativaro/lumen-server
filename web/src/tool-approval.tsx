import { useEffect, useState, useRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, type Task } from "./api";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";
import { BrowserHandover } from "./browser-view";
import { tr } from "./i18n";

/** One field a connected service asks her to fill in (`mcp_questions`): `at` says which of its forms it belongs to,
 *  `options` are exactly the ones the service offers. `browser`: no
 *  field to fill in but the button that opens a browser of her own (`browser-view.tsx`). */
export type Field = { at: number; name: string; type: "text" | "number" | "integer" | "yesno" | "choice" | "choices" | "browser"; label: string; help?: string; required?: boolean; value?: unknown; format?: string; min?: number; max?: number; minLength?: number; maxLength?: number; options?: { value: string; label: string }[] };

/** What the server asks her, said the one way every plan says it: the question, the words themselves, what it adds as
 *  lines (label and text) and what her yes means. `together`: her yes may be given with the steps of the run
 *  (`task-steps.tsx`); `code`: the words are a command, shown as typed; `renewed` and `repeat` say which card she
 *  saw, and come back with her yes. A connected service's card has its question as `body` in Markdown, and lines that
 *  carry a `field` for her to fill in. */
export type Ask = { id: string; title: string; body: string; lines?: { label: string; text: string; field?: Field }[]; note?: string; together?: boolean; code?: boolean | "markdown"; renewed?: string; repeat?: string };

/** A service writes its question in Markdown. Foreign text: no picture is loaded and no link can be followed, its
 *  address stands beside its words; HTML shows as typed. */
function Said({ text, label }: { text: string; label: string }) {
  return <div className="words" tabIndex={0} role="region" aria-label={label}>
    {/* Every address is shown as it was written, whatever its scheme: none becomes an attribute of the page. */}
    <ReactMarkdown remarkPlugins={[remarkGfm]} urlTransform={url => url} disallowedElements={["img", "input"]} components={{ a: ({ href = "", children }) =>
      <>{children}{![href, href.replace(/^mailto:/, "")].includes(String(children)) && <> ({href})</>}</> }}>{text}</ReactMarkdown>
  </div>;
}

/** What she is shown before her yes: what the card adds, then the words themselves. */
export function AskText({ ask }: { ask: Ask }) {
  return <>
    {ask.lines?.filter(line => !line.field).map(line => <p key={line.label}><strong>{line.label}</strong>: <bdi>{line.text}</bdi></p>)}
    {ask.code === "markdown" ? <Said text={ask.body} label={ask.title} />
      : <pre className={ask.code ? undefined : "words"} tabIndex={0} aria-label={ask.title}>{ask.body}</pre>}
  </>;
}

type Values = Record<string, unknown>[];
type Answer = (id: string, allow: boolean, repeat?: string, renewed?: string, values?: Values) => void;

const inputType: Record<string, string> = { email: "email", uri: "url", date: "date", "date-time": "datetime-local" };

/** The service's fields, in the form of the card. Nothing is chosen for her unless the service names a default. */
function Fields({ fields }: { fields: Field[] }) {
  return <>{fields.map((field, index) => {
    const name = "f" + index;
    const help = field.help && <span className="muted"><bdi>{field.help}</bdi></span>;
    if (field.type === "choice" || field.type === "choices") return <fieldset key={name}>
      <legend><bdi>{field.label}</bdi></legend>
      {help}
      {field.options?.map(option => <label className="check" key={option.value}>
        <input type={field.type === "choice" ? "radio" : "checkbox"} name={name} value={option.value} required={field.type === "choice" && field.required}
          defaultChecked={Array.isArray(field.value) ? field.value.includes(option.value) : field.value === option.value} />
        <bdi>{option.label}</bdi>
      </label>)}
    </fieldset>;
    if (field.type === "yesno") return <label className="check" key={name}>
      <input type="checkbox" name={name} defaultChecked={field.value === true} /><bdi>{field.label}</bdi>{help}
    </label>;
    const number = field.type !== "text";
    return <label key={name}><bdi>{field.label}</bdi>{help}
      <input name={name} type={number ? "number" : inputType[field.format ?? ""] ?? "text"} step={field.type === "integer" ? 1 : number ? "any" : undefined}
        min={field.min} max={field.max} minLength={field.minLength} maxLength={field.maxLength} required={field.required} autoComplete="off"
        defaultValue={typeof field.value === "string" || typeof field.value === "number" ? field.value : undefined} />
    </label>;
  })}</>;
}

/** What she filled in, one object per form of the question; an empty field is left out. */
function filled(form: HTMLFormElement, fields: Field[]): Values {
  const data = new FormData(form), values: Values = [];
  fields.forEach((field, index) => {
    const name = "f" + index, text = String(data.get(name) ?? "");
    const value = field.type === "yesno" ? data.has(name)
      : field.type === "choices" ? data.getAll(name)
      : !text ? ""
      : field.type === "number" || field.type === "integer" ? Number(text)
      : field.format === "date-time" ? new Date(text).toISOString() : text;
    values[field.at] ??= {};
    if (value !== "" && !(Array.isArray(value) && !value.length)) values[field.at][field.name] = value;
  });
  return values;
}

/** The one card of everything Lumen asks her yes for, whatever it is: the plan says it, the card only shows it. */
export function ApprovalCard({ ask, writable, busy, answer, task }: { ask: Ask; writable: boolean; busy: boolean; answer: Answer; /** Of a run's card. */ task?: string }) {
  const all = ask.lines?.flatMap(line => line.field ?? []) ?? [];
  // With a browser there is no „Erlauben“ here: „Fertig“ in that browser is her yes.
  const browser = task ? all.find(field => field.type === "browser") : undefined;
  const fields = all.filter(field => field.type !== "browser"), asks = fields.length > 0;
  const later = () => answer(ask.id, false, ask.repeat);
  const buttons = writable && <div className="inline-actions">
    {browser ? <BrowserHandover path={"/tasks/" + task + "/approvals/tool/" + ask.id + "/browser"} label={browser.label} busy={busy}
      done={() => answer(ask.id, true, ask.repeat, ask.renewed)} decline={later} /> : <>
      {(!!ask.body || asks) && <button type={asks ? "submit" : "button"} className="primary" disabled={busy}
        onClick={asks ? undefined : () => answer(ask.id, true, ask.repeat, ask.renewed)}>{tr(asks ? "Antwort senden" : "Erlauben")}</button>}
      <button type="button" className="secondary" disabled={busy} onClick={later}>{tr("Nicht jetzt")}</button>
    </>}
  </div>;
  return <article className="panel approval-card">
    <h3>{ask.title}</h3>
    <AskText ask={ask} />
    {asks ? <form onSubmit={event => { event.preventDefault(); event.stopPropagation(); answer(ask.id, true, undefined, undefined, filled(event.currentTarget, fields)); }}>
      <Fields fields={fields} />
      {buttons}
    </form> : buttons}
    {ask.note?.split("\n").map((part, index) => <p key={index} className="muted">{part}</p>)}
  </article>;
}

/** `ended`: the run failed or was interrupted; what still waits of it is a message her yes itself sends. Everything else
 *  it asked is over, so its requests are read anew. */
/** `since`: the revision of the run where the page knows it. A run that asks again before it was looked at shows the
 *  same state: only this says that there is something new to read. */
export function ToolApprovals({ task, writable, service, plans, ended, since }: { task: string; writable: boolean; service?: boolean; plans?: string[]; ended?: boolean; since?: number | null }) {
  const [rows, setRows] = useState<Ask[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [found, setFound] = useState<string[]>();
  const first = useRef(since);
  useEffect(() => {
    let active = true;
    // A page without the run's row (a chat, an earlier run) learns here which plans the run waits for: once, as her
    // answer to a question changes none, and not in a window of the desktop, which decides none.
    const waits = plans || ended || refresh && since === first.current || isDesktopPresentation() ? undefined
      : api<Task>("/tasks/" + task).then(run => run.infrastructure_plans, () => undefined);
    Promise.all([api<Ask[]>("/tasks/" + task + "/tool-approvals?repeat=true"), waits])
      .then(([data, ids]) => { if (active) { setRows(data); if (waits) setFound(ids); } })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [task, refresh, ended, since]);

  async function answer(id: string, allow: boolean, repeat?: string, renewed?: string, values?: Values) {
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api<{ state: string; notice?: string }>("/tasks/" + task + "/approvals/tool/" + id, { allow, repeat, renewed, values });
      setRows(current => (current ?? []).filter(row => row.id !== id));
      setMessage(result.notice ?? tr(result.state !== "queued" ? "Abgelehnt." : ended ? "Erlaubt." : values ? "Antwort gesendet. Der Auftrag geht weiter." : "Erlaubt. Der Auftrag geht weiter."));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); setRefresh(value => value + 1); }
  }

  const held = plans ?? (ended ? undefined : found);
  return <>
    {error && <p role="alert" className="error">{error}</p>}
    {message && <p role="status">{message}</p>}
    {writable && held?.map((id, index) => <a className="secondary" key={id}
      href={"/?app=infrastructure&plan=" + encodeURIComponent(id)}>{tr("Plan ansehen")}{held.length > 1 ? " " + (index + 1) : ""}</a>)}
    {service && writable &&
      <a href="/?app=settings&section=connections#service-requests">{tr("Dienstanfrage prüfen")}</a>}
    {(isDesktopPresentation() || isMobilePresentation()) && rows?.length === 0 && !message && !service && !held?.length && !ended &&
      <p role="status">{tr("Diesen Schritt erlaubst du in Lumen im Browser.")}</p>}
    {rows?.map(row => <ApprovalCard key={row.id} task={task} ask={row} writable={writable} busy={busy} answer={answer} />)}
  </>;
}
