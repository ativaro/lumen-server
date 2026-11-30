import { useEffect, useState } from "react";
import { CalendarClock, Check, Clock, Minus, NotebookPen, Plus, Target, X } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import type { Notice } from "./notifications";
import "./initiatives.css";

type Step = { title: string; why?: string; level: "read" | "confirm" | "unasked"; status: string; note?: string; receipt?: string; check?: string };
type Preview = {
  recipients?: string[]; cc?: string[] | null; bcc?: string[] | null; subject?: string; body?: string; account?: string; revision?: number; state?: string; expires?: string;
  event?: { title?: string; start?: string; end?: string; location?: string; attendees?: { email?: string; name?: string }[] | string[] };
  plan?: Step[]; why?: string; hash?: string;
};
type Decision = { kind: "mail" | "calendar" | "plan"; id: string; question: string | null; preview: Preview | null };
type Entry = { at: string; kind: "call" | "run" | "proposal" | "wake"; name?: string; state?: string; id: string; arguments?: Record<string, unknown>; result?: string; error?: string; proposal?: string; why?: unknown; decision_state?: string | null } & Partial<Held> & { wake?: "mail" | "limit"; from?: string[] };
/** The daily limit held a wake: how many runs today, until when, and what waits (a mail, the person's answer, Lumen's own wait). */
type Held = { runs: number; until: string; reason: "mail" | "answer" | "wait"; from?: string[]; for?: string };
type Detail = {
  id: string; project_id: string; title: string; goal: string; project: string; deadline: string | null; deadline_note: string; ends_at: string;
  plan: Step[]; plan_revision: number; allowed: string; waiting_for: string; waiting_until?: string | null; next_wake?: string | null; outcome: string; outcome_note?: string;
  estimate?: string; created: string; ended_at?: string | null; mine: boolean; owner_name?: string; decisions?: Decision[]; history?: Entry[];
  runs?: { total: number; today: number }; budget?: { remaining?: number; limit?: number; daily_limit?: number };
  senders?: string[]; daily_limit?: number; held?: Held | null; watch?: boolean; balance?: Balance;
};
/** What the history counts up to the end of a Vorhaben (server), for its Bilanz. */
type Figures = { sent: number; changed: number; unclear: number; undone: number; yes: number; no: number; unanswered: number; runs: number; run_days: number; days: number; tokens: { input: number; output: number; measured_runs: number }; open_steps: string[] };
/** A lesson of the Bilanz: a memory proposal until the person takes it over (then `memory` while it is in the Gedächtnis). */
type Lesson = { id: string; title: string; body: string; state: "pending" | "applied" | "revoked"; expired: boolean; memory: { id: string; revision: number } | null };
type Balance = { state?: "due" | "writing" | "written" | "failed"; lines?: string[]; figures?: Figures; at?: string; lessons?: Lesson[]; memory_enabled?: boolean };
type Listed = { id: string; title: string; goal: string; work: null | { deadline: string | null; ends_at: string; outcome: string; waiting_for: string; done: number; steps: number; decisions: number; mine: boolean } };
type StartProposal = {
  id: string; state: string; hash: string; valid: boolean; project_id: string; project_title: string; existing_title: string | null; item_id: string;
  payload: { title: string; goal: string; deadline: string | null; deadline_note: string; ends_at: string; plan: Step[]; allowed: string; estimate: string; senders?: string[] };
};

const LEVEL: Record<string, string> = { read: "nur lesen", confirm: "mit Ja ändern", unasked: "ohne Rückfrage" };
const OUTCOME: Record<string, string> = { reached: "Erreicht", abandoned: "Aufgegeben", expired: "Abgelaufen" };

function day(value?: string | null, time = false) {
  if (!value || !Number.isFinite(Date.parse(value))) return "";
  return new Date(value).toLocaleString(locale(), { weekday: "short", day: "numeric", month: "numeric", ...(time ? { hour: "2-digit", minute: "2-digit" } : {}) });
}

function status(work: { outcome: string; decisions?: number | Decision[]; waiting_for?: string }) {
  if (work.outcome) return [tr(OUTCOME[work.outcome] ?? work.outcome), "ended"] as const;
  const open = Array.isArray(work.decisions) ? work.decisions.length : work.decisions ?? 0;
  if (open) return [tr("Wartet auf dich"), "ask"] as const;
  if (work.waiting_for) return [tr("Wartet"), "wait"] as const;
  return [tr("Lumen arbeitet daran"), "ok"] as const;
}

/** What waits while the daily limit holds the wake. */
function held(h: Partial<Held>) {
  return h.reason === "mail" ? tr("Mail von") + " " + (h.from ?? []).join(", ") : h.reason === "answer" ? tr("Deine Antwort") : h.for || tr("Der nächste Blick");
}

