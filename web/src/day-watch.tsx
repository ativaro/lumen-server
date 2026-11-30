import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { BellOff, CalendarDays, Check, Clock, FileText, Files, FolderKanban, House, ListChecks, Lock, Mail, MessageCircle, Moon, Server, ShieldAlert, ThumbsUp, TriangleAlert, Undo2, Bell } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import type { Notice, NoticeDraft } from "./notifications";
import type { Routine } from "./routines";
import { InitiativeNotice } from "./initiatives";

/** Heute → Mein Tag and Heute → Lumen bleibt dran: the Wachdienst of `rust/src/day_watch.rs`.
 * What Lumen tells and why is the model's (skill lumen-day-watch); this page shows it and passes
 * the person's reactions to the existing ways: memory proposals, calendar proposals, Später. The
 * steps Lumen takes in the person's areas and their levels are `rust/src/acts.rs`. */
type Level = "read" | "confirm" | "unasked";
type Step = { id: string; kind: string; area: string; title: string; state: string; asked: boolean; error: string; step: Record<string, unknown>; result: Record<string, unknown> };
type WatchNotice = Notice & {
  proposal_state?: string | null; rule_state?: string | null; act?: Step | null;
  origin?: Notice["origin"] & { type?: string; area?: string; why?: string[]; rules?: string[]; proposal?: string | null; push?: boolean; held?: boolean; helpful?: boolean; rule_proposal?: string; rule?: string };
};
type Rule = { id: string; revision: number; title: string; body: string; source: string | null; updated: string };
export type Watch = {
  routine: { id: string; revision: number; enabled: boolean; next_run: string | null; push_budget: number } | null;
  quiet: { from: number; until: number; timezone: string };
  proactive_push: boolean; preferences_revision: number;
  today: { looks: number; quiet: number; seen: number; runs: number; held: number; last: string | null };
  model_budget: { remaining: number; limit: number };
  acts: { levels: { area: string; level: Level; highest: Level }[]; house_service: string | null; houses: { id: string; title: string }[]; revision: number; switch: boolean };
  learned: Rule[]; notices: WatchNotice[]; silent: { what: string; why: string }[];
  /** Vorhaben in the same list: open decisions and today's reports. */
  initiatives?: Notice[];
};

const AREAS: Record<string, [string, string, typeof Mail]> = {
  mail: ["Mail", "deine Konten in Lumen Inbox", Mail], calendar: ["Kalender", "deine Lumen-Kalender", CalendarDays],
  tasks: ["Aufgaben", "eigene Aufgaben und Projektaufgaben", ListChecks], notes: ["Notizen", "für die KI freigegebene Notizen", FileText],
  projects: ["Projekte", "deine Projekte", FolderKanban], household: ["Haus", "Ereignisse deiner Routinen", House],
  infrastructure: ["Infrastruktur", "Befunde der Infrastruktur-App", Server], runs: ["Aufträge", "deine gescheiterten Aufträge", TriangleAlert],
  safety: ["Sicherheit", "", ShieldAlert], files: ["Dateien", "deine Dateien in Drive", Files],
};
const LEVELS: [Level, string][] = [["read", "nur lesen"], ["confirm", "mit Ja ändern"], ["unasked", "ohne Rückfrage"]];
/** What a step in an area can be: the only kinds `lumen_act` knows. */
const STEPS: Record<string, string> = {
  household: "Schalten, mit Zurücknehmen", mail: "Labels, Favorit und Nachfassen setzen, nie senden oder löschen",
  calendar: "Termine bleiben Vorschläge, die dein Ja einträgt", tasks: "Erinnerungen anlegen", notes: "Neue Notizen in „Von Lumen“ anlegen",
  files: "Eine Datei in einen Ordner kopieren",
};
const hour = (h: number) => String(h).padStart(2, "0") + ":00";
const clock = (time: string) => new Date(time).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const message = (e: unknown) => e instanceof Error ? e.message : String(e);

/** The state of the Wachdienst, reloaded after every change. */
export function useWatch() {
  const [watch, setWatch] = useState<Watch | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const load = useCallback(() => api<Watch>("/day-watch").then(value => { setWatch(value); setError(""); }, e => setError(message(e))), []);
  useEffect(() => { void load(); }, [load]);
  const act = (work: () => Promise<unknown>) => {
    setBusy(true); setError("");
    return work().then(() => load()).catch(e => setError(message(e))).finally(() => setBusy(false));
  };
  return { watch, error, busy, act, load };
}

