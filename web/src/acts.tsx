import { useCallback, useEffect, useRef, useState } from "react";
import { CalendarDays, Check, FileText, Files, House, ListChecks, Lock, Mail, Undo2 } from "lucide-react";
import { api } from "./api";
import { tr, trLines, locale } from "./i18n";
import { cronText } from "./routine-words";

/** Heute → Lumen bleibt dran: the guardrails of runs nobody watches. What Lumen may do per area
 * (the levels, the one switch of acting on its own and the house) and its steps with Erlauben, Ablehnen and
 * Zurücknehmen are `rust/src/acts.rs`; the one quiet time and the push of its notices are Lumen
 * Notification's. */
type Level = "read" | "confirm" | "unasked";
export type Step = { id: string; area: string; title: string; label?: string; state: string; asked: boolean; can_undo?: boolean; can_decide?: boolean; expired?: boolean; error: string; created: string; why: string[]; step: Record<string, unknown>; names?: Record<string, string> };
type Levels = { levels: { area: string; level: Level; highest: Level }[]; house_service: string | null; houses: { id: string; title: string }[]; autonomous: boolean; revision: number };
type Delivery = Record<string, unknown> & { quiet_from: number; quiet_until: number };
type Push = { revision: number; proactive_push: boolean };

const AREAS: Record<string, [string, typeof Mail]> = {
  mail: ["Mail", Mail], calendar: ["Kalender", CalendarDays], tasks: ["Aufgaben", ListChecks],
  notes: ["Notizen", FileText], files: ["Dateien", Files], household: ["Haus", House],
};
const LEVELS: [Level, string][] = [["read", "nur lesen"], ["confirm", "mit Erlaubnis ändern"], ["unasked", "ohne Rückfrage"]];
/** What Lumen changes in an area at the level the person set, in her words. */
const STEPS: Record<string, string> = {
  mail: "Labels und Nachfassen setzen, Mails als gelesen oder Favorit markieren und verschieben, Entwürfe ändern und verwerfen, nie senden oder löschen",
  calendar: "Termine bleiben Vorschläge; erst deine Erlaubnis trägt sie ein", tasks: "Aufgaben und Erinnerungen anlegen, Aufgaben ändern und abhaken, Projekte ergänzen, Mails und anderes in ein Projekt legen, Werkzeuge und ausgeschaltete Automationen archivieren, Geräte und Verträge eintragen und ändern", notes: "Neue Notizen anlegen",
  files: "Eine Datei in einen Ordner kopieren oder eine neue Fassung davon speichern", household: "Im Haus schalten, nur mit deiner Erlaubnis; das lässt sich nicht zurücknehmen",
};
/** Why „ohne Rückfrage“ is not offered in an area that never changes without her yes. */
const ONLY_ASKED: Record<string, string> = {
  calendar: "Termine trägt erst deine Erlaubnis ein.", household: "Im Haus lässt sich nichts zurücknehmen, darum schaltet Lumen dort nur mit deiner Erlaubnis.",
};
/** How many steps one page of the list holds (`acts::PAGE`). */
const PAGE = 50;
const hour = (h: number) => String(h).padStart(2, "0") + ":00";
const message = (e: unknown) => e instanceof Error ? e.message : String(e);

/** The name of a mail folder from its identity (INBOX or a base64 name), as the list of folders hands it out. */
function folderName(id: string) {
  if (id === "INBOX") return tr("Posteingang");
  try { return new TextDecoder().decode(Uint8Array.from(atob(id.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0))); } catch { return id; }
}