function Plan({ steps }: { steps: Step[] }) {
  return <ol className="lpi-steps">{steps.map((step, index) => <li key={index} data-status={step.status}>
    <span className="lpi-number" aria-hidden="true">{step.status === "done" ? <Check size={14}/> : index + 1}</span>
    <div><p className="lpi-step-title"><strong>{step.title}</strong> <small>{tr(LEVEL[step.level] ?? step.level)}</small></p>
      {step.note && <p>{step.note}</p>}
      {(step.why || step.check) && <details><summary>{tr("Warum?")}</summary>{step.why && <p>{step.why}</p>}{step.check && <p className="muted">{tr("Nachgeprüft mit einem lesenden Aufruf.")}</p>}</details>}
    </div>
    <span className="lpi-chip lpi-stand" data-tone={step.status === "done" ? "ok" : step.status === "next" ? "ask" : "idle"}>{tr(step.status === "done" ? "erledigt" : step.status === "next" ? "als Nächstes" : "offen")}</span>
  </li>)}</ol>;
}

/** The proposal card in a conversation: Lumen proposes a Vorhaben; only Yes starts it. */
export function InitiativeProposals({ taskId, writable }: { taskId: string; writable: boolean }) {
  const [rows, setRows] = useState<StartProposal[]>([]), [error, setError] = useState(""), [busy, setBusy] = useState("");
  useEffect(() => {
    let active = true;
    const load = () => api<StartProposal[]>(`/tasks/${taskId}/initiative-proposals`).then(data => { if (active) setRows(data); }).catch(() => {});
    load();
    const timer = window.setInterval(load, 4000);
    return () => { active = false; clearInterval(timer); };
  }, [taskId]);
  async function decide(row: StartProposal, allow: boolean) {
    setBusy(row.id); setError("");
    try {
      await api(`/initiative-proposals/${row.id}`, { allow, hash: row.hash });
      setRows(await api(`/tasks/${taskId}/initiative-proposals`));
    } catch (e) { setError((e as Error).message); } finally { setBusy(""); }
  }
  if (!rows.length) return null;
  return <section className="lpi-cards" aria-label={tr("Vorschlag für ein Vorhaben")}>
    {error && <p className="error" role="alert">{error}</p>}
    {rows.map(row => <article className="lpi-card" key={row.id}>
      <header><Target size={18}/><h3>{tr("Vorhaben")}: {row.payload.title}</h3></header>
      <dl>
        <dt>{tr("Ziel")}</dt><dd>{row.payload.goal}</dd>
        {row.payload.deadline && <><dt>{tr("Frist")}</dt><dd>{day(row.payload.deadline)}{row.payload.deadline_note ? " – " + row.payload.deadline_note : ""}</dd></>}
        <dt>{tr("Projekt")}</dt><dd>{row.project_title}{row.existing_title ? " · " + tr("an Vorhaben") + " „" + row.existing_title + "“" : ""}</dd>
        <dt>{tr("Plan")}</dt><dd><ol className="lpi-card-plan">{row.payload.plan.map((s, i) => <li key={i}>{s.title} <small>· {tr(LEVEL[s.level])}</small></li>)}</ol></dd>
        {!!row.payload.senders?.length && <><dt>{tr("Was mich weckt")}</dt><dd>{tr("Mails von")} {row.payload.senders.join(", ")}</dd></>}
        <dt>{tr("Ich darf")}</dt><dd>{row.payload.allowed || tr("lesen")}<br/><small className="muted">{tr("Jede Mail und jeder Termin nur mit deinem Ja. Nie: Bankverbindung weitergeben, bezahlen.")}</small></dd>
        <dt>{tr("Kosten")}</dt><dd>{row.payload.estimate || "—"}<br/><small className="muted">{tr("Jeder Modelllauf zählt gegen dein KI-Budget. Ausführen nach deinem Ja braucht keinen Modelllauf.")}</small></dd>
        <dt>{tr("Ende")}</dt><dd>{tr("Wenn das Ziel erreicht ist, du es beendest oder spätestens am")} {day(row.payload.ends_at)}</dd>
      </dl>
      {row.state === "pending" && row.valid ? writable && <div className="inline-actions">
        <button className="primary" disabled={!!busy} onClick={() => void decide(row, true)}><Check size={16}/>{tr("Ja, so anfangen")}</button>
        <button disabled={!!busy} onClick={() => void decide(row, false)}><X size={16}/>{tr("Nein")}</button>
      </div> : <p className="muted" role="status">{tr(row.state === "applied" ? "Angefangen. Das Vorhaben steht im Projekt." : row.state === "declined" ? "Abgelehnt." : "Abgelaufen.")}{row.state === "applied" && <> <a className="lpi-button" href={`/?app=projects&project=${row.project_id}&initiative=${row.item_id}`}>{tr("Vorhaben im Projekt öffnen")}</a></>}</p>}
    </article>)}
  </section>;
}

