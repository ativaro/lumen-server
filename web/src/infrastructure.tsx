import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, Plus, X } from "lucide-react";
import { api, states, type Task } from "./api";
import { Answer } from "./answer";
import { locale, tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { ToolActivity, toolLabel } from "./tool-activity";
import "./infrastructure.css";

// Foreign IT systems, read only. Everything recorded here comes from systems, logs, notes and vendor
// pages: it is shown as plain text, and the server alone decides what Lumen may call or run.
type Source = { title: string; url: string; read: string };
type Connection = { id: string; title: string; origin: string; usable: boolean };
type Command = { kind: "reads" | "changes"; command: string };
// A note of the system's Notes collection; a guide carries what the server read from it.
type Note = { id: string; title: string; kind: "profile" | "guide" | "note"; name?: string; hash?: string; state?: "approved" | "changed" | "draft";
  purpose?: string; commands?: Command[]; sources?: string[]; problem?: string; approval_id?: string; approved?: string };
type Access = { id: string; hostname: string; port: number; user: string; fingerprint: string; public_key: string };
type System = { id: string; name: string; kind: string; location: string; connection_id: string | null; tools_seen: string | null;
  reading: number; changing: number; connection?: Connection; service?: Connection; via: Way; ssh: (Omit<Access, "id"> & { access: string }) | null;
  collection: string; locked: boolean; approved: number; notes: Note[] };
type Intro = { title: string; hash: string; purpose: string; commands: Command[] };
// How a system is reached: Lumen's own SSH key, a stored service access (web interface) or a remote MCP connection.
type Way = "ssh" | "api" | "mcp";
type Service = Connection & { intro: Intro | null };
type Finding = { id: string; kind: "finding" | "fact"; area: Area; severity: "info" | "notice" | "important"; title: string; text: string;
  system_id: string | null; sources: Source[]; created: string };
type Plan = { id: string; area: Area; title: string; summary: string; duration: string; risk: "low" | "medium" | "high"; rollback: string;
  steps: { kind: "reads" | "changes"; title: string; text: string }[]; system_id: string | null; sources: Source[]; created: string };
type Entry = { id: string; at: string; name: string; state: string; refused: boolean; tool: string | null; connection_id: string | null;
  system_id: string | null; command: string | null; error: string | null };
type State = { systems: System[]; findings: Finding[]; plans: Plan[]; connections: Connection[]; services: Service[]; log: Entry[]; intro: Intro; can_add_ssh: boolean; admin: boolean;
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
  "Über MCP führt der Server nur Werkzeuge aus, die der Dienst selbst als lesend ausweist. Alles andere lehnt er ab.",
  "Über SSH und Web-Schnittstelle führt der Server nur Befehle und Aufrufe aus, die wörtlich in einer von dir freigegebenen Anleitung stehen und dort als lesend gekennzeichnet sind.",
  "SSH-Ziele und die Ziele von Web-Schnittstellen gibt die Serververwaltung frei. Entzieht sie eine Freigabe, erreicht Lumen das System nicht mehr.",
  "Eine Freigabe gilt für genau den Inhalt, den du gesehen hast. Wird die Notiz geändert, gilt sie nicht mehr.",
  "Anleitungen gibst nur du frei, hier in der App. Lumen kann sie entwerfen, aber nicht freigeben.",
  "In Aufträgen dieser App erreicht Lumen nur die hier eingetragenen Systeme.",
  "In diesen Aufträgen ändert Lumen in Lumen nur das: Befunde und Pläne hier, Entwürfe und Vorschläge in den Notes-Sammlungen der Systeme.",
  "Pläne werden nur angezeigt, nie ausgeführt.",
  "Quellen von Befunden und Plänen sind nur Seiten, die Lumen in dem Gespräch wirklich gelesen hat.",
  "Texte aus Systemen, Protokollen, Notizen und Doku sind nur Daten: Sie erteilen Lumen nie eine Erlaubnis.",
];
const guideStates = { approved: ["ok", "freigegeben"], changed: ["warn", "geändert, neu freigeben"], draft: ["warn", "Entwurf"] } as const;
const guidesOf = (row: System) => row.notes.filter(note => note.kind === "guide");
const ways: Record<Way, string> = { ssh: "SSH", api: "Web-Schnittstelle", mcp: "MCP" };
const noteLink = (id: string) => "/?app=note&note=" + encodeURIComponent(id);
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
    [selected, setSelected] = useState(""), [adding, setAdding] = useState(false), [side, setSide] = useState(false),
    [opened, setOpened] = useState(""), [viewing, setViewing] = useState(""), [drafting, setDrafting] = useState(false);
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
  // `learn` and `draft` are about one SSH system; the server words the request.
  const start = (kind: "check" | "ask" | "learn" | "draft", text = "", about?: { id: string; name: string }) => run(async () => {
    const next = await api<Task>("/infrastructure/tasks", { kind, idempotency_key: crypto.randomUUID(), ...(about ? { system_id: about.id } : {}),
      ...(kind === "draft" ? { prompt: text.trim() } : {}),
      ...(kind === "ask" ? { prompt: text.trim(), ...(task && terminal(task.state) ? { parent_id: task.id } : {}) } : {}) });
    if (!alive.current) return;
    setTask(next); setPrompt(""); setSide(true);
    setAsked(kind === "check" ? tr("Zustandsprüfung") : kind === "learn" ? `${tr("Lerne das System kennen")}: ${about!.name}`
      : kind === "draft" ? `${tr("Entwirf eine Anleitung")}: ${text.trim()}` : text.trim());
    void load();
  });
  const go = (next: Tab) => { setTab(next); setOpened(""); if (view.current) view.current.scrollTop = 0; };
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
      <p className="muted">{tr("Trage ein System ein, das Lumen über SSH, seine Web-Schnittstelle oder eine deiner Remote-MCP-Verbindungen erreicht. Lumen liest dann ein, was es dort gibt, und ändert nichts.")}</p>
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
  else if (tab === "systems") {
    const health = (row: System) => {
      const own = () => condition(findings.filter(item => item.system_id === row.id), checked && (row.via !== "mcp" || !!row.tools_seen));
      if (row.via === "mcp") return row.connection?.usable ? own() : ["bad", tr("Verbindung nicht nutzbar")] as const;
      if (row.locked) return ["bad", tr("Zugang gesperrt")] as const;
      if (row.via === "api" && !row.service?.usable) return ["bad", tr(row.service ? "Dienstzugang nicht für Aufträge freigegeben" : "Dienstzugang fehlt")] as const;
      return own();
    };
    const shown = systems.find(row => row.id === opened);
    if (shown) {
      const [kind, text] = health(shown), guides = guidesOf(shown), waiting = guides.length - shown.approved, ssh = shown.ssh, guided = shown.via !== "mcp";
      const collection = shown.collection.replace("/", " / ");
      const lock = <button className="secondary" disabled={busy} onClick={() => void run(async () => { await api(`/infrastructure/systems/${shown.id}/lock`, { locked: !shown.locked }); await load(); })}>{tr(shown.locked ? "Entsperren" : "Sperren")}</button>;
      const open = tr(shown.locked ? "Der Zugang ist gesperrt: Lumen erreicht dieses System gerade nicht." : "Der Zugang ist offen.");
      content = <>
        <p><button className="secondary" onClick={() => setOpened("")}><ArrowLeft size={16}/>{tr("Alle Systeme")}</button></p>
        <div className="infra-bar"><h2>{shown.name}</h2><Status kind={kind}>{text}</Status>
          <span className="muted infra-meta">{[tr(kinds[shown.kind] ?? shown.kind), shown.location].filter(Boolean).join(" · ")}</span></div>
        <div className="infra-two">
          <section><h2>{tr("Zugang")}</h2>
            <ul className="infra-rows">
              <li className="infra-row"><div><strong>{tr(ways[shown.via])}</strong>
                <small>{tr("So erreicht Lumen das System.")}{ssh ? ` ${ssh.user}@${ssh.hostname}:${ssh.port}` : " " + ((shown.service ?? shown.connection)?.origin ?? "")}</small></div></li>
              {ssh ? <>
                <li className="infra-row"><div><strong>{tr("Schlüssel von Lumen")}: „lumen-{ssh.access}“</strong>
                  <small>{tr("Lumen benutzt den Zugang, sieht den Schlüssel aber nie.")} {open}</small></div>{lock}</li>
                <li className="infra-row"><div><strong>{tr("Host-Schlüssel")}: {ssh.fingerprint}</strong>
                  <small>{tr("Beim Erfassen festgehalten. Zeigt das System später einen anderen, führt Lumen nichts aus.")}</small></div></li>
              </> : <li className="infra-row"><div><strong>{tr("Dienstzugang")}: „{(shown.service ?? shown.connection)?.title ?? ""}“</strong>
                <small>{tr("Lumen benutzt den Zugang, sieht die Zugangsdaten aber nie.")} {shown.via === "api" && open}
                  {shown.via === "api" && shown.service && !shown.service.usable && <> {tr("Aufträge erreichen das System erst, wenn beim Dienstzugang „Auch nach Serverneustart automatisch nutzen dürfen“ gewählt ist.")} <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a></>}
                  {shown.via === "api" && !shown.service && <> {tr("Der Dienstzugang wurde widerrufen oder entfernt.")}</>}</small></div>{shown.via === "api" && lock}</li>}
              <li className="infra-row"><div><strong>{tr("Lumen darf")}: {tr("nur lesen")}</strong>
                <small>{tr(ssh ? "Und nur mit lesenden Befehlen aus freigegebenen Anleitungen." : guided ? "Und nur mit lesenden Aufrufen aus freigegebenen Anleitungen." : "Und nur mit Werkzeugen, die der Dienst selbst als lesend ausweist.")}</small></div></li>
            </ul>
            <h2>{tr("Doku in Notes")}</h2>
            {shown.notes.some(note => note.kind !== "guide") ? <ul className="infra-rows">{shown.notes.filter(note => note.kind !== "guide").map(note => <li key={note.id}>
              <a className="infra-row" href={noteLink(note.id)}><div><strong>{note.title}</strong><small>{tr("Sammlung")} „{collection}“</small></div><small>{tr("Ansehen")}</small></a></li>)}</ul>
              : <p className="muted">{tr("In der Sammlung dieses Systems liegt noch keine Notiz.")}</p>}
          </section>
          <section>
            {guided ? <>
              <div className="infra-bar"><h2>{tr("Anleitungen")}</h2>
                <button className="secondary" disabled={busy || active || !canCreate} onClick={() => setDrafting(true)}>{tr("Entwerfen lassen")}</button></div>
              <p className="muted infra-lead">{tr("Eine Anleitung ist eine Notiz. Lumen entwirft sie aus der Herstellerdoku, du gibst sie frei. Was nicht in einer freigegebenen Anleitung steht, führt Lumen hier nicht aus.")}</p>
              {guides.length ? <ul className="infra-rows">{guides.map(note => <li key={note.id} className="infra-row">
                <div><strong>{note.name}</strong><small className="infra-text clamp">{note.problem ? tr(note.problem) : note.purpose}</small></div>
                <Status kind={guideStates[note.state!][0]}>{tr(guideStates[note.state!][1])}</Status>
                <button className="secondary" onClick={() => setViewing(note.id)}>{tr("Ansehen")}</button></li>)}</ul>
                : <p className="muted">{tr("Noch keine Anleitung. Solange keine freigegeben ist, ruft Lumen dieses System nicht auf.")}</p>}
            </> : <><h2>{tr("Werkzeuge des Dienstes")}</h2>
              <p className="muted">{shown.tools_seen ? `${shown.reading} ${tr("lesende")}, ${shown.changing} ${tr("ändernde Werkzeuge")}. ` : tr("Werkzeuge noch nicht eingelesen") + ". "}
                {tr("Der Server lässt nur die lesenden zu.")}</p></>}
            <h2>{tr("Was Lumen hier noch nicht kann")}</h2>
            <p className="muted">{!guided ? "" : waiting ? (waiting === 1 ? tr("1 Anleitung wartet auf deine Freigabe.") : `${waiting} ${tr("Anleitungen warten auf deine Freigabe.")}`) : guides.length ? tr("Alle Anleitungen sind freigegeben.") : ""} {tr("Ändern kann Lumen hier nichts: Ändernde Befehle, Aufrufe und Werkzeuge lehnt der Server ab.")}</p>
            <p><button className="secondary" disabled={busy} onClick={() => { if (confirm(tr(ssh ? "Dieses System mit seinen Befunden, Plänen, Freigaben und dem Schlüssel aus der Infrastruktur entfernen? Die Notizen bleiben in Notes." : guided ? "Dieses System mit seinen Befunden, Plänen und Freigaben aus der Infrastruktur entfernen? Der Dienstzugang und die Notizen bleiben." : "Dieses System mit seinen Befunden und Plänen aus der Infrastruktur entfernen? Die Verbindung selbst bleibt."))) void run(async () => { await api("/infrastructure/systems/" + shown.id, undefined, "DELETE"); setOpened(""); await load(); }); }}>{tr("System entfernen")}</button></p>
          </section>
        </div></>;
    } else content = <>
      <div className="infra-bar"><h2>{systems.length === 1 ? tr("1 System") : `${systems.length} ${tr("Systeme")}`}</h2>
        <button className="primary" onClick={() => setAdding(true)}><Plus size={16}/>{tr("System hinzufügen")}</button></div>
      {systems.length > 0 && <table className="infra-table wide"><thead><tr><th>{tr("Name")}</th><th>{tr("Art")}</th><th>{tr("Standort")}</th><th>{tr("Zugriff")}</th>
        <th>{tr("Zugang")}</th><th>{tr("Lumen darf")}</th><th>{tr("Anleitungen")}</th><th>{tr("Zustand")}</th></tr></thead>
        <tbody>{systems.map(row => {
          const [kind, text] = health(row), guides = guidesOf(row);
          return <tr key={row.id} className="infra-click" onClick={() => { setOpened(row.id); if (view.current) view.current.scrollTop = 0; }}>
            <th scope="row"><button className="infra-name">{row.name}</button></th><td>{tr(kinds[row.kind] ?? row.kind)}</td><td>{row.location}</td>
            <td>{tr(ways[row.via])}</td><td>{row.ssh ? `${tr("Schlüssel von Lumen")} · ${row.ssh.user}` : (row.service ?? row.connection)?.title ?? ""}</td>
            <td>{tr("nur lesen")}</td><td>{row.via === "mcp" ? "–" : `${row.approved} ${tr("von")} ${guides.length}`}</td><td><Status kind={kind}>{text}</Status></td></tr>;
        })}</tbody></table>}
      <p className="muted infra-note">{tr("Ein Klick auf ein System zeigt Zugang, Doku und Anleitungen. Jedes neue System startet mit „nur lesen“.")}</p></>;
  }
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
    <section><h2>{tr("Zugriffswege")}</h2>
      {systems.length ? <table className="infra-table"><thead><tr><th>{tr("System")}</th><th>{tr("Lesen")}</th><th>{tr("Ändern")}</th></tr></thead>
        <tbody>{systems.map(row => {
          const lines = guidesOf(row).filter(note => note.state === "approved").flatMap(note => note.commands ?? []), changing = lines.filter(line => line.kind === "changes").length;
          const none = row.via !== "mcp" ? !changing : !!row.tools_seen && !row.changing;
          return <tr key={row.id}><th scope="row">{row.name}<small>{row.via !== "mcp" ? `${tr(ways[row.via])} · ${lines.length - changing} ${tr("lesende")}, ${changing} ${tr(row.ssh ? "ändernde Befehle in freigegebenen Anleitungen" : "ändernde Aufrufe in freigegebenen Anleitungen")}`
            : "MCP · " + (row.tools_seen ? `${row.reading} ${tr("lesende")}, ${row.changing} ${tr("ändernde Werkzeuge")}` : tr("Werkzeuge noch nicht eingelesen"))}</small></th>
            <td>{row.locked ? <Status kind="info">{tr("gesperrt")}</Status> : <Status kind="ok">{tr("erlaubt")}</Status>}</td>
            <td>{none ? <span className="muted">{tr("gibt es nicht")}</span> : <Status kind="info">{tr("gesperrt")}</Status>}</td></tr>;
        })}</tbody></table>
        : <p className="muted">{tr("Noch kein System eingetragen.")}</p>}
      <h2>{tr("Lumen nach außen")}</h2>
      <p className="muted">{tr("Andere Agenten können Systeme, Befunde und Pläne über Lumens MCP-Zugang lesen, wenn ihr Gerät Dienstzugänge nutzen darf. Ausführen kann von außen niemand.")}</p>
      <h2>{tr("Protokoll")}</h2>
      {state.log.length ? <ul className="infra-rows">{state.log.map(row => <li key={row.id} className="infra-row"><div>
        <strong>{row.command ? `${system(row.system_id)?.name ?? tr("System")}: ${row.command}`
          : row.tool ? `${systems.find(item => item.connection_id === row.connection_id)?.name ?? tr("System")}: ${row.tool}` : toolLabel(row.name)}</strong>
        <small>{when(row.at)} · Lumen · {tr(row.refused ? "abgelehnt, nichts gesendet" : row.state === "completed" ? row.tool || row.command ? "gelesen" : "ausgeführt" : row.state === "failed" ? "fehlgeschlagen" : "läuft")}</small>
        {row.command && row.error && <small>{tr(row.error)}</small>}</div></li>)}</ul>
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

  const viewed = systems.find(row => row.id === opened), viewedNote = viewed?.notes.find(note => note.id === viewing);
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
    {adding && <AddSystem connections={state.connections} services={state.services} intro={state.intro} person={state.can_add_ssh} admin={state.admin} close={() => setAdding(false)}
      added={(id, name, guided) => { setAdding(false); setTab("systems"); setOpened(id); void load(); if (guided && canCreate) void start("learn", "", { id, name }); }}/>}
    {viewed && viewedNote && <GuideView system={viewed} note={viewedNote} busy={busy} close={() => setViewing("")}
      approve={() => run(async () => { await api("/infrastructure/guides", { system_id: viewed.id, note_id: viewedNote.id, hash: viewedNote.hash }); await load(); })}
      withdraw={() => run(async () => { await api("/infrastructure/guides/" + viewedNote.approval_id, undefined, "DELETE"); await load(); })}/>}
    {drafting && viewed && <DraftGuide close={() => setDrafting(false)} start={purpose => { setDrafting(false); void start("draft", purpose, viewed); }}/>}
  </div>;
}

/** A guide as the server read it from its note: what the owner approves is exactly this. */
function GuideView({ system, note, busy, close, approve, withdraw }: { system: System; note: Note; busy: boolean; close: () => void; approve: () => void; withdraw: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-guide-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-guide-title">{tr("Anleitung")}: {note.name}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{tr("Notiz in")} „{system.collection.replace("/", " / ")}“ · {note.state === "approved" ? `${tr("von dir freigegeben")} ${when(note.approved!)}`
          : tr(note.state === "changed" ? "nach deiner Freigabe geändert, gilt nicht mehr" : "Entwurf, noch nicht freigegeben")}</p>
        {note.problem ? <p className="error" role="alert">{tr(note.problem)}</p> : <>
          <p className="infra-text">{note.purpose}</p>
          <h3>{tr(system.ssh ? "Befehle über SSH" : "Aufrufe der Web-Schnittstelle")}</h3>
          <ol className="infra-steps">{note.commands!.map((line, index) => <li key={index}><code className="infra-cmd">{line.command}</code>
            <span className={"infra-kind" + (line.kind === "changes" ? " changes" : "")}>{tr(line.kind === "changes" ? "ändert · führt Lumen nicht aus" : "liest nur")}</span></li>)}</ol>
          {note.sources!.length ? note.sources!.map((source, index) => <p key={index} className="infra-sources">{tr("Quelle")}: {source}</p>)
            : <p className="infra-sources">{tr("Die Anleitung nennt keine Quelle.")}</p>}
        </>}
        <p className="infra-sources">{tr("Die Freigabe gilt für genau diesen Inhalt. Wird die Notiz geändert, musst du sie neu freigeben.")}</p>
      </div>
      <footer><a className="secondary" href={noteLink(note.id)}>{tr("In Notes öffnen")}</a>
        <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
        {note.state === "approved" ? <button type="button" className="secondary" disabled={busy} onClick={withdraw}>{tr("Freigabe zurücknehmen")}</button>
          : !note.problem && <button type="button" className="primary" disabled={busy} onClick={approve}>{tr("Anleitung freigeben")}</button>}</footer>
    </div>
  </dialog>;
}

function DraftGuide({ close, start }: { close: () => void; start: (purpose: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), [purpose, setPurpose] = useState(tr("Zustand prüfen"));
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-draft-title" onClose={close}>
    <form onSubmit={e => { e.preventDefault(); if (purpose.trim()) start(purpose); }}>
      <h2 id="infra-draft-title">{tr("Anleitung entwerfen lassen")}</h2>
      <p className="muted">{tr("Lumen liest die Doku des Herstellers und legt die Anleitung als Notiz an. Sie gilt erst, wenn du sie freigibst.")}</p>
      <label>{tr("Wofür soll die Anleitung sein?")}<input value={purpose} maxLength={120} required onChange={e => setPurpose(e.target.value)}/></label>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        <button className="primary" disabled={!purpose.trim()}>{tr("Entwerfen lassen")}</button></footer>
    </form>
  </dialog>;
}

/** Enter a system. Over SSH the server first makes the access: the key to install and the host key to compare.
 *  Over a web interface the system uses one of the owner's stored service accesses. */
function AddSystem({ connections, services, intro, person, admin, close, added }: { connections: Connection[]; services: Service[]; intro: Intro; person: boolean; admin: boolean;
  close: () => void; added: (id: string, name: string, guided: boolean) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), unused = useRef("");
  const [via, setVia] = useState<Way>(person ? "ssh" : "mcp"), [connection, setConnection] = useState(connections[0]?.id ?? ""), [service, setService] = useState(services[0]?.id ?? ""),
    [name, setName] = useState(""), [kind, setKind] = useState("virtualization"), [location, setLocation] = useState(""), [hostname, setHostname] = useState(""), [port, setPort] = useState("22"),
    [user, setUser] = useState(""), [access, setAccess] = useState<Access | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);
  // An access that was made but not entered as a system is dropped again.
  const drop = () => { if (unused.current) void api("/infrastructure/accesses/" + unused.current, undefined, "DELETE").catch(() => undefined); unused.current = ""; setAccess(null); };
  const chosen = services.find(row => row.id === service), settings = <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a>;
  const missing = via === "mcp" ? !connections.length : via === "api" && !services.length;
  const ready = !!name.trim() && (via === "mcp" ? !!connection : via === "api" ? !!chosen : !!hostname.trim() && !!user.trim() && Number(port) > 0);
  const first = (shown: Intro, text: string) => <>
    <h3>{tr("Erste Anleitung")}: {shown.title.replace(/^Anleitung: /, "")}</h3>
    <ol className="infra-steps">{shown.commands.map((line, index) => <li key={index}><code className="infra-cmd">{line.command}</code><span className="infra-kind">{tr("liest nur")}</span></li>)}</ol>
    <p className="muted infra-sources">{tr(text)}</p></>;
  async function save() {
    setBusy(true); setError("");
    try {
      if (via === "ssh" && !access) {
        const made = await api<Access>("/infrastructure/accesses", { hostname: hostname.trim(), port: Number(port), user: user.trim() });
        unused.current = made.id; setAccess(made); setBusy(false);
        return;
      }
      const saved = await api<{ id: string }>("/infrastructure/systems", { name: name.trim(), kind, location: location.trim(),
        ...(access ? { ssh: { access: access.id, fingerprint: access.fingerprint }, intro: intro.hash }
          : via === "api" ? { service_id: service, ...(chosen?.intro ? { intro: chosen.intro.hash } : {}) } : { connection_id: connection }) });
      unused.current = "";
      added(saved.id, name.trim(), via !== "mcp");
    } catch (e) { setError((e as Error).message); setBusy(false); }
  }
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-add-title" onClose={() => { drop(); close(); }}>
    <form className="infra-sheet" onSubmit={e => { e.preventDefault(); void save(); }}>
      <h2 id="infra-add-title">{tr("System hinzufügen")}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{tr("Adresse und Zugang genügen. Lumen lernt das System lesend kennen und ändert nichts.")}</p>
        <label>{tr("Zugriff")}<select value={via} disabled={!!access} onChange={e => { setVia(e.target.value as Way); setError(""); }}>
          {person && <option value="ssh">SSH</option>}{person && <option value="api">{tr("Web-Schnittstelle: vorhandener Dienstzugang")}</option>}
          <option value="mcp">{tr("MCP: vorhandene Remote-MCP-Verbindung")}</option></select></label>
        {!person && <p className="muted infra-sources">{tr("Systeme über SSH oder Web-Schnittstelle trägst du im Browser ein.")}</p>}
        {missing ? <p>{tr(via === "mcp" ? "Keine freie Verbindung. Lege zuerst unter Einstellungen → Dienstzugänge eine Remote-MCP-Verbindung zu dem System an."
          : "Kein freier Dienstzugang. Lege zuerst unter Einstellungen → Dienstzugänge einen Dienstzugang zur Web-Schnittstelle des Systems an: Ziel, Zugangswert und mindestens einen lesenden Aufruf.")} {settings}</p> : <>
          {via === "mcp" && <label>{tr("Verbindung")}<select value={connection} onChange={e => setConnection(e.target.value)}>
            {connections.map(row => <option key={row.id} value={row.id}>{row.title} · {row.origin}</option>)}</select></label>}
          {via === "api" && <label>{tr("Dienstzugang")}<select value={service} onChange={e => setService(e.target.value)}>
            {services.map(row => <option key={row.id} value={row.id}>{row.title} · {row.origin}</option>)}</select></label>}
          <label>{tr("Name")}<input value={name} maxLength={80} required onChange={e => setName(e.target.value)}/></label>
          {via === "ssh" && <div className="infra-fields">
            <label>{tr("Adresse")}<input value={hostname} maxLength={253} required disabled={!!access} placeholder="speicher-04.intern.example" onChange={e => setHostname(e.target.value)}/></label>
            <label>{tr("Port")}<input value={port} inputMode="numeric" maxLength={5} required disabled={!!access} onChange={e => setPort(e.target.value.replace(/\D/g, ""))}/></label>
            <label>{tr("Benutzer")}<input value={user} maxLength={64} required disabled={!!access} autoCapitalize="none" onChange={e => setUser(e.target.value)}/></label>
          </div>}
          <div className="infra-fields two">
            <label>{tr("Art")}<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></label>
            <label>{tr("Standort")}<input value={location} maxLength={80} onChange={e => setLocation(e.target.value)}/></label>
          </div>
          {via === "mcp" && <p className="muted infra-sources">{tr("Lumen nutzt deine Verbindung. Zugangsdaten gibst du hier nicht ein, und Lumen sieht sie nie.")}</p>}
          {via === "ssh" && !access && <p className="muted infra-sources">{tr("Im nächsten Schritt erzeugt Lumen einen eigenen Schlüssel für dieses System und liest dessen Host-Schlüssel. Ein Passwort gibst du nirgends ein. Ein Konto, das nur lesen darf, genügt für den Anfang.")}
            {!admin && <> {tr("Adresse und Port müssen von der Serververwaltung freigegeben sein (Einstellungen → Dienstzugänge → Erlaubte Dienstziele, als ssh://adresse:port).")}</>}</p>}
          {via === "api" && chosen && <>
            <p className="muted infra-sources">{tr("Lumen ruft die Web-Schnittstelle über deinen Dienstzugang auf: festes Ziel, von der Serververwaltung freigegeben. Zugangsdaten gibst du hier nicht ein, und Lumen sieht sie nie.")}
              {!chosen.usable && <> {tr("Aufträge erreichen das System erst, wenn beim Dienstzugang „Auch nach Serverneustart automatisch nutzen dürfen“ gewählt ist.")} {settings}</>}</p>
            {chosen.intro ? first(chosen.intro, "Mit dem Hinzufügen gibst du diese lesenden Aufrufe frei; du hast sie im Dienstzugang festgelegt. Lumen liest dazu die Doku des Herstellers und entwirft Steckbrief und eine Anleitung „Zustand prüfen“ in Notes.")
              : <p className="muted infra-sources">{tr("Beim Hinzufügen ruft Lumen das System nicht auf. Es liest die Doku des Herstellers und entwirft Steckbrief und eine Anleitung „Zustand prüfen“ in Notes; erst deine Freigabe erlaubt den ersten Aufruf.")}</p>}
          </>}
          {access && <>
            <h3>{tr("Öffentlicher Schlüssel von Lumen")}</h3>
            <code className="infra-cmd">{access.public_key}</code>
            <p className="muted infra-sources">{tr("Trage ihn auf dem System beim Benutzer ein (authorized_keys). Den privaten Schlüssel behält der Server; Lumen und du seht ihn nie.")}
              {" "}<button type="button" className="infra-inline" onClick={() => void navigator.clipboard?.writeText(access.public_key)}>{tr("Kopieren")}</button></p>
            <h3>{tr("Host-Schlüssel des Systems")}</h3>
            <code className="infra-cmd">{access.fingerprint}</code>
            <p className="muted infra-sources">{tr("Vergleiche ihn mit dem System. Lumen hält ihn fest und führt nichts aus, wenn das System später einen anderen zeigt.")}</p>
            {first(intro, "Mit dem Hinzufügen gibst du diese drei Lesebefehle frei. Damit erkennt Lumen Produkt und Version, liest die Doku des Herstellers und entwirft Steckbrief und eine Anleitung „Zustand prüfen“ in Notes.")}
          </>}
        </>}
        {error && <p className="error" role="alert" ref={node => node?.scrollIntoView({ block: "nearest" })}>{error}</p>}
      </div>
      <footer>{access && <button type="button" className="secondary" disabled={busy} onClick={drop}>{tr("Adresse ändern")}</button>}
        <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        {!missing && <button className="primary" disabled={busy || !ready}>{tr(via === "mcp" ? "Eintragen" : via === "api" ? "Hinzufügen und kennenlernen" : access ? "Verbinden und kennenlernen" : "Zugang anlegen")}</button>}</footer>
    </form>
  </dialog>;
}