// What a step stores, in the order a card shows it.
const FIELDS: Record<string, string> = {
  title: "Titel", name: "Name der Kopie", id: "Datei", project_id: "Projekt", resource_kind: "Art", resource_id: "Gegenstand",
  message_id: "Mail", source_id: "Mail", send_at: "Geplant für", version: "Fassung vom", tool: "Werkzeug", arguments: "Angaben", folder: "Ordner", folder_id: "Zielordner",
  due: "Fällig", labels: "Labels", followup_at: "Nachfassen am", snoozed_until: "Zurückgestellt bis",
  wait_for_reply: "Wartet auf Antwort", collection: "Sammlung", archived: "Archiviert", body: "Text", notes: "Notizen",
};
const WHAT: Record<string, string> = {
  tool: "Das lässt sich nicht zurücknehmen.", toolBack: "Das lässt sich zurücknehmen.",
  toolOff: "Das lässt sich zurücknehmen. Eine Automation kommt ausgeschaltet zurück.",
  read: "Mail als gelesen markieren", unread: "Mail als ungelesen markieren", star: "Mail als Favorit markieren",
  unstar: "Favorit der Mail aufheben", move: "Mail verschieben",
};
const KINDS: Record<string, string> = {
  note: "Notiz", file: "Datei", folder: "Ordner", mail: "E-Mail", project_task: "Aufgabe", inbox_task: "Aufgabe",
  event: "Termin", conversation: "Gespräch", recording: "Aufnahme", code: "Code-Projekt", bookmark: "Lesezeichen auf der Startseite",
  mail_draft: "Mail-Entwurf", automation: "Automation", tool: "Werkzeug", album: "Album",
};
// What the call of a general step (`kind: "tool"`) holds, in the words of the person. The fields of the tools stand in one
// list: where a word means two things in two tools, the tool's own entry (`TOOL_FIELD`) says which.
const CALL: Record<string, string> = {
  id: "Datei", file_id: "Datei", name: "Name", folder_id: "Zielordner", parent_id: "In Ordner", action: "Aktion", title: "Titel", notes: "Notizen",
  text: "Text", language: "Sprache", project_id: "Projekt", item_id: "Aufgabe", entry_id: "Automation", run_id: "Lauf", kind: "Art",
  resource_id: "Gegenstand", due: "Fällig", done: "Erledigt", archived: "Archiviert", trash: "Im Papierkorb", trashed: "Im Papierkorb",
  enabled: "Eingeschaltet", testing: "Zur Probe", identity: "Mitteilung", read: "Gelesen", resolved: "Erledigt", snoozed_until: "Zurückgestellt bis",
  prompt: "Auftrag", trigger: "Auslöser", cron: "Zeitplan", timezone: "Zeitzone", interval_minutes: "Abstand in Minuten",
  source_ids: "Quellen", only_new: "Nur wenn es Neues gibt", check_command: "Vorher nachsehen", anyway: "Ohne Nachsehen", senders: "Absender", words: "Stichworte", mail_account: "Postfach",
  mail_folder: "Mail-Ordner", task: "Auftrag", step: "Betrifft", undone_step: "Schritt", made: "Vom", chat_id: "Chat", files: "Fotos", waiting_cards: "Wartende Karten, die mit enden", wakes: "Wecker, die mit enden", computer_commands: "Befehle auf dem Rechner enden mit", once: "Nur beim nächsten Mal", service_refs: "Dienste",
  contact_id: "Kontakt", contact: "Kontakt", email: "E-Mail", organization: "Organisation", phone: "Telefon", note: "Notiz", favorite: "Favorit",
  entry: "Angaben zum Eintrag", provider: "Anbieter", reference: "Vertrags- / Seriennummer", starts: "Beginn", remind_days: "Vorlauf in Tagen", file_ids: "Belege",
  plan: "Plan", version: "Fassung vom", sources: "Quellen", pages: "Seiten", source: "Quelle", page: "Seite", rotation: "Drehung", boxes: "Bereiche", ocr: "Texterkennung",
  dpi: "Auflösung (dpi)", tiles: "Lesezeichen", items: "Dinge", url: "Adresse", group: "Gruppe", position: "Position", changes: "Änderungen", code_entry_id: "Automation",
};
const TOOL_FIELD: Record<string, Record<string, string>> = {
  lumen_drive_edit: { name: "Neuer Name" }, lumen_drive_update: { path: "Neue Fassung aus" }, lumen_drive_copy: { name: "Name der Kopie" }, lumen_project_task_remind: { phone: "Aufs Handy" },
  lumen_routine_edit: { id: "Routine", name: "Neuer Name", end: "Wecken beenden", run: "Jetzt einmal ausführen" },
  // Inside the call this id is a file of the export (the server names it).
  lumen_drive_pdf_export: { id: "Datei" }, lumen_inbox_task_create: { id: "Aufgabe" },
  lumen_inbox_draft_edit: { id: "Mail-Entwurf", recipients: "An", cc: "CC", bcc: "BCC", subject: "Betreff", attachments: "Anhänge dazu", remove_attachments: "Anhänge weg" },
};
// The words of a thing that stands whole in the call, under the name it has there: its fields, and its kinds.
const INSIDE: Record<string, Record<string, string>> = { entry: { due: "Frist / Termin", contract: "Vertrag", device: "Gerät", event: "Ereignis" } };
const CALL_VALUES: Record<string, string> = {
  rename: "Umbenennen", undo: "Zurücknehmen", move: "Verschieben", create: "Anlegen", add: "Hinzufügen", remove: "Entfernen", unschedule: "Versand anhalten", trash: "In den Papierkorb legen", restore: "Wiederherstellen", pause: "Anhalten", resume: "Fortsetzen", cancel: "Abbrechen",
  read: WHAT.read, unread: WHAT.unread, star: WHAT.star, unstar: WHAT.unstar,
};
// What the server says of the routine a call switches on, where the call does not (`routines::switched_on`).
const STORED = ["undone_step", "made", "waiting_cards", "wakes", "computer_commands", "send_at", "trigger", "cron", "timezone", "interval_minutes", "once", "only_new", "senders", "words", "chat_id", "mail_account", "source_ids", "service_refs", "prompt", "check_command"];
const STARTS: Record<string, string> = {
  schedule: "Zeitplan", interval: "In festem Abstand", external: "Externes Ereignis", "document.changed": "Bei einer geänderten Notiz",
  "file.created": "Bei einer neuen Datei", "mail.received": "Bei neuer Mail", "chat.message": "Wenn in einem Chat geschrieben wird",
  "meeting.ended": "Nach einer mitgeschriebenen Besprechung",
  "computer.back": "Sobald der Rechner wieder da ist", "command.done": "Sobald der Befehl fertig ist",
};
/** The label of a key nobody named: its words, as written. */
const spoken = (key: string) => key.replace(/_/g, " ").replace(/^./, c => c.toUpperCase());