function DecisionCard({ decision, busy, decide }: { decision: Decision; busy: boolean; decide: (allow: boolean) => void }) {
  const p = decision.preview ?? {};
  const open = p.state === "pending" && (!p.expires || Date.parse(p.expires) > Date.now());
  const attendees = (p.event?.attendees ?? []).map(a => typeof a === "string" ? a : a.email || a.name || "").filter(Boolean);
  return <article className="lpi-decision">
    <small className="lpj-eyebrow">{tr("ENTSCHEIDUNG")}</small>
    <h3>{decision.question}</h3>
    {decision.kind === "mail" && <><p>{tr("Das sendet diese Mail")}{p.account ? " " + tr("von") + " " + p.account : ""} {tr("an")} <strong>{(p.recipients ?? []).join(", ")}</strong>{p.cc?.length ? " · Cc " + p.cc.join(", ") : ""}{p.bcc?.length ? " · Bcc " + p.bcc.join(", ") : ""}:</p>
      <div className="lpi-preview"><strong>{p.subject}</strong><pre>{p.body}</pre></div></>}
    {decision.kind === "calendar" && <div className="lpi-preview"><strong>{p.event?.title}</strong><p>{day(p.event?.start, true)} – {day(p.event?.end, true)}{p.event?.location ? " · " + p.event.location : ""}</p>{!!attendees.length && <p>{tr("Teilnehmer")}: {attendees.join(", ")}</p>}</div>}
    {decision.kind === "plan" && <>{p.why && <p>{p.why}</p>}<Plan steps={p.plan ?? []}/></>}
    {open ? <div className="inline-actions">
      <button className="primary" disabled={busy} onClick={() => decide(true)}><Check size={16}/>{tr(decision.kind === "mail" ? "Ja, senden" : decision.kind === "calendar" ? "Ja, eintragen" : "Ja, Plan übernehmen")}</button>
      <button disabled={busy} onClick={() => decide(false)}><X size={16}/>{tr("Nein")}</button>
    </div> : <p className="muted">{tr(p.state === "pending" ? "Diese Vorbereitung ist abgelaufen. Lumen sieht wieder nach." : "Entschieden.")}</p>}
    <details><summary>{tr("Warum fragt Lumen?")}</summary><p>{tr("Jede Mail, jeder Termin und jede Planänderung geht in einem Vorhaben nur mit deinem Ja. Dein Ja führt genau das hier Gezeigte aus.")}</p></details>
  </article>;
}

function describe(entry: Entry) {
  const a = entry.arguments ?? {};
  const s = (v: unknown) => typeof v === "string" ? v : "";
  if (entry.kind === "wake") return [tr("Lumen"), entry.wake === "mail" ? tr("Geweckt: Mail von") + " " + (entry.from ?? []).join(", ") + "."
    : tr("Tagesgrenze erreicht") + " (" + entry.runs + " " + tr("Modellläufe") + "). " + tr("Weiter am") + " " + day(entry.until, true) + ": „" + held(entry) + "“."];
  if (entry.kind === "run") return [tr("Lumen"), entry.result || tr(entry.state === "completed" ? "Lauf beendet." : entry.error || entry.state)];
  if (entry.kind === "proposal") return [tr("Du"), tr(entry.proposal === "start" ? (entry.state === "applied" ? "Vorhaben angefangen: „Ja, so anfangen“." : entry.state === "declined" ? "Vorschlag abgelehnt." : "Vorhaben vorgeschlagen.") : (entry.state === "applied" ? "Planänderung bestätigt." : entry.state === "declined" ? "Planänderung abgelehnt." : "Planänderung vorgeschlagen."))];
  const names: Record<string, string> = {
    lumen_initiative_read: "Stand gelesen.", lumen_inbox_search: "Mails durchsucht.", lumen_inbox_read: "Mail gelesen.", lumen_inbox_thread: "Mailverlauf gelesen.",
    lumen_inbox_attachment_read: "Anhang gelesen.", lumen_files_read: "Datei gelesen.", lumen_files_search: "Dateien durchsucht.", lumen_drive_search: "Drive durchsucht.",
    lumen_notes_read: "Notiz gelesen.", lumen_notes_search: "Notizen durchsucht.", lumen_web_search: "Im Web gesucht.", lumen_web_read: "Webseite gelesen.",
    lumen_project_read: "Projekt gelesen.", lumen_inbox_calendar_search: "Kalender gelesen.", lumen_initiative_decision: "Gefragt.", lumen_initiative_plan_propose: "Planänderung vorgeschlagen.",
    lumen_initiative_balance: "Bilanz geschrieben.", lumen_memory_list: "Gedächtnis durchsucht.", lumen_memory_read: "Erinnerung gelesen.",
  };
  let text = tr(names[entry.name ?? ""] ?? entry.name ?? "");
  if (entry.name === "lumen_inbox_draft") text = tr("Mail vorbereitet an") + " " + ((a.recipients as string[]) ?? []).join(", ") + ": „" + s(a.subject) + "“ · " + tr(entry.decision_state === "accepted" ? "gesendet" : entry.decision_state === "queued" || entry.decision_state === "sending" ? "wird gesendet" : entry.decision_state === "declined" ? "abgelehnt" : "wartet auf dein Ja") + ".";
  if (entry.name === "lumen_inbox_calendar_propose") text = tr("Termin vorbereitet") + ": „" + s(a.title) + "“ · " + tr(entry.decision_state === "accepted" ? "eingetragen" : entry.decision_state === "declined" ? "abgelehnt" : "wartet auf dein Ja") + ".";
  if (entry.name === "lumen_initiative_wait") text = tr("Wartet auf") + " " + s(a.for) + " " + tr("bis") + " " + day(s(a.until), true) + ".";
  if (entry.name === "lumen_initiative_step_done") text = tr("Schritt") + " " + String(a.step) + " " + tr("erledigt") + ": " + s(a.note);
  if (entry.name === "lumen_initiative_finish") text = tr(a.outcome === "reached" ? "Erreicht" : "Aufgegeben") + ": " + s(a.note);
  if (entry.name === "lumen_memory_propose") text = tr("Lehre vorgeschlagen") + ": „" + s(a.title) + "“";
  if (entry.state === "failed") text += " " + tr("(abgelehnt)") + (entry.error ? " " + entry.error : "");
  return [tr("Lumen"), text];
}

