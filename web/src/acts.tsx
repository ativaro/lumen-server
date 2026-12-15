import { useCallback, useEffect, useRef, useState } from "react";
import { CalendarDays, Check, FileText, Files, House, ListChecks, Lock, Mail, Undo2 } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";

/** Heute → Lumen bleibt dran: the guardrails of runs nobody watches. What Lumen may do per area
 * (the levels, the one switch of acting on its own and the house) and its steps with Erlauben, Ablehnen and
 * Zurücknehmen are `rust/src/acts.rs`; the one quiet time and the push of its notices are Lumen
 * Notification's. */
type Level = "read" | "confirm" | "unasked";
type Step = { id: string; area: string; title: string; state: string; asked: boolean; error: string; created: string; why: string[]; step: Record<string, unknown> };
type Levels = { levels: { area: string; level: Level; highest: Level }[]; house_service: string | null; houses: { id: string; title: string }[]; autonomous: boolean; revision: number };
type Delivery = Record<string, unknown> & { quiet_from: number; quiet_until: number };
type Push = { revision: number; proactive_push: boolean };

const AREAS: Record<string, [string, typeof Mail]> = {
  mail: ["Mail", Mail], calendar: ["Kalender", CalendarDays], tasks: ["Aufgaben", ListChecks],
  notes: ["Notizen", FileText], household: ["Haus", House], files: ["Dateien", Files],
};
const LEVELS: [Level, string][] = [["read", "nur lesen"], ["confirm", "mit Erlaubnis ändern"], ["unasked", "ohne Rückfrage"]];
/** What a step in an area can be: the only kinds `lumen_act` knows. */
const STEPS: Record<string, string> = {
  household: "Schalten, mit Zurücknehmen", mail: "Labels und Nachfassen setzen, Mails als gelesen oder Favorit markieren und verschieben, nie senden oder löschen",
  calendar: "Termine bleiben Vorschläge; erst deine Erlaubnis trägt sie ein", tasks: "Aufgaben und Erinnerungen anlegen, Projekte ergänzen, Mails und anderes in ein Projekt legen", notes: "Neue Notizen in „Von Lumen“ anlegen",
  files: "Eine Datei in einen Ordner kopieren",
};
const hour = (h: number) => String(h).padStart(2, "0") + ":00";
const message = (e: unknown) => e instanceof Error ? e.message : String(e);

/** The name of a mail folder from its identity (INBOX or a base64 name), as `lumen_inbox_folders` hands it out. */
function folderName(id: string) {
  if (id === "INBOX") return tr("Posteingang");
  try { return new TextDecoder().decode(Uint8Array.from(atob(id.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0))); } catch { return id; }
}

/** What exactly a step does, in a line: the preview of a proposal and the record of a step. */
function stepLine(step: Record<string, unknown>) {
  const text = (value: unknown) => String(value ?? "");
  switch (step.kind) {
    case "note": return `${tr("Notiz")} „${text(step.title)}“ ${tr("in „Von Lumen“")}: ${text(step.body).slice(0, 160)}`;
    case "reminder": return `${tr("Erinnerung")} „${text(step.title)}“, ${new Date(text(step.due)).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" })}`;
    case "mail_sort": { const c = (step.changes ?? {}) as Record<string, unknown>; return [Array.isArray(c.labels) ? tr("Labels") + ": " + c.labels.join(", ") : "", c.followup_at ? tr("nachfassen am") + " " + new Date(text(c.followup_at)).toLocaleDateString(locale()) : "", c.wait_for_reply === true ? tr("wartet auf Antwort") : ""].filter(Boolean).join(" · "); }
    case "mail_change": return `${tr(({ read: "Mail als gelesen markieren", unread: "Mail als ungelesen markieren", star: "Mail als Favorit markieren", unstar: "Favorit der Mail aufheben", move: "Mail verschieben" } as Record<string, string>)[text(step.action)] ?? "Mail ändern")}${step.action === "move" ? `: ${folderName(text(step.folder))}` : ""}`;
    case "project_link": return `${tr(step.resource_kind === "mail" ? "Mail in ein Projekt legen" : "In ein Projekt legen")}`;
    case "project_task": return `${tr("Aufgabe in einem Projekt")} „${text(step.title)}“`;
    case "project_update": return [`${tr("Projekt ändern")}: „${text(step.title)}“`, text(step.notes).slice(0, 160), step.archived === true ? tr("archivieren") : ""].filter(Boolean).join(" · ");
    case "task": return `${tr("Aufgabe")} „${text(step.title)}“${step.due ? `, ${tr("fällig am")} ${new Date(text(step.due) + "T00:00").toLocaleDateString(locale())}` : ""}`;
    case "file": return `${tr("Kopie")} „${text(step.name)}“`;
    case "household": return `${tr("Zurücknehmen")}: ${text(step.undo_title)}`;
    default: return "";
  }
}