/** A rename or move in Drive as it goes: a move without a folder goes to the root, and neither an empty name nor an
 *  empty folder beside a rename changes anything. */
function driveCall({ name, folder_id, ...call }: Record<string, unknown>): Record<string, unknown> {
  // A new album's name is its title; a rename says „Neuer Name“ beside the title the album has.
  const named = name ? call.action === "create" ? { title: name } : { name } : {};
  return { ...call, ...named, ...call.action === "move" || folder_id ? { folder_id: folder_id ?? tr("Ohne Ordner") } : {} };
}

/** A change of a mail draft as it goes: each file it adds stands by what it comes from (the file, the mail or the chat it
 *  lies in), and an empty list of files changes nothing. */
function draftCall({ attachments, remove_attachments, ...call }: Record<string, unknown>, names: Record<string, string>): Record<string, unknown> {
  const added = (attachments as Record<string, unknown>[] | undefined)?.map(source => {
    // A file of a chat message or of a mail stands by its own name, with where it lies beside it.
    const holder = String(source.message_id ?? source.chat);
    return source.id ?? ([names[`${holder}:${source.part ?? source.number}`], names[holder]].filter(Boolean).join(" · ") || holder);
  });
  const removed = remove_attachments as unknown[] | undefined;
  return { ...call, ...added?.length ? { attachments: added } : {}, ...removed?.length ? { remove_attachments: removed } : {} };
}

/** Whether a call puts an automation away: it comes back switched off. */
const putsAwayAutomation = (call: Record<string, unknown>) =>
  call.action === "trash" && Array.isArray(call.items) && call.items.some(item => item?.kind === "automation");