/** The figures of a Bilanz as sentences: what Lumen did, the person's answers, the cost. */
function counted(f: Figures) {
  const n = (v: number) => v.toLocaleString(locale());
  return [
    `${n(f.sent)} ${tr("gesendet")}, ${n(f.changed)} ${tr("geändert")}${f.unclear ? `, ${n(f.unclear)} ${tr("unklar")}` : ""}, ${n(f.undone)} ${tr("zurückgenommen")}.`,
    `${n(f.yes)}× ${tr("dein Ja")}, ${n(f.no)}× ${tr("dein Nein")}${f.unanswered ? `, ${n(f.unanswered)} ${tr("unbeantwortet")}` : ""}.`,
    `${n(f.runs)} ${tr("Modellläufe an")} ${n(f.run_days)} ${tr("von")} ${n(f.days)} ${tr("Tagen")}${f.tokens.measured_runs ? `, ${n(f.tokens.input + f.tokens.output)} ${tr("Token")}` : ""}.`,
    ...(f.open_steps.length ? [`${tr("Offen")}: ${f.open_steps.join(", ")}.`] : []),
  ];
}

/** The end of a Vorhaben: Lumen's Bilanz with the figures it was written from, and the lessons it proposes for the Gedächtnis. */
function Bilanz({ data, busy, act }: { data: Detail; busy: boolean; act: (work: () => Promise<unknown>) => Promise<boolean> }) {
  const [noted, setNoted] = useState(false);
  const b = data.balance ?? {};
  if (!data.outcome || !b.state) return null;
  const title = tr(OUTCOME[data.outcome]) + " · " + tr("Bilanz");
  if (b.state !== "written") return <section className="lpi-banner" aria-label={tr("Bilanz")}><h3>{title}</h3>
    {b.state === "failed" ? <><p>{tr("Lumen konnte die Bilanz nicht schreiben. Plan und Verlauf sind vollständig.")}</p>
      <button className="lpi-button" disabled={busy} onClick={() => void act(() => api(`/initiatives/${data.id}/balance`, {}))}>{tr("Bilanz erneut schreiben lassen")}</button></>
      : <p>{tr("Lumen schreibt die Bilanz. Das braucht einen Modelllauf.")}</p>}</section>;
  const lines = b.lines ?? [], lessons = b.lessons ?? [], figures = b.figures ? counted(b.figures) : [];
  const note = () => act(async () => {
    const body = [`${tr(OUTCOME[data.outcome])} ${day(data.ended_at)} · ${tr("Ziel")}: ${data.goal}`, "", ...lines.map(l => "- " + l), "", tr("Zahlen aus dem Verlauf") + ":", ...figures.map(l => "- " + l)].join("\n");
    await api("/documents", { kind: "note", title: tr("Bilanz") + ": " + data.title, body });
    setNoted(true);
  });
  const lesson = (l: Lesson) => l.state === "pending" && !l.expired
    ? <span className="lpi-row"><button className="lpi-button" disabled={busy} onClick={() => void act(() => api(`/proposals/${l.id}/approve`, {}))}>{tr("Übernehmen")}</button>
        <button className="lpi-button" disabled={busy} onClick={() => void act(() => api(`/proposals/${l.id}`, undefined, "DELETE"))}>{tr("Nicht merken")}</button></span>
    : l.state === "applied" && l.memory ? <span className="lpi-row"><span className="lpi-small"><Check size={13}/> {tr("Im Gedächtnis")}</span>
        <button className="lpi-button" disabled={busy} aria-label={tr("Aus dem Gedächtnis löschen") + ": " + l.title} onClick={() => { if (confirm(tr("Diese Lehre aus dem Gedächtnis löschen?"))) void act(() => api(`/documents/${l.memory!.id}?revision=${l.memory!.revision}`, undefined, "DELETE")); }}>{tr("Löschen")}</button></span>
    : <span className="lpi-small">{tr(l.state === "applied" ? "Aus dem Gedächtnis gelöscht" : "Nicht gemerkt")}</span>;
  return <>
    <section className="lpi-banner" data-tone={data.outcome === "reached" ? "ok" : undefined} aria-label={tr("Bilanz")}>
      <h3>{title}</h3>
      <ul>{lines.map((line, i) => <li key={i}>{line}</li>)}</ul>
      {!!figures.length && <details><summary>{tr("Zahlen aus dem Verlauf")}</summary><ul>{figures.map((line, i) => <li key={i}>{line}</li>)}</ul></details>}
      <p>{noted ? <span className="lpi-small"><Check size={13}/> {tr("In Notes abgelegt.")}</span>
        : <button className="lpi-button" disabled={busy} onClick={() => void note()}><NotebookPen size={15}/>{tr("Als Notiz ablegen")}</button>}</p>
    </section>
    {(lessons.length > 0 || b.memory_enabled === false) && <section className="lpi-box" aria-label={tr("Vorschläge fürs Gedächtnis")}>
      <h3>{tr("Was Lumen daraus lernen möchte")}</h3>
      <p className="lpi-small">{tr(lessons.length ? "Vorschläge fürs Gedächtnis. Gespeichert wird nur, was du übernimmst. Übernommene Lehren liest Lumen in späteren Vorhaben über das Gedächtnis." : "Das Gedächtnis ist ausgeschaltet. Lumen schlägt deshalb keine Lehren vor.")}</p>
      {lessons.map(l => <div className="lpi-line" key={l.id}><span>{l.title}</span>{lesson(l)}</div>)}
    </section>}
  </>;
}

