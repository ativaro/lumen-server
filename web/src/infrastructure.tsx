import { useEffect, useRef, useState, type ReactNode } from "react";
import { Plus, Trash2, X } from "lucide-react";
import { api, states, type Task } from "./api";
import { Answer } from "./answer";
import { locale, tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ToolActivity, toolLabel } from "./tool-activity";
import "./infrastructure.css";

// Foreign IT systems, read only. Everything recorded here comes from systems, logs and vendor pages:
// it is shown as plain text, and the server alone decides what Lumen may call.
type Source = { title: string; url: string; read: string };
type Connection = { id: string; title: string; origin: string; usable: boolean };
type System = { id: string; name: string; kind: string; location: string; connection_id: string; tools_seen: string | null;
  reading: number; changing: number; connection?: Connection };
type Finding = { id: string; kind: "finding" | "fact"; area: Area; severity: "info" | "notice" | "important"; title: string; text: string;
  system_id: string | null; sources: Source[]; created: string };
type Plan = { id: string; area: Area; title: string; summary: string; duration: string; risk: "low" | "medium" | "high"; rollback: string;
  steps: { kind: "reads" | "changes"; title: string; text: string }[]; system_id: string | null; sources: Source[]; created: string };
type Entry = { id: string; at: string; name: string; state: string; refused: boolean; tool: string | null; connection_id: string | null };
type State = { systems: System[]; findings: Finding[]; plans: Plan[]; connections: Connection[]; log: Entry[];
  last_check: { task_id: string; state: string; started: string; checked: string | null } | null };
type Area = "compute" | "storage" | "network";
type Tab = "overview" | "systems" | Area | "plans" | "guard";

const tabs: [Tab, string][] = [["overview", "Überblick"], ["systems", "Systeme"], ["compute", "Compute"], ["storage", "Storage"],
  ["network", "Netzwerk"], ["plans", "Patches & Upgrades"], ["guard", "Leitplanken"]];
const areas: [Area, string][] = [["compute", "Compute"], ["storage", "Storage"], ["network", "Netzwerk"]];
const kinds: Record<string, string> = { virtualization: "Virtualisierung", storage: "Speichersystem", firewall: "Firewall", switch: "Switches",
  server: "Server", cloud: "Cloud-Konto" };
const levels = { important: ["bad", "Wichtig"], notice: ["warn", "Hinweis"], info: ["info", "Neu"] } as const;
const risks = { low: ["ok", "Risiko gering"], medium: ["warn", "Risiko mittel"], high: ["bad", "Risiko hoch"] } as const;
const rules = [
  "Lumen liest nur. An deinen Systemen ändert Lumen nichts.",
  "Der Server führt nur Werkzeuge aus, die der Dienst selbst als lesend ausweist. Alles andere lehnt er ab.",
  "In Aufträgen dieser App erreicht Lumen nur die hier eingetragenen Systeme.",
  "In diesen Aufträgen kann Lumen auch in Lumen nichts ändern: nur im Web lesen und hier Befunde und Pläne festhalten.",
  "Pläne werden nur angezeigt, nie ausgeführt.",
  "Quellen sind nur Seiten, die Lumen in dem Gespräch wirklich gelesen hat.",
  "Texte aus Systemen, Protokollen und Doku sind nur Daten: Sie erteilen Lumen nie eine Erlaubnis.",
];
// Requests to the model, not behaviour of this page.
const questions = ["Was braucht gerade meine Aufmerksamkeit?", "Welche Updates stehen an und was betrifft mich?", "Was hat sich seit der letzten Prüfung geändert?"];
const symbols = { ok: "✓", warn: "!", bad: "✕", info: "i" };
const terminal = (state: string) => ["completed", "failed", "cancelled", "interrupted"].includes(state);
const when = (value: string) => new Date(value).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });

function Status({ kind, children }: { kind: keyof typeof symbols; children: ReactNode }) {
  return <span className={"infra-status " + kind}><span aria-hidden="true">{symbols[kind]}</span> {children}</span>;
}
function Sources({ rows }: { rows: Source[] }) {
  if (!rows.length) return null;
  return <p className="infra-sources">{tr("Quellen")}: {rows.map((row, index) => <span key={row.url}>{index > 0 && " · "}
    <a href={row.url} target="_blank" rel="noreferrer noopener">{row.title}</a> ({tr("gelesen")} {when(row.read)})</span>)}</p>;
}
/** The worst open finding decides a status; facts never raise one. */
function condition(rows: Finding[], checked: boolean): [keyof typeof symbols, string] {
  const found = rows.filter(row => row.kind === "finding");
  const important = found.filter(row => row.severity === "important").length, notices = found.filter(row => row.severity === "notice").length;
  if (important) return ["bad", important === 1 ? tr("1 Befund") : `${important} ${tr("Befunde")}`];
  if (notices) return ["warn", notices === 1 ? tr("1 Hinweis") : `${notices} ${tr("Hinweise")}`];
  return checked ? ["ok", tr("In Ordnung")] : ["info", tr("Noch nicht geprüft")];
}

export function Infrastructure({ canCreate }: { canCreate: boolean }) {
  const [state, setState] = useState<State | null>(null), [tab, setTab] = useState<Tab>("overview"), [error, setError] = useState(""),
    [task, setTask] = useState<Task | null>(null), [asked, setAsked] = useState(""), [prompt, setPrompt] = useState(""), [busy, setBusy] = useState(false),
    [selected, setSelected] = useState(""), [adding, setAdding] = useState(false), [side, setSide] = useState(false);
  const alive = useRef(true), view = useRef<HTMLElement>(null), question = useRef<HTMLTextAreaElement>(null);
  const load = async () => {
    try { const next = await api<State>("/infrastructure"); if (alive.current) { setState(next); setError(""); } return next; }
    catch (e) { if (alive.current) setError((e as Error).message); }
  };
  useEffect(() => {
    alive.current = true;
    // A check that is still running continues in the Lumen column.
    void load().then(async next => {
      if (!next?.last_check || terminal(next.last_check.state)) return;
      try { const running = await api<Task>("/tasks/" + next.last_check.task_id); if (alive.current) { setTask(running); setAsked(tr("Zustandsprüfung")); } } catch { /* shown by its state */ }
    });
    return () => { alive.current = false; };
  }, []);
  const active = !!task && !terminal(task.state);
  useEffect(() => {
    if (!task || !active) return;
    const controller = new AbortController(); let fetching = false;
    const timer = setInterval(async () => {
      if (fetching || document.hidden) return;
      fetching = true;
      try { const next = await api<Task>("/tasks/" + task.id, undefined, undefined, controller.signal); if (!controller.signal.aborted) setTask(next); }
      catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    }, 1500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [task?.id, active]);
  // What a finished run recorded becomes visible.
  useEffect(() => { if (task && terminal(task.state)) void load(); }, [task?.id, task?.state]);
  async function run(fn: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await fn(); } catch (e) { if (alive.current) setError((e as Error).message); } finally { if (alive.current) setBusy(false); }
  }
  const start = (kind: "check" | "ask", text = "") => run(async () => {
    const next = await api<Task>("/infrastructure/tasks", { kind, idempotency_key: crypto.randomUUID(),
      ...(kind === "ask" ? { prompt: text.trim(), ...(task && terminal(task.state) ? { parent_id: task.id } : {}) } : {}) });
    if (!alive.current) return;
    setTask(next); setAsked(kind === "check" ? tr("Zustandsprüfung") : text.trim()); setPrompt(""); setSide(true);
    void load();
  });
  const go = (next: Tab) => { setTab(next); if (view.current) view.current.scrollTop = 0; };
  if (!state) return <div className="infra"><header className="infra-head"><h1 tabIndex={-1}>{tr("Infrastruktur")}</h1></header>
    {error ? <p className="error" role="alert">{error}</p> : <p role="status" className="muted">{tr("Lädt")} …</p>}</div>;

  const { systems, findings, plans, last_check: last } = state;
  const checked = !!last?.checked, checking = !!last && !terminal(last.state);
  const system = (id: string | null) => systems.find(row => row.id === id);
  const found = findings.filter(row => row.kind === "finding").sort((a, b) => Object.keys(levels).indexOf(a.severity) - Object.keys(levels).indexOf(b.severity));
  const read = [...new Map([...findings, ...plans].flatMap(row => row.sources).sort((a, b) => a.read.localeCompare(b.read)).map(row => [row.url, row])).values()].reverse();
  const plan = plans.find(row => row.id === selected);
  const finding = (row: Finding) => <li key={row.id} className="infra-row">
    {row.kind === "finding" && <Status kind={levels[row.severity][0]}>{tr(levels[row.severity][1])}</Status>}
    <div><strong>{row.title}</strong>{row.text && <p className="infra-text">{row.text}</p>}
      <small>{[system(row.system_id)?.name, when(row.created)].filter(Boolean).join(" · ")}</small><Sources rows={row.sources}/></div></li>;

  let content: ReactNode;
  if (tab === "overview") content = !systems.length
    ? <div className="infra-empty"><h2>{tr("Noch kein System eingetragen")}</h2>
      <p className="muted">{tr("Trage eine deiner Remote-MCP-Verbindungen als System ein. Lumen liest dann ein, was es dort gibt, und ändert nichts.")}</p>
      <button className="primary" onClick={() => { go("systems"); setAdding(true); }}><Plus size={16}/>{tr("System hinzufügen")}</button></div>
    : <>
      <div className="infra-tiles">{areas.map(([id, label]) => {
        const rows = findings.filter(row => row.area === id), [kind, text] = condition(rows, checked), facts = rows.filter(row => row.kind === "fact");
        return <button key={id} className="infra-tile" onClick={() => go(id)}>
          <span><strong>{tr(label)}</strong><Status kind={kind}>{text}</Status></span>
          <b>{facts[0]?.title ?? tr("Noch nichts eingelesen")}</b>
          <small>{facts.length ? `${facts.length} ${tr("eingelesen")}` : ""}</small>
          <small>{rows.find(row => row.kind === "finding")?.title ?? ""}</small>
        </button>;
      })}</div>
      <div className="infra-two">
        <section><h2>{tr("Braucht dich")}</h2>
          {found.length ? <ul className="infra-rows">{found.map(row => <li key={row.id}><button className="infra-row" onClick={() => go(row.area)}>
            <Status kind={levels[row.severity][0]}>{tr(levels[row.severity][1])}</Status>
            <div><strong>{row.title}</strong><p className="infra-text clamp">{row.text}</p></div></button></li>)}</ul>
            : <p className="muted">{tr(checked ? "Nichts. Die letzte Prüfung hat keinen Befund festgehalten." : "Noch keine Prüfung. „Jetzt prüfen“ liest deine Systeme ein.")}</p>}
        </section>
        <section><h2>{tr("Upgrade-Pläne")}</h2>
          {plans.length ? <ul className="infra-rows">{plans.slice(0, 3).map(row => <li key={row.id}><button className="infra-row" onClick={() => { setSelected(row.id); go("plans"); }}>
            <div><strong>{row.title}</strong><small>{tr(risks[row.risk][1])} · {row.duration}</small></div></button></li>)}</ul>
            : <p className="muted">{tr("Kein Plan vorgelegt.")}</p>}
          <h2>{tr("Lumen hat gelesen")}</h2>
          {read.length ? <ul className="infra-rows">{read.slice(0, 5).map(row => <li key={row.url} className="infra-row"><div>
            <a href={row.url} target="_blank" rel="noreferrer noopener">{row.title}</a><small>{tr("gelesen")} {when(row.read)}</small></div></li>)}</ul>
            : <p className="muted">{tr("Noch keine Doku gelesen.")}</p>}
          <p className="muted infra-note">{tr("Lumen liest die Doku der Hersteller mit seinen Web-Werkzeugen, bei jeder Prüfung und vor jedem Plan.")}</p>
        </section>
      </div></>;
  else if (tab === "systems") content = <>
    <div className="infra-bar"><h2>{systems.length === 1 ? tr("1 System") : `${systems.length} ${tr("Systeme")}`}</h2>
      <button className="primary" onClick={() => setAdding(true)}><Plus size={16}/>{tr("System hinzufügen")}</button></div>
    {systems.length > 0 && <table className="infra-table wide"><thead><tr><th>{tr("Name")}</th><th>{tr("Art")}</th><th>{tr("Standort")}</th><th>{tr("Anbindung")}</th>
      <th>{tr("Lumen darf")}</th><th>{tr("Zustand")}</th><th><span className="sr-only">{tr("Aktionen")}</span></th></tr></thead>
      <tbody>{systems.map(row => {
        const [kind, text] = !row.connection?.usable ? ["bad", tr("Verbindung nicht nutzbar")] as const : condition(findings.filter(item => item.system_id === row.id), checked && !!row.tools_seen);
        return <tr key={row.id}><th scope="row">{row.name}</th><td>{tr(kinds[row.kind] ?? row.kind)}</td><td>{row.location}</td>
          <td>MCP{row.connection ? " · " + row.connection.title : ""}</td><td>{tr("nur lesen")}</td><td><Status kind={kind}>{text}</Status></td>
          <td><button className="infra-icon" aria-label={`${row.name}: ${tr("Entfernen")}`} title={tr("Entfernen")} disabled={busy}
            onClick={() => { if (confirm(tr("Dieses System mit seinen Befunden und Plänen aus der Infrastruktur entfernen? Die Verbindung selbst bleibt."))) void run(async () => { await api("/infrastructure/systems/" + row.id, undefined, "DELETE"); await load(); }); }}><Trash2 size={16}/></button></td></tr>;
      })}</tbody></table>}
    <p className="muted infra-note">{tr("Jedes System steht auf „nur lesen“. Mit „Jetzt prüfen“ liest Lumen ein, was es dort gibt: Geräte, Versionen, Auslastung.")}</p></>;
  else if (tab === "plans") content = <>
    <h2>{tr("Vorgelegte Pläne")}</h2>
    {plans.length ? <ul className="infra-rows">{plans.map(row => <li key={row.id}><button className="infra-row" aria-current={row.id === selected ? "true" : undefined} onClick={() => setSelected(row.id)}>
      <Status kind={risks[row.risk][0]}>{tr(risks[row.risk][1])}</Status>
      <div><strong>{row.title}</strong><small>{[tr(areas.find(([id]) => id === row.area)![1]), system(row.system_id)?.name, row.duration].filter(Boolean).join(" · ")}</small></div>
      <small>{tr("Plan ansehen")}</small></button></li>)}</ul>
      : <p className="muted">{tr("Noch kein Plan. Lumen legt bei einer Prüfung einen Plan vor, wenn ein Update ansteht. Du kannst auch rechts danach fragen.")}</p>}
    {plan && <article className="infra-card">
      <div className="infra-bar"><h2>{tr("Plan")}: {plan.title}</h2><Status kind="info">{tr("Entwurf von Lumen")}</Status></div>
      <p className="muted">{tr("Dauer")}: {plan.duration} · {tr(risks[plan.risk][1])} · {tr("vorgelegt")} {when(plan.created)}</p>
      {plan.summary && <p className="infra-text">{plan.summary}</p>}
      <h3>{tr("Rückweg")}</h3><p className="infra-text">{plan.rollback}</p>
      <h3>{tr("Schritte")}</h3>
      <ol className="infra-steps">{plan.steps.map((step, index) => <li key={index}><span aria-hidden="true">{index + 1}</span>
        <div><strong>{step.title}</strong>{step.text && <p className="infra-text">{step.text}</p>}</div>
        <span className={"infra-kind" + (step.kind === "changes" ? " changes" : "")}>{tr(step.kind === "changes" ? "ändert" : "liest nur")}</span></li>)}</ol>
      <Sources rows={plan.sources}/>
      <div className="infra-bar"><p className="muted">{tr("Lumen zeigt den Plan nur. Ausgeführt wird nichts.")}</p>
        <button className="secondary" disabled={busy} onClick={() => void run(async () => { await api("/infrastructure/plans/" + plan.id, undefined, "DELETE"); setSelected(""); await load(); })}>{tr("Plan entfernen")}</button></div>
    </article>}</>;
  else if (tab === "guard") content = <div className="infra-two">
    <section><h2>{tr("Was darf Lumen?")}</h2>
      <table className="infra-table"><thead><tr><th>{tr("Bereich")}</th><th>{tr("Lumen darf")}</th></tr></thead>
        <tbody>{areas.map(([id, label]) => <tr key={id}><th scope="row">{tr(label)}</th><td><Status kind="ok">{tr("nur lesen")}</Status></td></tr>)}</tbody></table>
      <h2>{tr("Feste Regeln")}</h2>
      <ul className="infra-rules">{rules.map(rule => <li key={rule}>{tr(rule)}</li>)}</ul>
    </section>
    <section><h2>{tr("Verbindungen")}</h2>
      {systems.length ? <table className="infra-table"><thead><tr><th>{tr("System")}</th><th>{tr("Lesen")}</th><th>{tr("Ändern")}</th></tr></thead>
        <tbody>{systems.map(row => <tr key={row.id}><th scope="row">{row.name}<small>MCP · {row.tools_seen
          ? `${row.reading} ${tr("lesende")}, ${row.changing} ${tr("ändernde Werkzeuge")}` : tr("Werkzeuge noch nicht eingelesen")}</small></th>
          <td><Status kind="ok">{tr("erlaubt")}</Status></td>
          <td>{row.tools_seen && !row.changing ? <span className="muted">{tr("gibt es nicht")}</span> : <Status kind="info">{tr("gesperrt")}</Status>}</td></tr>)}</tbody></table>
        : <p className="muted">{tr("Noch kein System eingetragen.")}</p>}
      <h2>{tr("Lumen nach außen")}</h2>
      <p className="muted">{tr("Andere Agenten können Systeme, Befunde und Pläne über Lumens MCP-Zugang lesen, wenn ihr Gerät Dienstzugänge nutzen darf. Ausführen kann von außen niemand.")}</p>
      <h2>{tr("Protokoll")}</h2>
      {state.log.length ? <ul className="infra-rows">{state.log.map(row => <li key={row.id} className="infra-row"><div>
        <strong>{row.tool ? `${systems.find(item => item.connection_id === row.connection_id)?.name ?? tr("System")}: ${row.tool}` : toolLabel(row.name)}</strong>
        <small>{when(row.at)} · Lumen · {tr(row.refused ? "abgelehnt, nichts gesendet" : row.state === "completed" ? row.tool ? "gelesen" : "ausgeführt" : row.state === "failed" ? "fehlgeschlagen" : "läuft")}</small></div></li>)}</ul>
        : <p className="muted">{tr("Noch nichts geschehen.")}</p>}
    </section></div>;
  else {
    const facts = findings.filter(row => row.area === tab && row.kind === "fact"), open = found.filter(row => row.area === tab);
    content = <>
      <h2>{tr("Befunde")}</h2>
      {open.length ? <ul className="infra-rows">{open.map(finding)}</ul>
        : <p className="muted">{tr(checked ? "Kein Befund in diesem Bereich." : "Noch nicht geprüft.")}</p>}
      <h2>{tr("Eingelesen")}</h2>
      {facts.length ? <ul className="infra-rows">{facts.map(finding)}</ul>
        : <p className="muted">{tr("Für diesen Bereich ist noch nichts eingelesen. „Jetzt prüfen“ liest deine Systeme ein.")}</p>}
    </>;
  }

  return <div className="infra">
    <header className="infra-head"><h1 tabIndex={-1}>{tr("Infrastruktur")}</h1>
      <span className="muted infra-checked">{checking ? tr("Prüfung läuft") + " …" : last?.checked ? `${tr("Zuletzt geprüft")}: ${when(last.checked)}` : tr("Noch nicht geprüft")}</span>
      <button className="secondary" disabled={busy || checking || !systems.length || !canCreate} onClick={() => void start("check")}>{tr("Jetzt prüfen")}</button>
      <button className="primary" disabled={!systems.length || active} onClick={() => { setSide(true); requestAnimationFrame(() => question.current?.focus()); }}>{tr("Mit Lumen besprechen")}</button>
    </header>
    <div className="infra-tabs" role="group" aria-label={tr("Bereich")}>{tabs.map(([id, label]) =>
      <button key={id} aria-pressed={tab === id} onClick={() => go(id)}>{tr(label)}</button>)}</div>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="infra-body">
      <section ref={view} className="infra-view" aria-label={tr(tabs.find(([id]) => id === tab)![1])}>{content}</section>
      <aside className={"infra-side" + (side ? " open" : "")} aria-label="Lumen">
        <header><h2>Lumen</h2><button className="infra-icon infra-close" aria-label={tr("Schließen")} title={tr("Schließen")} onClick={() => setSide(false)}><X size={16}/></button></header>
        <p className="muted">{last?.checked ? `${tr("Letzte Prüfung")} ${when(last.checked)}: ${systems.length === 1 ? tr("1 System") : `${systems.length} ${tr("Systeme")}`}, ${found.length === 1 ? tr("1 Befund") : `${found.length} ${tr("Befunde")}`}.`
          : tr("Lumen liest deine Systeme und die Doku der Hersteller. Es ändert nichts.")}</p>
        {task && <>
          <p className="infra-request">{tr("Du")}: „{asked}“</p>
          <h3>{tr("Arbeitsschritte")}</h3>
          <ToolActivity task={task}/>
          {active && <p role="status" className="infra-working"><LumenHalo active size={18}/>{tr("Lumen arbeitet")} …</p>}
          {task.result && <Answer text={task.result}/>}
          {task.error && <p className="error" role="alert">{tr(task.error)}</p>}
          {!active && !task.result && !task.error && <p role="status">{tr(states[task.state] ?? task.state)}</p>}
          {active && <button className="secondary" disabled={busy} onClick={() => void run(async () => setTask(await api<Task>("/tasks/" + task.id + "/cancel", {})))}>{tr("Stoppen")}</button>}
        </>}
        {!active && systems.length > 0 && <form onSubmit={e => { e.preventDefault(); if (prompt.trim()) void start("ask", prompt); }}>
          {!task && <><h3>{tr("Frag einfach")}</h3>
            <div className="infra-rows">{questions.map(text => <button type="button" key={text} className="infra-row" disabled={busy || !canCreate} onClick={() => void start("ask", tr(text))}>{tr(text)}</button>)}</div></>}
          <textarea ref={question} aria-label={tr("Frage an Lumen")} maxLength={6000} rows={3} value={prompt} disabled={busy || !canCreate}
            placeholder={tr(task ? "Noch etwas fragen …" : "Oder frag Lumen etwas zu deinen Systemen …")} onChange={e => setPrompt(e.target.value)}
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (prompt.trim()) void start("ask", prompt); } }}/>
          <button className="primary" disabled={busy || !canCreate || !prompt.trim()}>{tr("Senden")}</button>
        </form>}
      </aside>
    </div>
    {adding && <AddSystem connections={state.connections} close={() => setAdding(false)} added={() => { setAdding(false); void load(); }}/>}
  </div>;
}