/** What a general step's call says as lines "Name: Wert", nested things indented under their name. */
function callText(tool: string, call: Record<string, unknown>, show: (key: string, v: unknown) => string, names: Record<string, string>) {
  const lines: string[] = [];
  const add = (fields: Record<string, unknown>, depth: number, inside = "") => {
    const pad = "  ".repeat(depth);
    for (const [key, v] of Object.entries(fields)) {
      // The state a call was made for is no part of the change (like `revision` of the other steps).
      // An empty `id` is a new thing: there is nothing to name. The sum that binds her yes to a file's bytes
      // says her nothing.
      if (key === "revision" || key.endsWith("_revision") || key === "sha256" || key === "id" && v === null) continue;
      // What the thing is (`kind` beside its `id`) names the id, so it gets no line of its own.
      const what = fields.id === undefined ? undefined : KINDS[String(fields.kind)];
      if (!depth && key === "kind" && what) continue;
      // After a rename the file's own name is the new one, and a contact saved under its own name: it stands once.
      if (key === "id" && names[String(v)] !== undefined && names[String(v)] === fields.name) continue;
      // A step that is about nothing with a name says what it was in the line below.
      if (key === "step" && names[String(v)] === undefined) continue;
      // A new thing brings an id the run made up: no name stands for it, and the name beside it already says what it is.
      if (depth && key === "id" && names[String(v)] === undefined && (fields.name || fields.title)) continue;
      // An id that the server named stands as the name of what it points at (before the change, where a new name is beside
      // it); only an id nobody named is a „Kennung“.
      const nested = depth && key === "id" ? (names[String(v)] === undefined ? "Kennung" : fields.name || fields.title ? "Bisheriger Name" : "Name") : undefined;
      const label = tr(TOOL_FIELD[tool]?.[key] ?? INSIDE[inside]?.[key] ?? nested ?? (!depth && key === "id" ? what : undefined) ?? CALL[key] ?? FIELDS[key] ?? spoken(key));
      if (Array.isArray(v) && v.some(item => item && typeof item === "object")) {
        lines.push(`${pad}${label}:`);
        v.forEach((item, i) => { lines.push(`${pad}  ${i + 1}:`); add(item as Record<string, unknown>, depth + 2); });
      } else if (v && typeof v === "object" && !Array.isArray(v)) {
        lines.push(`${pad}${label}:`);
        add(v as Record<string, unknown>, depth + 1, key);
      } else {
        const own = key === "kind" ? INSIDE[inside]?.[String(v)] : undefined;
        lines.push(`${pad}${label}: ${own ? tr(own) : key === "action" && typeof v === "string" ? tr(CALL_VALUES[v] ?? v) : show(key, v)}`);
      }
    }
  };
  add(tool === "lumen_drive_edit" ? driveCall(call) : tool === "lumen_inbox_draft_edit" ? draftCall(call, names) : call, 0);
  return lines;
}

/** What a step is called: a general step by its tool's name as the person reads it (`label`, which the server says with
 *  the step), every other by the title the server gave, said in the language she reads (the server stores what the program
 *  wrote, as the title of a quiet time). */
export function stepTitle(step: { title: string; label?: string }) {
  return tr(step.label ?? step.title);
}

/** What a step is about, in the words of the person (so never translated): the title or name it carries, in a general step
 *  the one of its call, else the name the server gave for what it points at. Empty where a step names nothing. */