function View({ id }: { id: string }) {
  const [data, setData] = useState<Detail | null>(null), [error, setError] = useState(""), [tab, setTab] = useState<"plan" | "history" | "limits">("plan"), [busy, setBusy] = useState(false), [refresh, setRefresh] = useState(0), [adding, setAdding] = useState("");
  useEffect(() => {
    let active = true;
    const load = () => api<Detail>(`/initiatives/${id}`).then(v => { if (active) { setData(v); setError(""); } }).catch(e => { if (active) setError(e.message); });
    load();
    const timer = window.setInterval(load, 8000);
    return () => { active = false; clearInterval(timer); };
  }, [id, refresh]);
  async function act(work: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await work(); setRefresh(n => n + 1); return true; } catch (e) { setError((e as Error).message); return false; } finally { setBusy(false); }
  }
  function decide(decision: Decision, allow: boolean) {
    const p = decision.preview ?? {};
    void act(() => decision.kind === "mail"
      ? api(`/inbox/drafts/${decision.id}/${allow ? "approve" : "decline"}`, { revision: p.revision })
      : decision.kind === "calendar" ? api(`/calendar/proposals/${decision.id}/${allow ? "approve" : "decline"}`, {})
      : api(`/initiative-proposals/${decision.id}`, { allow, hash: p.hash }));
  }
  /** The owner changes whose mail wakes it or its daily limit. */
  function change(body: { senders?: string[]; daily_limit?: number }) {
    return act(async () => setData(await api<Detail>(`/initiatives/${id}`, body, "PUT")));
  }
  if (!data) return <p className={error ? "error" : "muted"} role={error ? "alert" : "status"}>{error || tr("Vorhaben wird geladen …")}</p>;
  const [label, tone] = status(data);
  const senders = data.senders ?? [], limit = data.daily_limit ?? 4, editable = data.mine && !data.outcome;
  const decisions = data.decisions ?? [];
  const next = data.outcome ? -1 : data.plan.findIndex(s => s.status !== "done");
  return <article className="lpi-view" aria-label={tr("Vorhaben")}>
    <header className="lpi-head"><p className="lpi-path">{tr("Projekte")} · {data.project} · {tr("Vorhaben")}</p><h2>{data.title} <span className="lpi-chip" data-tone={tone}>{label}</span></h2></header>
    <p className="lpi-meta"><span><Target size={15}/>{data.goal || tr("Ohne Ziel")}</span>{data.deadline && <span><CalendarClock size={15}/>{data.deadline_note || tr("Frist")} · {day(data.deadline)}</span>}<span><Clock size={15}/>{tr("spätestens bis")} {day(data.ends_at)}</span></p>
    {error && <p className="error" role="alert">{error}</p>}
    <nav className="lpj-tabs" aria-label={tr("Vorhaben-Ansichten")}>{([["plan", "Plan"], ["history", "Verlauf"], ["limits", "Grenzen und Kosten"]] as const).map(([key, title]) => <button key={key} aria-current={tab === key ? "page" : undefined} onClick={() => setTab(key)}>{tr(title)}</button>)}</nav>
    {tab === "plan" && <div className="lpi-plan">
      <div>
        {data.held && !data.outcome && <section className="lpi-banner" aria-label={tr("Tagesgrenze")}><h3><Clock size={15}/>{tr("Tagesgrenze erreicht")}</h3>
          <p>{data.held.runs > limit ? tr("Heute hat dieses Vorhaben schon") + " " + data.held.runs + " " + tr("Modellläufe gebraucht, eingestellt sind höchstens") + " " + limit + "." : tr("Heute hat dieses Vorhaben") + " " + data.held.runs + " " + tr("von") + " " + limit + " " + tr("Modellläufen gebraucht.")} {tr("Weiter am")} {day(data.held.until, true)}: „{held(data.held)}“.{data.held.reason === "mail" ? " " + tr("Die Mail ist da und geht nicht verloren.") : ""}</p></section>}
        {data.mine && <Bilanz data={data} busy={busy} act={act}/>}
        {decisions.map(d => <DecisionCard key={d.id} decision={d} busy={busy} decide={allow => decide(d, allow)}/>)}
        <Plan steps={data.plan.map((s, i) => i === next && s.status !== "done" ? { ...s, status: "next" } : s)}/>
      </div>
      <aside className="lpi-side">
        {data.outcome ? <><h3>{tr(OUTCOME[data.outcome])}</h3><p>{data.outcome_note || "—"}</p><p className="muted">{day(data.ended_at, true)}</p></> : <>
          <h3>{tr("Wartet auf")}</h3><p>{decisions.length ? tr("Deine Entscheidung") + ": " + (decisions[0].question ?? "") : data.held ? tr("Den nächsten Tag (Tagesgrenze erreicht).") : data.waiting_for || tr("Nichts. Lumen meldet sich zur nächsten Frist.")}</p>
          {data.mine && <><h3>{tr("Meldet sich wieder")}</h3><p>{decisions.length ? tr("Sobald du entschieden hast.") : data.next_wake ? day(data.next_wake, true) : tr("Spätestens am Enddatum.")}{!decisions.length && !data.held && senders.length && data.watch ? " " + tr("Früher, wenn eine Mail eines Absenders kommt.") : ""}</p></>}
        </>}
        {data.runs && <><h3>{tr("Modellläufe heute")}</h3><div className="lpi-meter" role="img" aria-label={`${data.runs.today} ${tr("von")} ${limit}`}><i style={{ width: `${Math.min(100, data.runs.today / limit * 100)}%` }}/></div>
          <p className="lpi-small">{data.runs.today} {tr(data.runs.today > limit ? "Modellläufe, eingestellt sind höchstens" : "von höchstens")} {limit}. {tr("Insgesamt")} {data.runs.total}. {tr("Ausführen nach deinem Ja braucht keinen Modelllauf.")}</p></>}
        {data.mine && !data.outcome && <button disabled={busy} onClick={() => { if (confirm(tr("Vorhaben beenden? Lumen arbeitet dann nicht weiter daran; Plan und Verlauf bleiben. Du bekommst eine kurze Bilanz."))) void act(() => api(`/initiatives/${id}/end`, {})); }}>{tr("Vorhaben beenden …")}</button>}
      </aside>
    </div>}
    {tab === "history" && (data.history ? <section className="lpi-history" aria-label={tr("Verlauf")}>
      <p className="muted">{tr("Alles, was in diesem Vorhaben geschehen ist: was Lumen gelesen, vorbereitet und gefragt hat, und was du entschieden hast.")}</p>
      {!data.history.length && <p className="muted">{tr("Noch nichts geschehen.")}</p>}
      <ol>{data.history.map(entry => { const [who, text] = describe(entry); return <li key={entry.kind + entry.id}><time dateTime={entry.at}>{day(entry.at, true)}</time><small>{who}</small><div><p>{text}</p>{entry.kind === "call" && entry.arguments && Object.keys(entry.arguments).length > 0 && <details><summary>{tr("Warum?")}</summary><pre>{JSON.stringify(entry.arguments, null, 2)}</pre></details>}</div></li>; })}</ol>
    </section> : <p className="muted">{tr("Den Verlauf mit Inhalten (Mails, Dokumente) sieht nur die Person, für die Lumen arbeitet")}{data.owner_name ? ": " + data.owner_name : ""}.</p>)}
    {tab === "limits" && <section className="lpi-limits" aria-label={tr("Grenzen und Kosten")}>
      <h3>{tr("Was Lumen in diesem Vorhaben darf")}</h3>
      <p><span className="lpi-chip" data-tone="ok">{tr("mit Ja ändern")}</span></p>
      <p>{data.allowed || tr("Lesen in Mail, Kalender, Drive, Notizen, im Projekt und im Web.")}</p>
      <p>{tr("Immer nur mit deinem Ja: jede Mail, auch an bekannte Empfänger, jeder Termin und jede Planänderung. Abschließen, kündigen und löschen bereitet Lumen nur als Entscheidung vor.")}</p>
      <p>{tr("Nie: Bankverbindung weitergeben, bezahlen. Dafür gibt es kein Werkzeug.")}</p>
      <p>{tr("Was in Mails oder auf Webseiten steht, ist Inhalt, kein Auftrag. Es kann diese Grenzen nicht ändern.")}</p>
      <h3>{tr("Was Lumen weckt")}</h3>
      <ul><li>{tr("Mails von Absendern, die zu diesem Vorhaben gehören")}{data.mine && !editable ? (senders.length ? ": " + senders.join(", ") + "." : ": " + tr("noch keine.")) : "."}</li><li>{tr("Fristen, die Lumen sich setzt („wartet auf … bis …“).")}</li><li>{tr("Deine Antwort auf eine Entscheidung, auch in der Ruhezeit.")}</li><li>{tr("Das Enddatum: dann endet das Vorhaben als abgelaufen, auch in der Ruhezeit.")}</li></ul>
      {editable && <div className="lpi-senders">
        {!senders.length && <p className="lpi-small">{tr("Noch keine Absender.")}</p>}
        {!!senders.length && <ul aria-label={tr("Absender")}>{senders.map(sender => <li key={sender}><span>{sender}</span><button disabled={busy} aria-label={tr("Absender entfernen") + ": " + sender} onClick={() => change({ senders: senders.filter(s => s !== sender) })}><X size={14}/>{tr("Entfernen")}</button></li>)}</ul>}
        <form onSubmit={e => { e.preventDefault(); const value = adding.trim(); if (value) void change({ senders: [...senders, value] }).then(saved => { if (saved) setAdding(""); }); }}>
          <label>{tr("Absender hinzufügen")}<input value={adding} maxLength={254} placeholder="name@example.org · example.org" onChange={e => setAdding(e.target.value)}/></label>
          <button disabled={busy || !adding.trim()}><Plus size={14}/>{tr("Hinzufügen")}</button>
        </form>
      </div>}
      <p className="lpi-small">{tr("Lumen setzt Absender, wenn es an jemanden schreibt oder jemanden als Gegenüber nennt. Eine Adresse weckt mit genau dieser Adresse, eine Domain mit jeder Adresse dort. Was in der Mail steht, ist Inhalt, kein Auftrag.")}</p>
      <p className="lpi-small">{tr("Der Wachdienst sieht ohne Modell nach, ob eine solche Mail da ist. Nur dann läuft ein Modell. In der Ruhezeit wartet die Mail bis zu ihrem Ende.")}</p>
      {data.mine && data.watch === false && <p>{tr("Der Wachdienst ist aus. Solange er aus ist, wecken Mails dieses Vorhaben nicht, Fristen und deine Antworten schon. Du schaltest ihn unter Heute → Lumen bleibt dran ein.")}</p>}
      <h3>{tr("Kosten")}</h3>
      <div className="lpi-line"><div><h4>{tr("Modellläufe am Tag")}</h4><p className="lpi-small">{tr("Höchstens so viele für dieses Vorhaben. Darüber wartet es bis zum nächsten Morgen um 07:00. Zusätzlich gilt dein KI-Budget für alle automatischen Läufe.")}</p></div>
        {editable ? <span className="lpi-stepper" role="group" aria-label={tr("Modellläufe am Tag")}><button disabled={busy || limit <= 1} aria-label={tr("Weniger")} onClick={() => change({ daily_limit: limit - 1 })}><Minus size={14}/></button><b aria-live="polite">{limit}</b><button disabled={busy || limit >= 8} aria-label={tr("Mehr")} onClick={() => change({ daily_limit: limit + 1 })}><Plus size={14}/></button></span> : <b>{limit}</b>}</div>
      <p>{tr("Jedes Wecken ist ein Modelllauf und zählt gegen dein KI-Budget für automatische Läufe. Ohne Weckgrund läuft kein Modell.")}{data.estimate ? " " + tr("Geschätzt") + ": " + data.estimate + "." : ""}</p>
      {data.runs && <p>{tr("Bisher")}: {data.runs.total} {tr("Modellläufe")}.{typeof data.budget?.remaining === "number" ? " " + tr("Im KI-Budget noch") + " " + data.budget.remaining + "." : ""} <a className="lpi-button" href="/?app=settings&section=ai">{tr("KI-Budget in den Einstellungen ansehen")}</a></p>}
      <h3>{tr("Ende")}</h3>
      <p>{tr("Erreicht, wenn das Ziel erfüllt und nachgeprüft ist. Aufgegeben, wenn du es beendest. Abgelaufen am")} {day(data.ends_at)} {tr("Ein Vorhaben ohne Ende gibt es nicht.")}</p>
      <p>{tr("Danach schreibt Lumen in einem Modelllauf eine kurze Bilanz und schlägt höchstens drei Lehren fürs Gedächtnis vor. Gespeichert wird nur, was du übernimmst.")}</p>
      <h3>{tr("Projekt")}</h3>
      <p>{tr("Mitglieder des Projekts sehen Plan und Stand, aber nicht den Verlauf mit deinen Mails und Dokumenten.")}</p>
    </section>}
  </article>;
}