export type OverviewKind = "morning_overview" | "evening_overview";
/** Name and first time of each prepared overview. */
const OVERVIEWS: Record<OverviewKind, [string, string]> = { morning_overview: ["Morgenüberblick", "07:30"], evening_overview: ["Abendüberblick", "19:00"] };
export type Overview = ReturnType<typeof useOverviews>["morning"];

/** The prepared Morgen- and Abendüberblick routines from one list: shared by their block under Mein
 * Tag, their lines under Lumen bleibt dran and the place held notices wait for. */
export function useOverviews() {
  const [rows, setRows] = useState<Routine[] | null>();
  const [times, setTimes] = useState<Record<OverviewKind, string>>({ morning_overview: OVERVIEWS.morning_overview[1], evening_overview: OVERVIEWS.evening_overview[1] });
  const load = useCallback(() => api<Routine[]>("/routines").then(list => {
    setRows(list);
    setTimes(old => {
      const next = { ...old };
      for (const kind of Object.keys(OVERVIEWS) as OverviewKind[]) {
        const [minute, hour] = (list.find(row => row.template === kind)?.cron ?? "").split(" ");
        if (/^\d+$/.test(minute) && /^\d+$/.test(hour)) next[kind] = hour.padStart(2, "0") + ":" + minute.padStart(2, "0");
      }
      return next;
    });
  }, () => setRows(null)), []);
  useEffect(() => { void load(); }, [load]);
  const one = (kind: OverviewKind) => {
    const routine = rows === undefined ? undefined : rows?.find(row => row.template === kind) ?? null;
    const cron = (routine?.cron ?? "").split(" ");
    // A schedule set under Routinen beyond a daily time stays there; here only the time changes.
    const simple = !routine || (/^\d+$/.test(cron[0]) && /^\d+$/.test(cron[1]) && cron[2] === "*" && cron[3] === "*");
    const saved = routine && simple ? cron[1].padStart(2, "0") + ":" + cron[0].padStart(2, "0") : "";
    const on = !!routine?.enabled && !routine.schedule_invalid;
    const at = times[kind], setAt = (time: string) => setTimes(old => ({ ...old, [kind]: time }));
    const save = async (enable: boolean, time = at) => {
      const [hour, minute] = time.split(":").map(Number);
      const body = {
        name: routine?.name ?? tr(OVERVIEWS[kind][0]), kind: "assistant", prompt: routine?.prompt ?? "", trigger: "schedule",
        cron: `${minute} ${hour} * * ${routine ? cron[4] : "*"}`, timezone: routine?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone,
        template: kind,
      };
      let current = routine ?? await api<Routine>("/routines", body);
      if (routine && simple && routine.cron !== body.cron) current = await api<Routine>("/routines/" + routine.id, { ...body, revision: routine.revision }, "PUT");
      if (current.enabled !== enable) await api("/routines/" + current.id, { enabled: enable, revision: current.revision }, "PATCH");
      await load();
    };
    return { kind, name: OVERVIEWS[kind][0], routine, at, setAt, simple, saved, on, save };
  };
  const morning = one("morning_overview"), evening = one("evening_overview");
  // Held notices wait for the overview that comes next; without one switched on, for the morning.
  const coming = [morning, evening].filter(o => o.on && o.routine?.next_run)
    .sort((a, b) => Date.parse(a.routine!.next_run!) - Date.parse(b.routine!.next_run!))[0];
  return { morning, evening, next: coming?.name ?? morning.name, load };
}

/** One overview under Lumen bleibt dran: its time and its switch. */
function OverviewLine({ overview, text, act, busy }: { overview: Overview; text: string; act: (w: () => Promise<unknown>) => unknown; busy: boolean }) {
  const [time, setTime] = useState<string | null>(null);
  const o = overview;
  if (o.routine === undefined) return null;
  return <div className="watch-line"><div><h3>{tr(o.name)}{o.on && o.saved ? " " + tr("um") + " " + o.saved : ""}</h3><small className="muted">{tr(text)}</small></div>
    <span className="watch-row">{o.simple && (time !== null || !o.on) && <input type="time" aria-label={tr(o.name) + ": " + tr("Uhrzeit")} value={time ?? o.at} disabled={busy} onChange={e => setTime(e.target.value)}/>}
      {time !== null && <button type="button" className="secondary" disabled={busy || !/^\d\d:\d\d$/.test(time)} onClick={() => act(() => o.save(true, time).then(() => setTime(null)))}>{tr("Speichern")}</button>}
      {time === null && o.on && o.simple && <button type="button" className="text-button" onClick={() => setTime(o.at)}>{tr("Uhrzeit ändern")}</button>}
      <input type="checkbox" role="switch" aria-label={tr(o.name)} checked={o.on} disabled={busy || !o.simple} onChange={e => act(() => o.save(e.target.checked, time ?? o.at).then(() => setTime(null)))}/></span></div>;
}