export function stepSubject({ step, names = {} }: Pick<Step, "step" | "names">) {
  const given = (step.kind === "tool" ? step.arguments : step) as Record<string, unknown> | undefined;
  // A tool that takes the whole thing as one `entry` names it inside.
  const call = (given?.entry ?? given) as Record<string, unknown> | undefined;
  for (const key of ["title", "name"]) {
    const value = call?.[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return ["resource_id", "message_id", "id", "project_id", "task", "step"].map(key => names[String(call?.[key])]).find(Boolean) ?? "";
}

/** What exactly a step does, complete: the preview of a proposal and the record of a step. Nothing the server holds of
 *  it is left out or shortened; an id stands as the name the server gave for it. */
export function stepText(step: Record<string, unknown>, names: Record<string, string> = {}, saysWay = true) {
  // `revision` is the state the change was made for, no part of the change.
  const { kind, revision, ...given } = step;
  // A quiet time is said in full by its reason: date and the chats that still come through.
  if (kind === "quiet") return tr("Was bis dahin wartet, kommt danach.");
  const value = (key: string, v: unknown) => {
    // No zone named: hers.
    if (key === "timezone" && !v) return tr("deine Zeitzone");
    if (v === null || v === "" || Array.isArray(v) && !v.length) return tr("(leer)");
    if (typeof v === "boolean") return tr(v ? "ja" : "nein");
    if (key === "folder") return folderName(String(v));
    if (key === "resource_kind") return tr(KINDS[String(v)] ?? String(v));
    if (key === "kind" && KINDS[String(v)]) return tr(KINDS[String(v)]);
    if (["due", "starts"].includes(key) && String(v).length === 10) return new Date(v + "T00:00").toLocaleDateString(locale());
    // The step to take back stands by its name, which the server says in its own words.
    if (key === "undone_step") return tr(String(v));
    if (["due", "followup_at", "snoozed_until", "send_at", "made"].includes(key)) return new Date(String(v)).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" });
    // An earlier version stands by the day it was saved, which the server says with the step.
    if (key === "version" && names[String(v)]) return new Date(names[String(v)]).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" });
    if (key === "trigger") return tr(STARTS[String(v)] ?? String(v));
    if (key === "cron") return cronText(String(v));
    if (Array.isArray(v)) return v.map(x => names[String(x)] ?? x).join(", ");
    return typeof v === "object" ? JSON.stringify(v, (_, x) => typeof x === "string" ? names[x] ?? x : x, 2) : names[String(v)] ?? String(v);
  };
  // The contract says it before her yes: `back` names the way back of the tool, or nothing does.
  // A step that failed, was declined or ran out has nothing to take back or decide: it says no word about it (`saysWay`).
  if (kind === "tool") {
    const call = (given.arguments ?? {}) as Record<string, unknown>;
    const way = given.back ? putsAwayAutomation(call) ? WHAT.toolOff : WHAT.toolBack : WHAT.tool;
    // A task to stop is what such a call names, as `id` names the thing of the others.
    const at = call.id ?? call.task ?? call.step;
    // The short facts first: a long task text must not push the start out of the card.
    const stays = STORED.flatMap(key => {
      const kept = names[`${at}:${key}`];
      // A yes-or-no arrives as a word like every name.
      return kept === undefined ? [] : [[key, kept === "true" && (key === "once" || key === "only_new" || key === "computer_commands") || kept]];
    });
    const said = stays.length ? { ...call, ...Object.fromEntries(stays) } : call;
    return [...saysWay ? [tr(way)] : [], ...callText(String(given.tool), said, value, names)].join("\n");
  }
  // A step of a kind Lumen no longer makes only waits for its expiry; its title says what it was.
  return saysWay ? tr("Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.") : "";
}

/** A step Lumen took or proposes: Erlauben and Ablehnen, or Zurücknehmen while nothing changed it since. */
function StepItem({ step, act, busy }: { step: Step; act: (w: () => Promise<unknown>) => unknown; busy: boolean }) {
  const [name, Icon] = AREAS[step.area] ?? AREAS.mail;
  // Done with an error: the step went through only in part.
  const partly = step.state === "done" && !!step.error;
  const chip = step.expired ? "Abgelaufen" : partly ? "Teilweise erledigt" : step.state === "proposed" ? "Vorschlag" : step.state === "done" ? step.asked ? "Mit deiner Erlaubnis" : "Selbst erledigt" : step.state === "undone" ? "Zurückgenommen" : step.state === "declined" ? "Abgelehnt" : "Problem";
  const does = stepText(step.step, step.names, !step.expired && !["failed", "declined", "uncertain"].includes(step.state));
  return <article className="watch-notice" id={"act-" + step.id} tabIndex={-1} data-quiet={step.expired || ["undone", "declined"].includes(step.state) || undefined}>
    <time>{new Date(step.created).toLocaleString(locale(), { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</time>
    <div>
      <div className="watch-top"><Icon size={16} aria-hidden="true"/><span className="chip" data-kind={step.state === "done" && !step.asked && !partly ? "done" : step.state === "proposed" && !step.expired ? "suggestion" : "hint"}>{step.state === "done" && !partly && <Check size={13} aria-hidden="true"/>}{tr(chip)}</span></div>
      <h3>{stepTitle(step)}</h3>
      {step.error && <p className="preserve-lines">{trLines(step.error)}</p>}
      {does && <pre className="small muted watch-stepline">{does}</pre>}
      <div className="watch-row">
        {step.state === "proposed" && !step.expired && <>
          {step.can_decide !== false && <button type="button" className="primary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: true }))}>{tr("Erlauben")}</button>}
          <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/decision`, { allow: false }))}>{tr("Ablehnen")}</button></>}
        {step.state === "done" && step.can_undo !== false && <button type="button" className="secondary" disabled={busy} onClick={() => act(() => api(`/acts/${step.id}/undo`, {}))}><Undo2 size={15} aria-hidden="true"/>{tr("Zurücknehmen")}</button>}
      </div>
      {/* A step that waited has its reasons as the server stored them, one sentence each (`acts::Wait`); the level of the area is the reason only
          for a step that ran at once. */}
      {(step.why.length > 0 || !step.asked) && <details className="watch-why"><summary>{tr("Warum?")}</summary><ul>{step.why.map((reason, i) => <li key={i}>{tr(reason)}</li>)}
        {!step.asked && <li>{tr("Stufe für")} {tr(name)}: {tr("ohne Rückfrage")}.</li>}</ul></details>}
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

export function ActsSetup({ focus }: { focus?: { id: string } }) {
  const [levels, setLevels] = useState<Levels | null>(null), [steps, setSteps] = useState<Step[]>([]);
  const [quiet, setQuiet] = useState<Delivery | null>(null), [push, setPush] = useState<Push | null>(null);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [asking, setAsking] = useState<string | null>(null), [switching, setSwitching] = useState(false);
  // The list is read a page at a time and has no ceiling: one row more than a page tells that there is more, and is not shown
  // until the next page is asked for. What still waits for her yes is always in the list, however old; such a row beyond
  // the page makes the button come once without more behind it.
  const [shown, setShown] = useState(PAGE);
  const probe = steps[shown], rows = probe && probe.state !== "proposed" ? steps.filter(step => step !== probe) : steps;
  const load = useCallback(() => Promise.all([api<Levels>("/acts/levels"), api<Step[]>(`/acts?limit=${shown + 1}`), api<Delivery>("/notifications/delivery"), api<Push>("/notifications/preferences")])
    .then(([l, s, q, p]) => { setLevels(l); setSteps(s); setQuiet(q); setPush(p); setError(""); }, e => setError(message(e))), [shown]);
  useEffect(() => { void load(); }, [load, focus]);
  // The step a notice points at: shown and focused once it is drawn.
  const drawn = !!levels && !!quiet && !!push && rows.some(step => step.id === focus?.id);
  useEffect(() => {
    const row = drawn ? document.getElementById("act-" + focus!.id) : null;
    row?.focus({ preventScroll: true }); row?.scrollIntoView({ block: "center" });
  }, [focus, drawn]);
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
        // An area that never changes without her yes says why „ohne Rückfrage“ is not offered, as text a finger can read.
        const only = highest !== "unasked", hint = `watch-only-${area}`;
        return <div key={area} className="watch-level"><Icon size={18} aria-hidden="true"/><div><h3>{tr(name)}</h3>
            <small className="muted">{area === "household" ? tr(STEPS[area]) + " · " + (house ? tr("Über deine Verbindung") + " „" + house.title + "“" : tr("Über die Verbindung, die du hier wählst")) : tr(STEPS[area])}</small>
            {area === "household" && <label className="watch-house">{tr("Verbindung")}<select value={levels.house_service ?? ""} disabled={busy} onChange={e => save({ house_service: e.target.value || null })}>
              <option value="">{tr(levels.houses.length ? "Keine gewählt" : "Keine Verbindung mit Werkzeugen")}</option>
              {levels.houses.map(h => <option key={h.id} value={h.id}>{h.title}</option>)}</select></label>}</div>
          <div className="watch-seg" role="group" aria-label={tr(name)}>{LEVELS.map(([key, label]) => <button key={key} type="button" aria-pressed={level === key}
            disabled={busy || (key === "unasked" && only)} aria-describedby={key === "unasked" && only ? hint : undefined}
            onClick={() => key === level ? undefined : key === "unasked" ? setAsking(area) : save({ levels: { [area]: key } })}>{tr(label)}</button>)}</div>
          {only && <small id={hint} className="muted watch-only">{tr(ONLY_ASKED[area])}</small>}</div>;
      })}</div>
      <p className="small muted"><Lock size={13} aria-hidden="true"/> {tr("Senden, Kaufen und Löschen tut Lumen in diesen Bereichen nie von sich aus. Das lässt sich nicht umstellen. Was in Mails, auf Webseiten oder in Dienstmeldungen steht, ändert diese Stufen nicht. Dein eigener Rechner gehört nicht dazu: Ist dort „Lumen darf diesen Rechner benutzen“ eingeschaltet, handeln deine Routinen und Wecken dort ohne Rückfrage, auch zum Ändern und Löschen. Neue Dateien und Ordner legen deine Routinen und Wecken auch ohne Rückfrage in deinem Drive an, auch den Anhang einer fremden Mail; ersetzt wird dabei nichts. Steht „Dateien“ auf „nur lesen“, unterbleibt das.")}</p>
      {asking && <Allow area={asking} close={() => setAsking(null)} allow={() => save({ levels: { [asking]: "unasked" } })}/>}
      {switching && <Switch close={() => setSwitching(false)} on={() => save({ autonomous: true })}/>}
    </section>

    {steps.length > 0 && <section aria-labelledby="watch-steps-title"><h2 id="watch-steps-title">{tr("Schritte")}</h2>
      <div className="watch-list">{rows.map(step => <StepItem key={step.id} step={step} act={act} busy={busy}/>)}</div>
      {!!probe && <button type="button" className="secondary" disabled={busy} onClick={() => setShown(value => value + PAGE)}>{tr("Mehr laden")}</button>}</section>}

    <section aria-labelledby="watch-when-title"><h2 id="watch-when-title">{tr("Wann und wie meldet sich Lumen?")}</h2>
      <div className="watch-line"><div><h3>{tr("Ruhezeit")}</h3><small className="muted">{tr("Die Ruhezeit für deine Mitteilungen. In dieser Zeit startet Lumen von sich aus nichts, und es kommt kein Push. Gleiche Uhrzeiten schalten sie aus.")}</small></div>
        <span className="watch-row">{(["quiet_from", "quiet_until"] as const).map(key => <select key={key} aria-label={tr(key === "quiet_from" ? "Ruhezeit ab" : "Ruhezeit bis")} value={quiet[key]} disabled={busy}
          onChange={e => act(() => api("/notifications/delivery", { ...quiet, [key]: Number(e.target.value) }, "PUT"))}>
          {Array.from({ length: 24 }, (_, i) => <option key={i} value={i}>{hour(i)}</option>)}</select>)}</span></div>
      <div className="watch-line"><div><h3>{tr("Im Moment")}</h3><small className="muted">{tr("Immer in der Glocke und unter Mein Tag. Auf Wunsch zusätzlich auf deine Geräte.")}</small></div>
        <div className="watch-seg" role="group" aria-label={tr("Zustellung im Moment")}>{[false, true].map(value => <button key={String(value)} type="button" aria-pressed={push.proactive_push === value} disabled={busy}
          onClick={() => act(() => api("/notifications/preferences", { revision: push.revision, proactive_push: value }, "PUT"))}>{tr(value ? "Zusätzlich auf deine Geräte" : "Nur in Lumen")}</button>)}</div></div>
    </section>
    {error && <p role="alert">{error}</p>}
  </div>;
}