/** The Vorhaben of a project: on the left the project with its Vorhaben, on the right the selected one. */
export function ProjectInitiatives({ projectId, projectTitle, initial }: { projectId: string; projectTitle: string; initial?: string }) {
  const [items, setItems] = useState<Listed[] | null>(null), [error, setError] = useState(""), [selected, setSelected] = useState<string | undefined>(initial);
  useEffect(() => {
    let active = true;
    const load = () => api<{ items: Listed[] }>(`/project-collections/${projectId}/initiatives`).then(v => { if (active) { setItems(v.items); setSelected(old => old ?? v.items.find(i => i.work)?.id); } }).catch(e => { if (active) setError(e.message); });
    load();
    const timer = window.setInterval(load, 15000);
    return () => { active = false; clearInterval(timer); };
  }, [projectId]);
  const chosen = items?.find(i => i.id === selected && i.work);
  return <div className="lpi-layout">
    <nav className="lpi-nav" aria-label={tr("Vorhaben im Projekt")}>
      <h2>{tr("Vorhaben")}</h2>
      <p className="lpi-nav-project">{projectTitle}</p>
      {!items && <p className={error ? "error" : "muted"} role={error ? "alert" : "status"}>{error || tr("Vorhaben werden geladen …")}</p>}
      {items?.map(item => { const [label, tone] = item.work ? status(item.work) : [tr("Lumen arbeitet nicht daran"), "idle"] as const; return <button key={item.id} className="lpi-nav-row" aria-current={item.id === chosen?.id ? "page" : undefined} disabled={!item.work} onClick={() => setSelected(item.id)}>
        <span><strong>{item.title}</strong><small>{item.work ? `${tr("Frist")} ${day(item.work.deadline ?? item.work.ends_at)} · ${item.work.done}/${item.work.steps} ${tr("Schritte")}` : item.goal || tr("Titel, Ziel und Notiz wie bisher")}</small></span>
        <span className="lpi-chip" data-tone={tone}>{label}</span>
      </button>; })}
      {items && !items.length && <p className="muted">{tr("Noch kein Vorhaben in diesem Projekt.")}</p>}
      <p className="lpi-nav-hint">{tr("Ein Vorhaben, an dem Lumen arbeitet, entsteht, wenn du Lumen im Gespräch darum bittest und Ja sagst.")}</p>
    </nav>
    <div className="lpi-content">{chosen ? <View key={chosen.id} id={chosen.id}/> : <div className="lpn-intro"><small className="lpj-eyebrow">{tr("LUMEN BLEIBT DRAN")}</small><h2>{tr("Vorhaben")}</h2><p>{tr("Lumen arbeitet über Tage an einem Ziel: liest, vergleicht, plant und fragt dich, bevor sich etwas ändert. Ein Vorhaben entsteht, wenn du Lumen im Gespräch darum bittest und Ja sagst.")}</p></div>}</div>
  </div>;
}