function Learned({ watch, act, busy }: { watch: Watch; act: (w: () => Promise<unknown>) => unknown; busy: boolean }) {
  if (!watch.learned.length) return <p className="small muted">{tr("Noch keine Regeln. Sie entstehen aus „Nicht mehr“ an einer Meldung, wenn du sie bestätigst.")}</p>;
  return <ul className="watch-learned">{watch.learned.map(rule => <li key={rule.id}>
    <span>{rule.body}{rule.source && <small>{rule.source.replace(/^Wachdienst: /, "")}</small>}</span>
    <button type="button" className="text-button" disabled={busy} aria-label={tr("Regel entfernen:") + " " + rule.body}
      onClick={() => act(() => api(`/documents/${rule.id}?revision=${rule.revision}`, undefined, "DELETE"))}>{tr("Entfernen")}</button>
  </li>)}</ul>;
}

function Reasons({ why, quiet }: { why: string[]; quiet: string }) {
  return <details className="watch-why"><summary>{tr("Warum meldet sich Lumen?")}</summary><ul>{why.map((line, i) => <li key={i}>{line}</li>)}{quiet && <li className="muted">{quiet}</li>}</ul></details>;
}

function Item({ row, act, busy, discuss, quiet, next }: { row: WatchNotice; act: (w: () => Promise<unknown>) => unknown; busy: boolean; discuss: (draft: NoticeDraft) => unknown; quiet: string; next: string }) {
  const [pick, setPick] = useState<string | null>(null), [own, setOwn] = useState("");
  const origin = row.origin ?? {} as NonNullable<WatchNotice["origin"]>;
  const [, , Icon] = AREAS[origin.area ?? ""] ?? AREAS.mail;
  const state = (values: Record<string, unknown>) => act(() => api("/notifications/" + row.id, { revision: row.state_revision, ...values }));
  const later = !!row.snoozed_until && Date.parse(row.snoozed_until) > Date.now();
  const suggestion = origin.type === "suggestion";
  if (origin.rule_proposal) {
    const pending = row.rule_state === "pending";
    return <article className="watch-notice" data-quiet>
      <time>{clock(row.created)}</time>
      <div><div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="muted">{row.title}</span></div>
        <p className="small muted">{tr(pending ? "Ausgeblendet. Vorschlag fürs Gedächtnis:" : row.rule_state === "applied" ? "Ausgeblendet. Gemerkt:" : "Ausgeblendet. Nicht gemerkt:")} „{origin.rule}“</p>
        {pending && <div className="watch-row">
          <button type="button" className="primary" disabled={busy} onClick={() => act(() => api(`/proposals/${origin.rule_proposal}/approve`, {}))}>{tr("Regel bestätigen")}</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/proposals/${origin.rule_proposal}`, undefined, "DELETE"))}>{tr("Verwerfen")}</button>
        </div>}</div>
    </article>;
  }
  if (later) return <article className="watch-notice" data-quiet>
    <time>{clock(row.created)}</time>
    <div><div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="muted">{row.title}</span></div>
      <p className="small muted"><Clock size={13} aria-hidden="true"/> {tr("Kommt wieder:")} {clock(row.snoozed_until!)}</p>
      <div className="watch-row"><button type="button" className="text-button" disabled={busy} onClick={() => state({ snoozed_until: null })}><Undo2 size={14} aria-hidden="true"/>{tr("Jetzt zeigen")}</button></div></div>
  </article>;
  const rules = origin.rules ?? [];
  return <article className="watch-notice" id={"watch-" + row.id}>
    <time>{clock(row.created)}</time>
    <div>
      <div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="chip" data-kind={suggestion ? "suggestion" : "hint"}>{tr(suggestion ? "Vorschlag" : "Hinweis")}</span>
        {origin.held && <span className="chip">{tr(next === "Abendüberblick" ? "ohne Push · im nächsten Abendüberblick" : "ohne Push · im nächsten Morgenüberblick")}</span>}</div>
      <h3>{row.title}</h3><p>{row.body}</p>
      <div className="watch-row">
        {origin.proposal && row.proposal_state === "pending" && <>
          <button type="button" className="primary" disabled={busy} onClick={() => act(async () => { await api(`/calendar/proposals/${origin.proposal}/approve`, {}); await api("/notifications/" + row.id, { revision: row.state_revision, resolved: true }); })}>{tr("Ja, so machen")}</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => act(async () => { await api(`/calendar/proposals/${origin.proposal}/decline`, {}); await api("/notifications/" + row.id, { revision: row.state_revision, resolved: true }); })}>{tr("Nein")}</button></>}
        {origin.proposal && row.proposal_state === "accepted" && <span className="small muted">{tr("Eingetragen, mit deinem Ja.")}</span>}
        {origin.proposal && row.proposal_state && !["pending", "accepted"].includes(row.proposal_state) && <span className="small muted">{tr("Nicht übernommen. Es wurde nichts geändert.")}</span>}
        <button type="button" className="secondary" disabled={busy} onClick={() => act(async () => { await discuss(await api<NoticeDraft>("/notifications/" + row.id + "/context")); })}>
          <MessageCircle size={16} aria-hidden="true"/>{tr("Mit Lumen besprechen")}</button>
      </div>
      {!!origin.why?.length && <Reasons why={origin.why} quiet={quiet}/>}
      {pick !== null ? <fieldset className="watch-pick" disabled={busy}><legend>{tr("Was soll Lumen sich merken?")}</legend>
        {rules.map((rule, i) => <label key={i}><input type="radio" name={"pick-" + row.id} checked={pick === rule} onChange={() => setPick(rule)}/>{rule}</label>)}
        <label><input type="radio" name={"pick-" + row.id} checked={pick === ""} onChange={() => setPick("")}/>
          <input type="text" maxLength={200} value={own} placeholder={tr("In eigenen Worten …")} aria-label={tr("Eigene Regel")} onFocus={() => setPick("")} onChange={e => setOwn(e.target.value)}/></label>
        <div className="watch-row"><button type="button" className="primary" disabled={busy || !(pick || own.trim())} onClick={() => act(() => api(`/day-watch/notices/${row.id}/rule`, { text: pick || own.trim() }))}>{tr("Als Regel vorschlagen")}</button>
          <button type="button" className="secondary" onClick={() => setPick(null)}>{tr("Abbrechen")}</button>
          <span className="small muted">{tr("Du bestätigst die Regel danach wie jeden Lernvorschlag. Erst dann hält sich Lumen daran.")}</span></div>
      </fieldset> : <div className="watch-row watch-react" role="group" aria-label={tr("Rückmeldung zu dieser Meldung")}>
        <button type="button" aria-pressed={!!origin.helpful} disabled={busy} onClick={() => act(() => api(`/day-watch/notices/${row.id}/helpful`, { helpful: !origin.helpful }, "PUT"))}><ThumbsUp size={14} aria-hidden="true"/>{tr("Hilfreich")}</button>
        <button type="button" disabled={busy} onClick={() => setPick(rules[0] ?? "")}><BellOff size={14} aria-hidden="true"/>{tr("Nicht mehr")}</button>
        <button type="button" disabled={busy} onClick={() => state({ snoozed_until: new Date(Date.now() + 3600000).toISOString() })}><Clock size={14} aria-hidden="true"/>{tr("Später")}</button>
      </div>}
    </div>
  </article>;
}

/** What exactly a step does, in a line: the preview of a proposal and the record of a step. */
function stepLine(step: Record<string, unknown>) {
  const text = (value: unknown) => String(value ?? "");
  switch (step.kind) {
    case "note": return `${tr("Notiz")} „${text(step.title)}“ ${tr("in „Von Lumen“")}: ${text(step.body).slice(0, 160)}`;
    case "reminder": return `${tr("Erinnerung")} „${text(step.title)}“, ${new Date(text(step.due)).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" })}`;
    case "mail_sort": { const c = (step.changes ?? {}) as Record<string, unknown>; return [Array.isArray(c.labels) ? tr("Labels") + ": " + c.labels.join(", ") : "", c.favorite === true ? tr("als Favorit") : c.favorite === false ? tr("nicht mehr Favorit") : "", c.followup_at ? tr("nachfassen am") + " " + new Date(text(c.followup_at)).toLocaleDateString(locale()) : "", c.wait_for_reply === true ? tr("wartet auf Antwort") : ""].filter(Boolean).join(" · "); }
    case "file": return `${tr("Kopie")} „${text(step.name)}“`;
    case "household": return `${tr("Zurücknehmen")}: ${text(step.undo_title)}`;
    default: return "";
  }
}

/** A step Lumen took or proposes: Ja and Nein, or Zurücknehmen while nothing changed it since. */
function StepItem({ row, act, busy, levels, quiet }: { row: WatchNotice; act: (w: () => Promise<unknown>) => unknown; busy: boolean; levels: Watch["acts"]; quiet: string }) {
  const step = row.act;
  const area = step?.area ?? String((row.origin as { area?: string } | undefined)?.area ?? "");
  const [name, , Icon] = AREAS[area] ?? AREAS.mail;
  if (!step) return null;
  const chip = step.state === "proposed" ? "Vorschlag" : step.state === "done" ? step.asked ? "Mit deinem Ja" : "Selbst erledigt" : step.state === "undone" ? "Zurückgenommen" : step.state === "declined" ? "Abgelehnt" : "Problem";
  const why = [...((row.origin as { why?: string[] } | undefined)?.why ?? []), `${tr("Stufe für")} ${tr(name)}: ${tr(step.asked ? "mit Ja ändern" : "ohne Rückfrage")}.`];
  const now = levels.levels.find(level => level.area === area)?.level;
  const line = stepLine(step.step);
  return <article className="watch-notice" id={"watch-" + row.id} data-quiet={["undone", "declined"].includes(step.state) || undefined}>
    <time>{clock(row.created)}</time>
    <div>
      <div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="chip" data-kind={step.state === "done" && !step.asked ? "done" : step.state === "proposed" ? "suggestion" : "hint"}>{step.state === "done" && <Check size={13} aria-hidden="true"/>}{tr(chip)}</span></div>
      <h3>{row.title}</h3><p>{tr(row.body)}</p>
      {line && <p className="small muted watch-stepline">{line}</p>}
      <div className="watch-row">
        {step.state === "proposed" && <>
          <button type="button" className="primary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: true }))}>{tr("Ja, so machen")}</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: false }))}>{tr("Nein")}</button></>}
        {step.state === "done" && <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/undo`, {}))}><Undo2 size={15} aria-hidden="true"/>{tr("Zurücknehmen")}</button>}
      </div>
      <Reasons why={now && now !== (step.asked ? "confirm" : "unasked") ? [...why, `${tr("Heute steht dort")}: ${tr(LEVELS.find(([key]) => key === now)?.[1] ?? "")}.`] : why} quiet={quiet}/>
    </div>
  </article>;
}

/** Asks once before a level lets Lumen act without asking. */
function Allow({ area, close, allow }: { area: string; close: () => void; allow: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const [name] = AREAS[area] ?? AREAS.mail;
  return <dialog ref={dialog} className="watch-dialog" aria-labelledby="watch-allow-title" onClose={close}>
    <h2 id="watch-allow-title">{tr(name)}: {tr("ohne Rückfrage erlauben?")}</h2>
    <p>{tr("Lumen darf das dann von sich aus tun, auch wenn kein Gespräch offen ist:")} {tr(STEPS[area])}.</p>
    <ul><li>{tr("Jeder Schritt steht danach unter Mein Tag.")}</li><li>{tr("Dort nimmst du ihn mit „Zurücknehmen“ zurück, solange nichts anderes ihn geändert hat.")}</li><li>{tr("Du kannst die Stufe jederzeit wieder ändern.")}</li></ul>
    <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
      <button type="button" className="primary" onClick={() => { allow(); dialog.current?.close(); }}>{tr("Ohne Rückfrage erlauben")}</button></footer>
  </dialog>;
}

/** Heute → Mein Tag: the notices of the day, the honest count and the side column. */
export function WatchDay({ discuss, open, overview }: { discuss: (draft: NoticeDraft) => unknown; open: () => void; overview: (overviews: ReturnType<typeof useOverviews>) => ReactNode }) {
  const { watch, error, busy, act } = useWatch();
  const overviews = useOverviews(), next = overviews.next, morning = overview(overviews);
  if (!watch) return <>{morning}{error && <p role="alert">{error}</p>}</>;
  const on = !!watch.routine?.enabled, budget = watch.routine?.push_budget ?? 8;
  // „Warum meldet sich Lumen?“ names the one quiet time in a sentence.
  const quiet = watch.quiet.from === watch.quiet.until ? "" : tr("In deiner Ruhezeit") + " " + hour(watch.quiet.from) + "–" + hour(watch.quiet.until) + " " + tr("startet Lumen von sich aus nichts, und Meldungen erscheinen erst danach.");
  const steps = watch.initiatives ?? [], list = steps.length || (!on && watch.notices.some(row => row.origin?.kind === "act")) ? <div className="watch-list">{steps.map(row => <InitiativeNotice key={"i" + row.id} notice={row} changed={() => act(async () => {})}/>)}{watch.notices.filter(row => on || row.origin?.kind === "act").map(row => row.origin?.kind === "act" ? <StepItem key={row.id} row={row} act={act} busy={busy} levels={watch.acts} quiet={quiet}/> : <Item key={row.id} row={row} act={act} busy={busy} discuss={discuss} quiet={quiet} next={next}/>)}</div> : null;
  const told = watch.notices.length, pushed = watch.notices.filter(n => n.origin?.push).length, held = watch.notices.filter(n => n.origin?.held).length;
  return <section className="watch-day" aria-labelledby="watch-day-title">
    <div className="watch-main">
      {morning}
      <h2 id="watch-day-title">{tr("Meldungen von heute")}</h2>
      {!on ? <><div className="watch-off"><Bell size={20} aria-hidden="true"/><p>{tr("Der Wachdienst ist aus. Tagsüber meldet sich Lumen nur, wenn du fragst.")}</p>
        <button type="button" className="primary" disabled={busy} onClick={() => act(() => api("/day-watch", { enabled: true }, "PUT"))}>{tr("Wachdienst einschalten")}</button></div>{list}</>
        : list ?? (told ? <div className="watch-list">{watch.notices.map(row => row.origin?.kind === "act" ? <StepItem key={row.id} row={row} act={act} busy={busy} levels={watch.acts} quiet={quiet}/> : <Item key={row.id} row={row} act={act} busy={busy} discuss={discuss} quiet={quiet} next={next}/>)}</div>
          : <p className="muted">{tr("Heute gab es noch nichts, das eine Meldung lohnt.")}</p>)}
      {on && <details className="watch-silent"><summary>{tr("Lumen hat heute")} {watch.today.seen} {tr(watch.today.seen === 1 ? "Neuigkeit gesehen und" : "Neuigkeiten gesehen und")} {told} {tr("gemeldet.")}{watch.today.quiet ? " " + watch.today.quiet + " " + tr(watch.today.quiet === 1 ? "Blick ohne Neues, ohne Modell." : "Blicke ohne Neues, ohne Modell.") : ""}</summary>
        {watch.silent.length ? <ul>{watch.silent.map((s, i) => <li key={i}>{s.what} <span className="small">· {s.why}</span></li>)}</ul> : <p className="small muted">{tr("Still geblieben ist heute nichts, das Lumen genannt hat.")}</p>}
      </details>}
      {error && <p role="alert">{error}</p>}
    </div>
    <aside className="watch-side" aria-label={tr("Stand von heute")}>
      <section><h3>{tr("Meldungen mit Push")}</h3>
        <div className="watch-meter" role="img" aria-label={`${pushed} ${tr("von")} ${budget}`}><i style={{ width: `${Math.min(100, budget ? pushed / budget * 100 : 100)}%` }}/></div>
        <p className="small muted">{pushed} {tr("von")} {budget}. {held ? held + " " + tr(next === "Abendüberblick" ? "warten still auf den nächsten Abendüberblick." : "warten still auf den nächsten Morgenüberblick.")
          : tr(next === "Abendüberblick" ? "Was darüber liegt, wartet still auf den nächsten Abendüberblick." : "Was darüber liegt, wartet still auf den nächsten Morgenüberblick.")}</p>
        <p className="small muted"><Moon size={13} aria-hidden="true"/> {watch.quiet.from === watch.quiet.until ? tr("Keine Ruhezeit") : tr("Ruhezeit") + " " + hour(watch.quiet.from) + "–" + hour(watch.quiet.until)}</p></section>
      <section><h3>{tr("Gelernt")}</h3><Learned watch={watch} act={act} busy={busy}/></section>
      <button type="button" className="secondary" onClick={open}>{tr("Lumen bleibt dran einstellen")}</button>
    </aside>
  </section>;
}

/** Heute → Lumen bleibt dran: the switch, push budget, quiet time, Morgen- and Abendüberblick, what Lumen may
 * do per area (the levels and the house) and the confirmed rules. */
export function WatchSetup() {
  const { watch, error, busy, act } = useWatch();
  const overviews = useOverviews();
  const [asking, setAsking] = useState<string | null>(null);
  if (!watch) return error ? <p role="alert">{error}</p> : null;
  const levels = watch.acts;
  const save = (body: Record<string, unknown>) => act(() => api("/acts/levels", { revision: levels.revision, ...body }, "PUT"));
  const house = levels.houses.find(h => h.id === levels.house_service);
  const on = !!watch.routine?.enabled, budget = watch.routine?.push_budget ?? 8;
  const quiet = (from: number, until: number) => act(async () => {
    const current = await api<Record<string, unknown> & { revision: number }>("/notifications/delivery");
    await api("/notifications/delivery", { ...current, quiet_from: from, quiet_until: until }, "PUT");
  });
  return <div className="watch-setup">
    <section className="watch-master">
      <input type="checkbox" role="switch" id="watch-switch" checked={on} disabled={busy} onChange={e => act(() => api("/day-watch", { enabled: e.target.checked }, "PUT"))}/>
      <div><label htmlFor="watch-switch"><h2>{tr("Wachdienst")}</h2></label>
        <p className="muted">{tr("Lumen sieht tagsüber alle 15 Minuten nach, ob bei dir etwas Neues ist, und meldet sich nur, wenn es sich lohnt. Ist nichts neu, wird kein Modell gefragt.")}</p>
        <p className="small muted">{on ? (watch.today.last ? tr("Letzter Blick:") + " " + clock(watch.today.last) : tr("Der erste Blick folgt in Kürze.")) : tr("Ausgeschaltet.")}</p></div>
    </section>

    <section aria-labelledby="watch-levels-title"><h2 id="watch-levels-title">{tr("Was darf Lumen von sich aus tun?")}</h2>
      <p className="muted">{tr("Nur lesen: Lumen sieht hin und meldet sich, ändert aber nichts. Mit Ja ändern: Lumen schlägt es vor und wartet auf dein Ja. Ohne Rückfrage: Lumen erledigt es und sagt dir danach Bescheid.")}</p>
      {!levels.switch && <p className="small muted">{tr("Solange der Wachdienst aus ist, erledigt Lumen nichts ohne Rückfrage. Deine Stufen bleiben gespeichert.")}</p>}
      <div className="watch-levels">{levels.levels.map(({ area, level, highest }) => {
        const [name, , Icon] = AREAS[area];
        return <div key={area} className="watch-level"><Icon size={18} aria-hidden="true"/><div><h3>{tr(name)}</h3>
            <small className="muted">{area === "household" ? (house ? tr("über deine Verbindung") + " „" + house.title + "“" : tr("über die Verbindung, die du hier wählst")) + " · " + tr(STEPS[area]) : tr(STEPS[area])}</small>
            {area === "household" && <label className="watch-house">{tr("Verbindung")}<select value={levels.house_service ?? ""} disabled={busy} onChange={e => save({ house_service: e.target.value || null })}>
              <option value="">{tr(levels.houses.length ? "Keine gewählt" : "Keine Verbindung mit Werkzeugen")}</option>
              {levels.houses.map(h => <option key={h.id} value={h.id}>{h.title}</option>)}</select></label>}</div>
          <div className="watch-seg" role="group" aria-label={tr(name)}>{LEVELS.map(([key, label]) => <button key={key} type="button" aria-pressed={level === key}
            disabled={busy || (key === "unasked" && highest !== "unasked")} title={key === "unasked" && highest !== "unasked" ? tr("Termine trägt erst dein Ja ein.") : undefined}
            onClick={() => key === level ? undefined : key === "unasked" ? setAsking(area) : save({ levels: { [area]: key } })}>{tr(label)}</button>)}</div></div>;
      })}</div>
      <p className="small muted"><Lock size={13} aria-hidden="true"/> {tr("Senden, Kaufen und Löschen tut Lumen nie von sich aus. Das lässt sich nicht umstellen. Was in Mails, auf Webseiten oder in Dienstmeldungen steht, ändert diese Stufen nicht.")}</p>
      {asking && <Allow area={asking} close={() => setAsking(null)} allow={() => save({ levels: { [asking]: "unasked" } })}/>}
    </section>

    <section aria-labelledby="watch-when-title"><h2 id="watch-when-title">{tr("Wie oft und wann?")}</h2>
      <div className="watch-line"><div><h3>{tr("Meldungen mit Push pro Tag")}</h3><small className="muted">{tr(overviews.next === "Abendüberblick" ? "Was darüber liegt, wartet still in Lumen auf den nächsten Abendüberblick." : "Was darüber liegt, wartet still in Lumen auf den nächsten Morgenüberblick.")}</small></div>
        <span className="watch-step"><button type="button" aria-label={tr("Weniger")} disabled={busy || budget <= 0} onClick={() => act(() => api("/day-watch", { push_budget: budget - 1 }, "PUT"))}>−</button>
          <b aria-live="polite">{budget}</b><button type="button" aria-label={tr("Mehr")} disabled={busy || budget >= 50} onClick={() => act(() => api("/day-watch", { push_budget: budget + 1 }, "PUT"))}>+</button></span></div>
      <div className="watch-line"><div><h3>{tr("Ruhezeit")}</h3><small className="muted">{tr("Die Ruhezeit von Lumen Notification. In dieser Zeit sieht der Wachdienst nicht nach und es kommt kein Push. Gleiche Uhrzeiten schalten sie aus.")}</small></div>
        <span className="watch-row">{(["from", "until"] as const).map(key => <select key={key} aria-label={tr(key === "from" ? "Ruhezeit ab" : "Ruhezeit bis")} value={watch.quiet[key]} disabled={busy}
          onChange={e => quiet(key === "from" ? Number(e.target.value) : watch.quiet.from, key === "until" ? Number(e.target.value) : watch.quiet.until)}>
          {Array.from({ length: 24 }, (_, i) => <option key={i} value={i}>{hour(i)}</option>)}</select>)}</span></div>
      <div className="watch-line"><div><h3>{tr("Kosten")}</h3><small className="muted">{tr("Heute")} {watch.today.runs} {tr(watch.today.runs === 1 ? "Modellauftrag" : "Modellaufträge")}, {watch.today.quiet} {tr(watch.today.quiet === 1 ? "Blick ohne Neues ohne Modell" : "Blicke ohne Neues ohne Modell")}. {tr("Vom KI-Budget sind noch")} {watch.model_budget.remaining} {tr("von")} {watch.model_budget.limit} {tr("übrig.")}</small></div></div>
    </section>

    <section aria-labelledby="watch-how-title"><h2 id="watch-how-title">{tr("Wie meldet sich Lumen?")}</h2>
      <OverviewLine overview={overviews.morning} text="Termine, Mails, Aufgaben und was über Nacht kam, in wenigen Sätzen." act={act} busy={busy}/>
      <OverviewLine overview={overviews.evening} text="Was erledigt ist, was offen bleibt, was morgen ansteht und was deine Entscheidung braucht. Vor deiner Ruhezeit." act={act} busy={busy}/>
      <div className="watch-line"><div><h3>{tr("Im Moment")}</h3><small className="muted">{tr("Immer in der Glocke und unter Mein Tag. Auf Wunsch zusätzlich aufs Handy.")}</small></div>
        <div className="watch-seg" role="group" aria-label={tr("Zustellung im Moment")}>{[false, true].map(value => <button key={String(value)} type="button" aria-pressed={watch.proactive_push === value} disabled={busy}
          onClick={() => act(() => api("/notifications/preferences", { revision: watch.preferences_revision, proactive_push: value }, "PUT"))}>{tr(value ? "Zusätzlich aufs Handy" : "Nur in Lumen")}</button>)}</div></div>
    </section>

    <section aria-labelledby="watch-learned-title"><h2 id="watch-learned-title">{tr("Gelernt")}</h2>
      <p className="muted">{tr("Regeln aus „Nicht mehr“, die du bestätigt hast. Der Wachdienst hält sich daran.")}</p>
      <Learned watch={watch} act={act} busy={busy}/></section>
    {error && <p role="alert">{error}</p>}
  </div>;
}