function AddSystem({ connections, close, added }: { connections: Connection[]; close: () => void; added: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [connection, setConnection] = useState(connections[0]?.id ?? ""), [name, setName] = useState(connections[0]?.title.slice(0, 80) ?? ""),
    [kind, setKind] = useState("virtualization"), [location, setLocation] = useState(""), [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);
  async function save() {
    setBusy(true); setError("");
    try { await api("/infrastructure/systems", { connection_id: connection, name: name.trim(), kind, location: location.trim() }); added(); }
    catch (e) { setError((e as Error).message); setBusy(false); }
  }
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-add-title" onClose={close}>
    <form onSubmit={e => { e.preventDefault(); void save(); }}>
      <h2 id="infra-add-title">{tr("System hinzufügen")}</h2>
      <p className="muted">{tr("Lumen nutzt eine deiner vorhandenen Remote-MCP-Verbindungen. Zugangsdaten gibst du hier nicht ein, und Lumen sieht sie nie. Das System steht auf „nur lesen“.")}</p>
      {connections.length ? <>
        <label>{tr("Verbindung")}<select value={connection} onChange={e => { setConnection(e.target.value); setName(connections.find(row => row.id === e.target.value)?.title.slice(0, 80) ?? ""); }}>
          {connections.map(row => <option key={row.id} value={row.id}>{row.title} · {row.origin}</option>)}</select></label>
        <label>{tr("Name")}<input value={name} maxLength={80} required onChange={e => setName(e.target.value)}/></label>
        <label>{tr("Art")}<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></label>
        <label>{tr("Standort")}<input value={location} maxLength={80} onChange={e => setLocation(e.target.value)}/></label>
      </> : <p>{tr("Keine freie Verbindung. Lege zuerst unter Einstellungen → Dienstzugänge eine Remote-MCP-Verbindung zu dem System an.")} <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a></p>}
      {error && <p className="error" role="alert">{error}</p>}
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        {connections.length > 0 && <button className="primary" disabled={busy || !name.trim()}>{tr("Eintragen")}</button>}</footer>
    </form>
  </dialog>;
}