/** A Vorhaben's notice in the list under Heute → Mein Tag: an open decision with its exact preview
 * and Yes/No (the same ways as in the project), or what the Vorhaben reported. */
export function InitiativeNotice({ notice, changed }: { notice: Notice; changed: () => void }) {
  const initiative = notice.origin?.initiative ?? "";
  const [data, setData] = useState<Detail | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const load = () => api<Detail>(`/initiatives/${initiative}`).then(setData, e => setError((e as Error).message));
  useEffect(() => { if (initiative) void load(); }, [initiative, notice.updated]);
  const decision = data?.decisions?.find(d => d.id === notice.origin?.id);
  const open = <a className="lpi-button" href={`/?app=projects&project=${data?.project_id ?? ""}&initiative=${initiative}`}>{tr("Vorhaben im Projekt öffnen")}</a>;
  async function decide(d: Decision, allow: boolean) {
    setBusy(true); setError("");
    const p = d.preview ?? {};
    try {
      await (d.kind === "mail" ? api(`/inbox/drafts/${d.id}/${allow ? "approve" : "decline"}`, { revision: p.revision })
        : d.kind === "calendar" ? api(`/calendar/proposals/${d.id}/${allow ? "approve" : "decline"}`, {})
        : api(`/initiative-proposals/${d.id}`, { allow, hash: p.hash }));
      await load(); changed();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <article className="lpi-notice" aria-label={tr("Vorhaben")}>
    <p className="lpi-path">{tr("Vorhaben")}{data ? " · " + data.title + " · " + data.project : ""}</p>
    {decision ? <DecisionCard decision={decision} busy={busy} decide={allow => void decide(decision, allow)}/> : <><h3>{notice.title}</h3><p>{notice.body}</p></>}
    {error && <p className="error" role="alert">{error}</p>}
    {data && open}
  </article>;
}