/** A step Lumen took or proposes: Erlauben and Ablehnen, or Zurücknehmen while nothing changed it since. */
function StepItem({ step, act, busy }: { step: Step; act: (w: () => Promise<unknown>) => unknown; busy: boolean }) {
  const [name, Icon] = AREAS[step.area] ?? AREAS.mail;
  const chip = step.state === "proposed" ? "Vorschlag" : step.state === "done" ? step.asked ? "Mit deiner Erlaubnis" : "Selbst erledigt" : step.state === "undone" ? "Zurückgenommen" : step.state === "declined" ? "Abgelehnt" : "Problem";
  const line = stepLine(step.step);
  return <article className="watch-notice" data-quiet={["undone", "declined"].includes(step.state) || undefined}>
    <time>{new Date(step.created).toLocaleString(locale(), { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</time>
    <div>
      <div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="chip" data-kind={step.state === "done" && !step.asked ? "done" : step.state === "proposed" ? "suggestion" : "hint"}>{step.state === "done" && <Check size={13} aria-hidden="true"/>}{tr(chip)}</span></div>
      <h3>{step.title}</h3>
      {step.error && <p>{tr(step.error)}</p>}
      {line && <p className="small muted watch-stepline">{line}</p>}
      <div className="watch-row">
        {step.state === "proposed" && <>
          <button type="button" className="primary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: true }))}>{tr("Erlauben")}</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: false }))}>{tr("Ablehnen")}</button></>}
        {step.state === "done" && <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/undo`, {}))}><Undo2 size={15} aria-hidden="true"/>{tr("Zurücknehmen")}</button>}
      </div>
      <details className="watch-why"><summary>{tr("Warum?")}</summary><ul>{step.why.map((reason, i) => <li key={i}>{reason}</li>)}
        <li>{tr("Stufe für")} {tr(name)}: {tr(step.asked ? "mit Erlaubnis ändern" : "ohne Rückfrage")}.</li></ul></details>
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
    <ul><li>{tr("Jeder Schritt steht danach hier unter Schritte.")}</li><li>{tr("Dort nimmst du ihn mit „Zurücknehmen“ zurück, solange nichts anderes ihn geändert hat.")}</li><li>{tr("Du kannst die Stufe jederzeit wieder ändern.")}</li></ul>
    <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
      <button type="button" className="primary" onClick={() => { allow(); dialog.current?.close(); }}>{tr("Ohne Rückfrage erlauben")}</button></footer>
  </dialog>;
}

/** Asks once before „ohne Rückfrage“ holds in runs nobody watches. */
function Switch({ close, on }: { close: () => void; on: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="watch-dialog" aria-labelledby="watch-switch-title" onClose={close}>
    <h2 id="watch-switch-title">{tr("Lumen darf von sich aus handeln?")}</h2>
    <p>{tr("Dann gilt „ohne Rückfrage“ auch in Läufen, bei denen niemand zuschaut. Bereiche, die auf „mit Erlaubnis ändern“ stehen, bleiben bei deiner Erlaubnis.")}</p>
    <ul><li>{tr("Jeder Schritt steht danach hier unter Schritte.")}</li><li>{tr("Dort nimmst du ihn mit „Zurücknehmen“ zurück, solange nichts anderes ihn geändert hat.")}</li><li>{tr("Du kannst das jederzeit wieder ausschalten.")}</li></ul>
    <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
      <button type="button" className="primary" onClick={() => { on(); dialog.current?.close(); }}>{tr("Einschalten")}</button></footer>
  </dialog>;
}

export function ActsSetup() {
  const [levels, setLevels] = useState<Levels | null>(null), [steps, setSteps] = useState<Step[]>([]);
  const [quiet, setQuiet] = useState<Delivery | null>(null), [push, setPush] = useState<Push | null>(null);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [asking, setAsking] = useState<string | null>(null), [switching, setSwitching] = useState(false);
  const load = useCallback(() => Promise.all([api<Levels>("/acts/levels"), api<Step[]>("/acts"), api<Delivery>("/notifications/delivery"), api<Push>("/notifications/preferences")])
    .then(([l, s, q, p]) => { setLevels(l); setSteps(s); setQuiet(q); setPush(p); setError(""); }, e => setError(message(e))), []);
  useEffect(() => { void load(); }, [load]);
  const act = (work: () => Promise<unknown>) => {
    setBusy(true); setError("");
    return work().then(() => load()).catch(e => setError(message(e))).finally(() => setBusy(false));
  };
  if (!levels || !quiet || !push) return error ? <p role="alert">{error}</p> : null;
  const save = (body: Record<string, unknown>) => act(() => api("/acts/levels", { revision: levels.revision, ...body }, "PUT"));
  const house = levels.houses.find(h => h.id === levels.house_service);
  return <div className="watch-setup">
    <section aria-labelledby="watch-levels-title"><h2 id="watch-levels-title">{tr("Was darf Lumen von sich aus tun?")}</h2>
      <p className="muted">{tr("Nur lesen: Lumen sieht hin und meldet sich, ändert aber nichts. Mit Erlaubnis ändern: Lumen schlägt es vor und wartet auf deine Erlaubnis. Ohne Rückfrage: Lumen erledigt es und sagt dir danach Bescheid.")}</p>
      <div className="watch-line"><div><h3>{tr("Von sich aus handeln")}</h3><small className="muted">{tr("Gilt, wenn niemand zuschaut: bei Routinen, Ereignissen und Zeitplänen. Ausgeschaltet schlägt Lumen auch bei „ohne Rückfrage“ nur vor und wartet auf deine Erlaubnis. Eingeschaltet gilt die Stufe, die du je Bereich gewählt hast – außer Lumen hat in diesem Lauf fremden Inhalt gelesen (Mail, Webseite, Datei, Dienstantwort): Dann wartet jeder Schritt auf deine Erlaubnis, und hat der Lauf auch Privates von dir gelesen, ruft er keinen Dienst mehr auf.")}</small></div>
        <div className="watch-seg" role="group" aria-label={tr("Von sich aus handeln")}>{[false, true].map(value => <button key={String(value)} type="button" aria-pressed={levels.autonomous === value} disabled={busy}
          onClick={() => value === levels.autonomous ? undefined : value ? setSwitching(true) : save({ autonomous: false })}>{tr(value ? "Eingeschaltet" : "Ausgeschaltet")}</button>)}</div></div>
      <div className="watch-levels">{levels.levels.map(({ area, level, highest }) => {
        const [name, Icon] = AREAS[area];
        return <div key={area} className="watch-level"><Icon size={18} aria-hidden="true"/><div><h3>{tr(name)}</h3>
            <small className="muted">{area === "household" ? (house ? tr("über deine Verbindung") + " „" + house.title + "“" : tr("über die Verbindung, die du hier wählst")) + " · " + tr(STEPS[area]) : tr(STEPS[area])}</small>
            {area === "household" && <label className="watch-house">{tr("Verbindung")}<select value={levels.house_service ?? ""} disabled={busy} onChange={e => save({ house_service: e.target.value || null })}>
              <option value="">{tr(levels.houses.length ? "Keine gewählt" : "Keine Verbindung mit Werkzeugen")}</option>
              {levels.houses.map(h => <option key={h.id} value={h.id}>{h.title}</option>)}</select></label>}</div>
          <div className="watch-seg" role="group" aria-label={tr(name)}>{LEVELS.map(([key, label]) => <button key={key} type="button" aria-pressed={level === key}
            disabled={busy || (key === "unasked" && highest !== "unasked")} title={key === "unasked" && highest !== "unasked" ? tr("Termine trägt erst deine Erlaubnis ein.") : undefined}
            onClick={() => key === level ? undefined : key === "unasked" ? setAsking(area) : save({ levels: { [area]: key } })}>{tr(label)}</button>)}</div></div>;
      })}</div>
      <p className="small muted"><Lock size={13} aria-hidden="true"/> {tr("Senden, Kaufen und Löschen tut Lumen in diesen Bereichen nie von sich aus. Das lässt sich nicht umstellen. Was in Mails, auf Webseiten oder in Dienstmeldungen steht, ändert diese Stufen nicht. Dein eigener Rechner gehört nicht dazu: Ist dort „Lumen darf diesen Rechner benutzen“ eingeschaltet, handeln deine Routinen und Wecken dort ohne Rückfrage, auch zum Ändern und Löschen. Neue Dateien und Ordner legen deine Routinen und Wecken auch ohne Rückfrage in deinem Drive an, auch den Anhang einer fremden Mail; ersetzt wird dabei nichts. Steht „Dateien“ auf „nur lesen“, unterbleibt das.")}</p>
      {asking && <Allow area={asking} close={() => setAsking(null)} allow={() => save({ levels: { [asking]: "unasked" } })}/>}
      {switching && <Switch close={() => setSwitching(false)} on={() => save({ autonomous: true })}/>}
    </section>

    {steps.length > 0 && <section aria-labelledby="watch-steps-title"><h2 id="watch-steps-title">{tr("Schritte")}</h2>
      <div className="watch-list">{steps.map(step => <StepItem key={step.id} step={step} act={act} busy={busy}/>)}</div></section>}

    <section aria-labelledby="watch-when-title"><h2 id="watch-when-title">{tr("Wann und wie meldet sich Lumen?")}</h2>
      <div className="watch-line"><div><h3>{tr("Ruhezeit")}</h3><small className="muted">{tr("Die Ruhezeit von Lumen Notification. In dieser Zeit startet Lumen von sich aus nichts, und es kommt kein Push. Gleiche Uhrzeiten schalten sie aus.")}</small></div>
        <span className="watch-row">{(["quiet_from", "quiet_until"] as const).map(key => <select key={key} aria-label={tr(key === "quiet_from" ? "Ruhezeit ab" : "Ruhezeit bis")} value={quiet[key]} disabled={busy}
          onChange={e => act(() => api("/notifications/delivery", { ...quiet, [key]: Number(e.target.value) }, "PUT"))}>
          {Array.from({ length: 24 }, (_, i) => <option key={i} value={i}>{hour(i)}</option>)}</select>)}</span></div>
      <div className="watch-line"><div><h3>{tr("Im Moment")}</h3><small className="muted">{tr("Immer in der Glocke und unter Mein Tag. Auf Wunsch zusätzlich aufs Handy.")}</small></div>
        <div className="watch-seg" role="group" aria-label={tr("Zustellung im Moment")}>{[false, true].map(value => <button key={String(value)} type="button" aria-pressed={push.proactive_push === value} disabled={busy}
          onClick={() => act(() => api("/notifications/preferences", { revision: push.revision, proactive_push: value }, "PUT"))}>{tr(value ? "Zusätzlich aufs Handy" : "Nur in Lumen")}</button>)}</div></div>
    </section>
    {error && <p role="alert">{error}</p>}
  </div>;
}
