import { accountZone } from "./account-zone.ts";
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { ArrowLeft, Plus, X } from "lucide-react";
import { api as request, states, stateLabel, waitsForProvider, type Task } from "./api";
import { isMobilePresentation, presentationLink } from "./app-routes";
import { calendarDay } from "./calendar-layout";
import { Answer } from "./answer";
import { ProviderNote, Shortened } from "./conversations";
import { locale, uiLanguage, tr } from "./i18n";
import { InChat } from "./chat-links";
import { connectionPlace } from "./remote-mcp";
import { AllowAddresses, missingSignIn, signInAddress, SignInFields } from "./service-setup";
import { LumenHalo } from "./lumen-halo";
import { ToolActivity } from "./tool-activity";
import { RunCards, useWoken } from "./run-cards";
import "./infrastructure.css";

// The Bestand the page shows: the person's own, or one shared with them (`?owner=` in the address). Every request of the app
// names it; the server checks the person's role there. A run of a shared Bestand is read through the app, not as one's own task.
let owner = "";
// „Weckt dich“ wakes the person the Bestand belongs to: in a shared Bestand the page says who.
let ownerName = "";
// Where a line allowed „ohne Rückfrage“ runs: told where it is granted and where it is listed.
const whereUnasked = () => tr("Das gilt auch in deinen Gesprächen, in Routinen und in Aufträgen, die Lumen selbst beginnt.");
const wakes = () => owner ? `${tr("Weckt")} ${ownerName}` : tr("Weckt dich");
const wakesWhom = (own: string) => tr(owner ? "Ein Störfall hier, den Lumen nicht in 15 Minuten selbst behebt, erreicht die Person des Bestands sofort, auch in ihrer Ruhezeit." : own);
function api<T = any>(path: string, body?: unknown, method?: string, signal?: AbortSignal): Promise<T> {
  if (!owner) return request<T>(path, body, method, signal);
  const shared = /^\/tasks\/[^/]+$/.test(path) ? "/infrastructure/runs/" + path.slice(7) : path;
  return request<T>(shared.startsWith("/infrastructure") ? `${shared}${shared.includes("?") ? "&" : "?"}owner=${encodeURIComponent(owner)}` : shared, body, method, signal);
}
// A role in a Bestand in the words of the page.
const roles: Record<Role, string> = { owner: "gehört dir", read: "lesen", change: "mit Erlaubnis ändern", manage: "verwalten" };

// Foreign IT systems, read only. Everything recorded here comes from systems, logs, notes and vendor
// pages: it is shown as plain text, and the server alone decides what Lumen may call or run.
type Source = { title: string; url: string; read: string };
type Connection = { id: string; title: string; origin: string; usable: boolean };
// A line of the task „Steuern“ is an action for a kind of part (`part`); `status` reads whether the part runs.
// A line „Bereitstellen“ (`create`) of the task of that name makes a new part of that kind.
type Command = { kind: "reads" | "changes"; command: string; action?: Action | "create" | "status"; part?: string };
// What the owner can tell a part to do in the inventory. The words are Lumen's own; the lines are the approved task's.
type Action = "start" | "stop" | "restart" | "snapshot" | "revert" | "delete";
const actionWords = { start: "Starten", stop: "Stoppen", restart: "Neu starten", snapshot: "Sicherungspunkt anlegen", revert: "Auf Sicherungspunkt zurücksetzen",
  delete: "Löschen", create: "Bereitstellen", status: "Betrieb lesen" } as const;
const vocabulary: Action[] = ["start", "stop", "restart", "snapshot", "revert", "delete"];
// These run for several chosen parts one after the other; the others ask for something of their own or are „Löschen“.
const several: Action[] = ["start", "stop", "restart"];
// Whether a part runs: a sign and a word, never colour alone.
const operations = { running: ["●", "läuft"], stopped: ["○", "gestoppt"], unknown: ["?", "unbekannt"] } as const;
// What the check after an action expects to read.
const expectedWords = { running: "läuft", stopped: "gestoppt", present: "vorhanden", absent: "nicht mehr vorhanden" } as const;
// An action fits what the part is doing: nothing running is started, nothing stopped is stopped or restarted.
const fits = (row: Thing, action: Action) => action === "start" ? row.operation !== "running" : action === "stop" || action === "restart" ? row.operation !== "stopped" : true;
const fitting = (row: Thing) => (row.actions ?? []).filter(action => fits(row, action));
// Two names of a group are the same group whatever their case.
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
// What the server shows before an action runs: every exact line in order, where they come from and what the check expects.
type Step = { kind: "reads" | "changes"; line: string; guide: string; role: "before" | "action" | "check" | "back" };
type Preview = { object_id: string | null; word: string; name: string; kind: string; system: string; guide: string; approved: string | null; line: string; check: string; hash: string;
  expected: keyof typeof expectedWords; steps: Step[]; stopped: boolean };
// The name of a restore point Lumen offers: what it is for and when, in the letters a placeholder takes.
const pointName = (what: string) => { const now = new Date(), two = (n: number) => String(n).padStart(2, "0");
  return `${what}-${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}`; };
// A note of the app's one collection „Infrastruktur“ as it holds for a system: its own note (`profile`), or a task
// whose note has a section that names the system; a task carries what the server read from that section.
type Note = { id: string; title: string; kind: "profile" | "guide" | "note"; name?: string; hash?: string; state?: "approved" | "changed" | "draft";
  purpose?: string; commands?: Command[]; sources?: string[]; senders?: string[]; problem?: string; approval_id?: string; approved?: string; approved_name?: string;
  // Lumen drafted it in a run, and nobody changed it since. `barred`: why it never gets a Dauerfreigabe, as the server checks it.
  drafted?: boolean; barred?: string };
type Access = { id: string; hostname: string; port: number; user: string; fingerprint: string; public_key: string };
// One key can serve the group of SSH systems at one location; `group` names that location.
type Reach = Omit<Access, "id"> & { access: string; group?: string | null };
// Every system and every part beneath it has three states, each graded by the system's standard.
type Aspect = "stability" | "performance" | "security";
type Grade = "ok" | "notice" | "important" | "unknown";
type Reading = { label: string; value: string; percent?: number };
// A state as Lumen graded it: one sentence and the readings it rests on. A part's security is that of the
// entered system of its name (`system_id`), or unknown.
type Held = { grade: Grade; summary: string; readings: Reading[]; at?: string; system_id?: string };
type States = Record<Aspect, Held>;
const aspects: [Aspect, string][] = [["stability", "Stabilität"], ["performance", "Performance"], ["security", "Sicherheit"]];
// A sign and a word for each grade: never colour alone.
const grades: Record<Grade, [string, string, string]> = { ok: ["ok", "●", "In Ordnung"], unknown: ["unknown", "○", "Unbekannt"], notice: ["warn", "▲", "Hinweis"], important: ["bad", "◆", "Wichtig"] };
const rank: Grade[] = ["ok", "unknown", "notice", "important"];
const unknown: Held = { grade: "unknown", summary: "", readings: [] };
const filled = (held: Partial<States> | undefined): States => ({ stability: held?.stability ?? unknown, performance: held?.performance ?? unknown, security: held?.security ?? unknown });
// The state that needs the owner most; a tie goes to the first.
const worst = (held: States) => aspects.map(([id]) => id).reduce((a, b) => rank.indexOf(held[b].grade) > rank.indexOf(held[a].grade) ? b : a);
const odd = (held: States) => aspects.some(([id]) => held[id].grade === "notice" || held[id].grade === "important");
type Check = { ok: boolean; text: string; at: string; reader?: string };
// A Lesezugang: an access that itself can only read. Lumen reads through it without an approved line. `own`: it is
// the system's only access. Over SSH the server checked the account's user ID and that sudo needs a password.
type Reader = { way: Way; own: boolean; at?: string; user?: string; uid?: number; groups?: string[]; public_key?: string; service_id?: string };
// What the server read of an SSH account before it becomes a Lesezugang; the person decides on it.
type Account = { uid: number; groups: string[] };
const accountSaid = (account: Account) => `${tr("Benutzer-ID")} ${account.uid}. ${tr("Das Konto gehört zu den Unix-Gruppen")} ${account.groups.join(", ")}.`;
type System = { id: string; name: string; kind: string; location: string; outpost_id?: string | null; connection_id: string | null; tools_seen: string | null;
  product: string; standard: Record<Aspect, string>; states: Partial<States>; access_check: Check | null;
  reading: number; changing: number; connection?: Connection; service?: Connection; via: Way; ssh: Reach | null;
  // `old`: entered before the one collection; it has no note and no tasks there and is entered again.
  collection: string; old: boolean; locked: boolean; level: "read" | "confirm"; source: boolean; pin: string | null; approved: number; notes: Note[];
  // What the approved task „Bereitstellen“ can make here: the kinds, each with the placeholders the owner fills in.
  deploy?: { kind: string; values: string[] }[];
  // How a check's findings reach the owner, and the lines the owner allowed to run without asking.
  notify: Notify; without_asking: Allowance[]; reader: Reader | null;
  // „Weckt dich“: a Störfall here that Lumen has not settled in 15 minutes reaches the owner also in the quiet hours.
  wake: boolean;
  // The groups the owner put it in; whether it runs and what it can do itself (lines of kind „System“ in „Steuern“).
  groups: string[]; operation?: keyof typeof operations; actions?: Action[] };
type Notify = "important" | "digest" | "inbox";
const notifies: [Notify, string][] = [["important", "Wichtig zeitnah, Hinweise in der täglichen Zusammenfassung"], ["digest", "Alles in der täglichen Zusammenfassung"], ["inbox", "Nur in Lumen"]];
// One exact line of an approved task that may run without the owner's yes; it rests after a run that did not end well.
type Allowance = { id: string; guide: string; line: string; object_id: string | null; part: string | null; granted: string; last: string | null; resting: boolean };
// What Lumen proposed to change. Nothing of it runs without the owner's yes for exactly these lines; `plan` is the hash that yes names.
type Proposal = { id: string; system_id: string; guide: string; line: string; reason: string; detail: string; decided_name: string; created: string; expires: string;
  plan: string; risk: "" | "low" | "medium" | "high"; rollback: string; sources: Source[];
  state: "pending" | "executing" | "completed" | "failed" | "uncertain" | "declined" | "expired"; decided: string | null; finished: string | null;
  result: { ended: number | null; output: string; truncated: boolean; logged?: boolean } | null;
  // An action the owner clicked at a part of the inventory: no proposal of Lumen, `part` names the parts.
  action: Action | "create" | ""; object_id: string | null; part: string | null;
  // Plans of several systems with the same series run one after the other after one yes; `queued` waits for its turn.
  series: string; queued: boolean;
  // The finding the proposal fixes: it is offered right at that finding.
  finding_id: string | null;
  // Ran without asking under an allowance of the owner; `allowable`: the person may let its step run so from now on.
  unasked: boolean; allowance_id: string | null; allowable?: number | null;
  // Ran alone under a Dauerfreigabe of the owner.
  standing_id: string | null;
  // A plan has several steps that run in order after one yes; a single line is a plan of one step.
  // A restore point made first is `before`, a line of the way back `back` (of an action or of a plan).
  // `free`: the line stands in no approved task; Lumen wrote it, with the page it read for it in `source`, or without (shown „ohne Quelle“).
  steps: { kind: "reads" | "changes"; line: string; hash: string; guide: string; state: "waiting" | "running" | "completed" | "failed" | "uncertain" | "skipped"; detail?: string; output?: string; more?: boolean; role?: "before" | "back";
    free: boolean; source?: string | null; input?: string | null }[] };
// A plan whose change comes from an approved task bears its name; one whose change stands in no task is Lumen's plan.
const planName = (row: Proposal) => row.guide || tr("Plan von Lumen");
// What a plan runs: its lines with their kinds and roles. One plan for several systems has the same at each.
const shape = (row: Proposal) => JSON.stringify(row.steps.map(step => [step.kind, step.line, step.role ?? "", step.input ?? ""]));
// A plan that only reads changes nothing.
const onlyReads = (row: Proposal) => row.steps.every(step => step.kind === "reads");
const stepMarks = { waiting: "…", running: "●", completed: "✓", failed: "✕", uncertain: "?", skipped: "–" } as const;
// What a command reads on its input, word for word; a long text is folded, never cut.
function Fed({ text }: { text: string }) {
  const rows = text.replace(/\n$/, "").split("\n").length;
  return <details className="infra-fed" open={rows <= 12 && text.length <= 600}>
    <summary>{tr("Text für den Befehl")} · {rows === 1 ? tr("1 Zeile") : `${rows} ${tr("Zeilen")}`}</summary><code className="infra-cmd">{text}</code></details>;
}
type Intro = { title: string; hash: string; purpose: string; commands: Command[] };
// How a system is reached: Lumen's own SSH key, a stored service access (web interface) or a remote MCP connection.
type Way = "ssh" | "api" | "mcp";
type Service = Connection & { intro: Intro | null };
// A finding belongs to one of the three states (`aspect`) and may be about a part beneath its system. One
// recorded before the three states has no aspect until the next check of its system.
type Finding = { id: string; due?: string | null; kind: "finding" | "fact"; area: Area; aspect: Aspect | null; severity: "info" | Grade; title: string; text: string;
  system_id: string | null; object_id: string | null; sources: Source[]; created: string;
  // A finding about a point of a Soll: the Ist as read, and what the last check read when someone else changed it since.
  desired?: Ist | null };
// A Soll says what is to hold for every system of a kind or of a group, point by point. Lumen proposes it, the owner confirms it.
type Desired = { id: string; kind: string | null; group: string | null; name: string; points: string[]; state: "proposed" | "confirmed"; reason: string;
  created: string; confirmed: string | null; systems: string[] };
// The Ist of one point at one system as a check read it. `changed_by`: who changed it since the last check, when it changed.
type Ist = { name?: string; desired?: string; point: string; holds: "yes" | "no" | "unknown"; reading: string; before: string | null; before_at: string | null;
  changed_by: "lumen" | "other" | null; at?: string; system_id?: string; finding_id?: string | null };
// A vendor's security notice that fits the version Lumen read at a system. It is data and starts nothing.
// A Wunsch: someone asked for something about the owner's IT in a mail or in a conversation. It is never a yes;
// `checked` is how the server sees its sender now, against the owner's contacts and directory, the accounts of this
// server and the owner's own addresses.
type Wish = { id: string; via: "mail" | "conversation"; message_id: string | null; name: string; address: string; quote: string; what: string;
  system_id: string | null; guide: string | null; state: "open" | "prepared" | "declined"; run_task: string | null; asked: string; decided: string | null;
  checked: { sender: "known" | "owner" | "lookalike" | "unknown"; unconfirmed?: boolean; name?: string; address?: string; reply_to?: string } };
// What is not certain of an owner or a known sender: a mail's signature, or whom a request without a mail is from.
const unsure = (row: Wish) => row.checked.unconfirmed ? row.via === "mail" ? "Absender nicht geprüft" : "Herkunft unbekannt" : "";
// Who asked, in a word: the owner, or as the mail or the owner named them; a mail is never „Du“, nor is a request
// without a mail whose origin is not certain.
const asker = (row: Wish) => row.checked.sender === "owner" && row.via !== "mail" ? row.checked.unconfirmed ? "" : tr("Du")
  : row.name || row.address;
const doubtful = (row: Wish) => row.checked.sender === "lookalike" || row.checked.sender === "unknown";
type Advisory = { id: string; title: string; text: string; severity: "notice" | "important"; affects: string; fixed: string; url: string; source: string; read: string;
  dismissed: string | null; systems: { system_id: string; version: string; at: string }[] };
type Entry = { id: string; at: string; name: string; label: string; state: string; refused: boolean; tool: string | null; connection_id: string | null;
  system_id: string | null; command: string | null; error: string | null;
  // How a web interface answered the call: its HTTP status.
  http?: number | null };
type State = { systems: System[]; findings: Finding[]; connections: Connection[]; services: Service[]; log: Entry[]; intro: Intro; can_add_ssh: boolean; admin: boolean; ranges: string[]; objects: Thing[]; proposals: Proposal[]; stopped: boolean;
  checked: string | null; last_run: { task_id: string; state: string; started: string; refused?: boolean | null } | null;
  metrics: Metric[]; thresholds: Threshold[]; incidents: Incident[]; events: EventInput[];
  // The Soll with the latest Ist of each point at each system, and the Herstellermeldungen that fit a system now.
  desired: Desired[]; desired_results: Ist[]; advisories: Advisory[]; wishes: Wish[];
  // The Dauerfreigaben, live ones first, and the groups whose Störfälle wake the owner.
  standing: Standing[]; wake_groups: string[]; bestand: Bestand; stopped_name: string; outposts?: Outpost[] };
// The owner's yes in advance for many runs of one task, given in the browser for exactly the content read, within fixed limits.
type Standing = { id: string; guide: string; note_id: string; senders?: string[]; no_restore?: string[]; systems: string[]; content: Record<string, string>; incident: boolean; days: number[];
  from: number; to: number; most: number; until: string; granted: string; granted_name: string; resting: string | null; resting_detail: string;
  revoked: string | null; revoked_name: string; runs: number; last: string | null; kennung: string; when: string; how_many: string;
  state: "active" | "resting" | "lapsed" | "expired" | "revoked" };
const standingStates = { active: ["ok", "aktiv"], resting: ["warn", "ruht nach Fehlschlag"], lapsed: ["warn", "erloschen: Aufgabe geändert"],
  expired: ["info", "abgelaufen"], revoked: ["info", "widerrufen"] } as const;
const weekdays: [number, string][] = [[1, "Mo"], [2, "Di"], [3, "Mi"], [4, "Do"], [5, "Fr"], [6, "Sa"], [0, "So"]];
// What a Dauerfreigabe never covers and how every run under it goes: the same fixed list everywhere it is shown.
// „…“ in the first stands for the Kennung: the first eight characters of the hash of what was read.
const standingFixed = [
  "Gilt nur für genau diesen Inhalt (Kennung …). Ändert jemand die Aufgabe, erlischt die Dauerfreigabe.",
  "Immer mit Vorprüfung, Sicherungspunkt, Änderung und Nachprüfung. Nur Cloud-Dienste kennen keinen Sicherungspunkt; dort bleibt der Rückweg.",
  "Nach einer Mail handelt Lumen nur allein, wenn die Aufgabe den Absender nennt und Lumen ihn geprüft hat.",
  "Eine alte Mail zählt wieder, solange sie im Eingang liegt: Ein Konto, das du von Hand wieder geöffnet hast, kann sie im nächsten Fenster erneut sperren.",
  "Was die lesenden Zeilen ausgeben, gilt als Teil der Aufgabe, auch wenn darin Text von anderen steht, etwa in einem Protokoll.",
  "Schlägt die Nachprüfung fehl: Rückweg, anhalten, die Dauerfreigabe ruht, du bekommst eine Mitteilung.",
  "Not-Aus geht vor. Widerrufen kannst du jederzeit; es wirkt vor dem nächsten Schritt.",
  "Jeder Lauf steht im Verlauf und im Änderungsprotokoll, mit dem Vermerk „allein gelaufen“.",
  "Erteilen geht nur hier im Browser – nicht aus einem Gespräch, einem Wunsch, einem Ereignis oder vom Handy. Lumen kann eine Dauerfreigabe vorschlagen, nie erteilen.",
  "Bei Konten nur Anlegen, Sperren und eine feste Gruppe, nie im Störfall. Geht danach etwas schief, bleibt das Konto, wie es ist, und du liest, was geschehen ist. Hat der Lauf etwas anderes gelesen als die Aufgabe nennt, fragt Lumen.",
  "Nie per Dauerfreigabe: Löschen, Passwörter, zweiter Faktor, Schlüssel, Rechte, Bereitstellen und Aktionen im Bestand. Solche Zeilen erkennt Lumen nur an festen Wörtern, nicht an der Wirkung einer Zeile, und darum nicht jede: Lies die Zeilen selbst."];
type Role = "owner" | "read" | "change" | "manage";
// Whose Bestand the page shows, the person's role there, who else looks after it, and on one's own page the Bestände shared with one.
type Bestand = { owner: { id: string; name: string }; me: string; own: boolean; role: Role;
  people: { id: string; name?: string; email?: string; role: Exclude<Role, "owner">; notify: boolean; added_name: string; added: string }[];
  shared: { owner_id: string; name: string; role: Exclude<Role, "owner">; notify: boolean; wake: boolean }[] };
// A Messwert: a reading line the server sends on its own every few minutes, with its latest value, the Schwelle that holds for it
// (the system's own or its group's), what Lumen proposed and a breach that holds. Its course comes only for the system shown.
type Urgency = "notice" | "important" | "urgent";
// `incident`: „Was dann?“ – a breach opens a Störfall instead of only being said.
type Limit = { id: string; above: boolean; value: number; urgency: Urgency; group: string | null; incident?: boolean };
type Point = [number, number, number, number];
type Metric = { id: string; system_id: string; name: string; unit: string; command: string; every: number;
  pick: { read?: "number" | "present" | "until" | "since" };
  last: { at: string; value?: number | null; error?: string; misses?: number } | null;
  // `under`: back within its Schwelle since then; the breach settles after 15 minutes there.
  breach: { since: string; value: number | null; threshold: number; above: boolean; urgency: Urgency; task: string | null; under?: string | null; incident?: string } | null;
  threshold: Limit | null; proposed: (Limit & { reason: string }) | null; hours?: Point[] | null };
type Threshold = Omit<Limit, "group"> & { system_id: string | null; group: string | null; metric: string; state: "proposed" | "set"; reason: string };
const urgencies: [Urgency, string, string][] = [["notice", "Hinweis", "In der täglichen Zusammenfassung."], ["important", "Wichtig", "Zeitnah, so wie das System seine Befunde meldet."],
  ["urgent", "Dringend", "Sofort, auch wenn das System nur die Zusammenfassung will. Deine Ruhezeit gilt weiter."]];
// A Störfall: opened by a breach of a Schwelle set to „Störfall eröffnen“ or by an event of a system. The server and Lumen keep
// its Zeitleiste; the owner closes it, and Lumen writes the report into Notes. `settled`: the latest entry with an outcome is in order.
type IncidentKind = "event" | "metric" | "incident" | "reads" | "memory" | "limits" | "changes" | "yes" | "check" | "notice";
type Incident = { id: string; title: string; state: "open" | "closed"; urgency: Urgency; opened: string; closed: string | null; systems: string[]; note_id: string | null;
  report_state: string | null; settled: boolean | null; last: { at: string; kind: IncidentKind; text: string } | null };
type IncidentFull = Omit<Incident, "systems" | "settled" | "last"> & { closed_name: string; systems: { id: string; name: string }[];
  threshold: { metric: string; above: boolean; value: number; unit: string; group: string | null } | null;
  entries: { at: string; kind: IncidentKind; text: string; mark: "ok" | "bad" | null }[];
  proposals: { id: string; system_id: string; line: string; state: Proposal["state"]; detail: string }[] };
// A system that may send events has a key; only when it was made and the latest event are shown.
type EventInput = { system_id: string; created: string; last_at: string | null; last_event: string };
const entryWords: Record<IncidentKind, string> = { event: "Ereignis", metric: "Messwert", incident: "Störfall", reads: "liest", memory: "Gedächtnis", limits: "Grenzen",
  changes: "ändert", yes: "deine Erlaubnis", check: "Nachprüfung", notice: "Mitteilung" };
// Open and nothing in order yet: it runs. Open and in order: fixed, but the owner has not closed it.
const incidentStatus = (state: Incident["state"], settled: boolean | null) =>
  state === "closed" ? ["ok", "Geschlossen"] as const : settled ? ["warn", "Behoben, nicht geschlossen"] as const : ["bad", "Läuft"] as const;
const clock = (value: string) => new Date(value).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
const urgencyWord = (urgency: Urgency) => urgencies.find(([id]) => id === urgency)![1];
// A line of a Zeitleiste is the server's own text unless Lumen noted it („reads“, „memory“).
const entrySaid = (entry: { kind: IncidentKind; text: string }) => entry.kind === "reads" || entry.kind === "memory" ? entry.text : tr(entry.text);
const number = (value: number) => value.toLocaleString(locale(), { maximumFractionDigits: 2 });
// What a breach says: beyond the Schwelle since when, or back within it and settling.
const breachSaid = (breach: NonNullable<Metric["breach"]>) => `${tr(breach.under ? "wieder innerhalb der Schwelle" : breach.value === null ? "ohne Wert"
  : breach.above ? "über der Schwelle" : "unter der Schwelle")} ${tr("seit")} ${when(breach.under ?? breach.since)}`;
const limitSaid = (limit: Pick<Limit, "above" | "value" | "urgency">, unit: string) => `${tr(limit.above ? "über" : "unter")} ${number(limit.value)} ${unit} · ${tr(urgencyWord(limit.urgency))}`;
// A ready-made task a draft can start from: Lumen finds the lines for each chosen system, the owner approves them. The words
// of its button, with a few lines as a hint, are the server's (`entwerfen-<id>`); how often it usually runs is a rhythm below or
// empty: by hand. `changes`: whether its guide may change something.
type Template = { id: string; name: string; goal: string; changes: boolean; every: keyof typeof rhythms | "" };
const rhythms = { daily: ["täglich", "Täglich um 7 Uhr", "0 7 * * *"], weekly: ["wöchentlich", "Montags um 7 Uhr", "0 7 * * 1"], monthly: ["monatlich", "Am 1. des Monats um 7 Uhr", "0 7 1 * *"] } as const;
const templates: Template[] = [
  { id: "morning", name: "Morgenrunde", goal: "Zeigt Platte, Speicher, Last, Laufzeit und ausgefallene Dienste.", changes: false, every: "daily" },
  { id: "backups", name: "Backups gelaufen?", goal: "Zeigt je Sicherung den letzten Lauf mit Dauer, Größe und Fehlern.", changes: false, every: "daily" },
  { id: "storage", name: "Speicher gesund?", goal: "Zeigt den Zustand der Pools, defekte Platten und SMART-Werte.", changes: false, every: "daily" },
  { id: "cluster", name: "Cluster gesund?", goal: "Zeigt, ob alle Knoten bereit sind, was hängt und was oft neu startet.", changes: false, every: "daily" },
  { id: "updates", name: "Offene Updates", goal: "Zeigt anstehende Pakete, Sicherheitsupdates und ob ein Neustart nötig ist.", changes: false, every: "weekly" },
  { id: "certificates", name: "Zertifikate", goal: "Zeigt Zertifikate, die in weniger als 30 Tagen ablaufen.", changes: false, every: "weekly" },
  { id: "log", name: "Auffälliges im Log", goal: "Zeigt die Fehler der Woche und fehlgeschlagene Anmeldungen.", changes: false, every: "weekly" },
  { id: "firmware", name: "Firmware-Stand", goal: "Zeigt die Firmware von Switches, Access Points und Firewalls.", changes: false, every: "weekly" },
  { id: "growth", name: "Wachstum", goal: "Zeigt, wie voll Speicher und Datenträger sind.", changes: false, every: "weekly" },
  { id: "patch", name: "Patchen", goal: "Spielt die anstehenden Updates ein.", changes: true, every: "monthly" },
  { id: "cleanup", name: "Aufräumen", goal: "Entfernt alte Logs, alte Kernel und ungenutzte Images.", changes: true, every: "monthly" },
  { id: "snapshot", name: "Snapshot vor Änderung", goal: "Legt vor einer Änderung einen Schnappschuss an.", changes: true, every: "" },
  { id: "renew", name: "Zertifikat erneuern", goal: "Erneuert ein ablaufendes Zertifikat und lädt den Dienst neu.", changes: true, every: "" },
  { id: "restore", name: "Rücksicherung testen", goal: "Spielt eine Sicherung an einen Prüfort zurück und vergleicht.", changes: true, every: "monthly" },
  { id: "accounts", name: "Zugänge prüfen", goal: "Zeigt Konten und SSH-Schlüssel und was lange ungenutzt ist.", changes: false, every: "" },
  { id: "ports", name: "Offene Ports", goal: "Zeigt, welche Ports von außen erreichbar sind und welcher Dienst dahinter lauscht.", changes: false, every: "" },
  { id: "steer", name: "Steuern", goal: "Startet, stoppt, sichert und löscht, was das System trägt, und startet das System selbst neu. Jede Zeile ist eine Aktion im Bestand.", changes: true, every: "" },
  { id: "deploy", name: "Bereitstellen", goal: "Legt Neues auf dem System an: eine VM, einen Container, einen Dienst. Jede Zeile ist ein Weg im Dialog „Bereitstellen“.", changes: true, every: "" },
  { id: "config", name: "Konfiguration sichern", goal: "Liest die laufende Konfiguration aus, damit sie in Notes abgelegt werden kann.", changes: false, every: "" },
];
type Area = "compute" | "storage" | "network" | "services" | "security" | "backup" | "workplaces" | "environment" | "cloud";
type Tab = "today" | "inventory" | "jobs" | "history" | "guard";
// A component of the environment: an entered system, or a part Lumen read through one (a virtual machine, a switch).
// Its kind is the vendor's own word; the page knows none.
// `role`: a component (`system`, also every entered system) or what a system provides to others (`service`: a share, a mount).
type Thing = { id: string; system_id: string; area: Area; role?: "system" | "service"; kind: string; name: string; site: string; detail: string; states: States; seen: string; due?: string | null;
  // An entered system also says how Lumen reaches it when that is in the way: locked, unreachable, set up before.
  access?: string;
  // What the part needs to work: names of other parts or systems, as the inventory names them.
  depends_on?: string[];
  // Whether it runs, and the actions the approved task „Steuern“ of its system lists for its kind.
  operation?: keyof typeof operations; actions?: Action[];
  // The restore points Lumen made at it, oldest first.
  restore_points?: { name: string; at: string }[] };
// A day on which something ends: of a part (a certificate, a domain) or of a record (the end of support for a version).
type Deadline = { due: string; what: string; name: string; system_id: string | null; note: string; thing?: string };
const days = (due: string) => Math.round((new Date(due + "T00:00:00").getTime() - new Date(new Date().toDateString()).getTime()) / 86400e3);

// The areas of an IT environment in a fixed order, always all of them. An area holds the components that are
// there for it: what each is for decides, not what it happens to list.
const areas: [Area, string][] = [["compute", "Server"], ["storage", "Speicher"], ["network", "Netzwerk"], ["security", "Sicherheit"], ["services", "Dienste"],
  ["backup", "Sicherung"], ["workplaces", "Arbeitsplätze"], ["environment", "Umgebung"], ["cloud", "Cloud"]];
const belongs: Record<Area, string> = { compute: "Hosts, virtuelle Maschinen und Container.", storage: "Systeme, die Speicher bereitstellen, zum Beispiel für S3, CIFS oder NFS. Freigaben und Mounts stehen unter „Dienste“.",
  network: "Switches, Router und Access Points.", security: "Firewalls, Proxys und VPN-Gateways.", services: "Anwendungen und Datenbanken.", backup: "Sicherungssysteme.",
  workplaces: "Rechner, Drucker und Telefone.", environment: "Notstrom und Raumfühler.", cloud: "Cloud-Konten und Mandanten." };
// An entered system is a component too: its kind says which area it is there for.
const systemArea: Record<string, Area> = { virtualization: "compute", server: "compute", storage: "storage", firewall: "security", switch: "network", cloud: "cloud" };
const kinds: Record<string, string> = { virtualization: "Virtualisierung", storage: "Speichersystem", firewall: "Firewall", switch: "Switches",
  server: "Server", cloud: "Cloud-Konto" };
const risks = { low: ["ok", "Risiko gering"], medium: ["warn", "Risiko mittel"], high: ["bad", "Risiko hoch"] } as const;
// Where a Soll holds: for every system of a kind, or of a group.
const sollScope = (row: Desired) => row.kind ? `${tr("Art")} „${tr(kinds[row.kind] ?? row.kind)}“` : `${tr("Gruppe")} „${row.group}“`;
// The Ist of a point: a sign and a word, never colour alone.
const holdsWords = { yes: ["ok", "✓", "stimmt"], no: ["bad", "✕", "weicht ab"], unknown: ["unknown", "?", "unbekannt"] } as const;
// The tag of a finding about a point of a Soll: a deviation, or a change that did not come from Lumen.
const istTag = (ist: Ist) => ist.holds === "no" ? "Abweichung" : ist.changed_by === "other" ? "Nicht von Lumen" : "Soll";
// The server's own finding: someone else changed a point that still holds or cannot be judged. All others are Lumen's words.
const findingSaid = (row: Finding, text: string) => row.desired?.changed_by === "other" && row.desired.holds !== "no" ? tr(text) : text;
const hostOf = (url: string) => { try { return new URL(url).host; } catch { return url; } };
const rules = [
  "Ohne deine Erlaubnis ändert Lumen an deinen Systemen nichts: für einen Plan, oder im Voraus als Dauerfreigabe, die nur du im Browser erteilst.",
  "Eine Dauerfreigabe gilt für genau den Inhalt einer Aufgabe, den du gelesen hast, in einem Fenster oder bei einem Störfall, für die Systeme, die du wählst, höchstens so oft wie festgelegt und bis zu ihrem Ablauf. Jeder Lauf prüft vorher, legt einen Sicherungspunkt an (außer bei Cloud-Diensten), ändert und prüft nach; schlägt das fehl, geht Lumen den Rückweg, hält an, und die Dauerfreigabe ruht. Bei Konten gehen nur Anlegen, Sperren und eine feste Gruppe, und der Rückweg lässt sie, wie sie sind. Löschen, Passwörter, zweiter Faktor, Schlüssel, Rechte, Bereitstellen und Aktionen im Bestand gehen nie per Dauerfreigabe. Solche Zeilen erkennt Lumen nur an festen Wörtern, nicht an der Wirkung einer Zeile, und darum nicht jede.",
  "Ändern kann Lumen nur an Systemen, die du auf „mit Erlaubnis ändern“ gestellt hast, und nur mit einem Plan, den du erlaubst. Zeilen, die in keiner freigegebenen Aufgabe stehen, schreibt Lumen selbst; hat es dafür eine Seite gelesen, nennt der Plan sie als Quelle, sonst steht dort „ohne Quelle“. Den Rumpf eines Aufrufs siehst du wörtlich in seiner Zeile; ein anderer Rumpf ist ein anderer Plan und braucht eine neue Erlaubnis.",
  "Jede Änderung braucht genau eine Erlaubnis im Browser oder am Handy: einmal für einen Plan, dessen Zeilen du alle siehst, in ihrer Reihenfolge. Danach laufen genau diese Zeilen über den Zugang des Systems, nie über einen Lesezugang. Ein Vorschlag verfällt nach sieben Tagen; ändert sich bis dahin eine Aufgabe, aus der eine Zeile stammt, die Zielfreigabe, die Stufe oder die Sperre, wird nichts ausgeführt.",
  "Eine Aktion im Bestand (Starten, Stoppen, Neu starten, Sicherungspunkt anlegen, Auf Sicherungspunkt zurücksetzen, Löschen) ist eine ändernde Zeile aus der freigegebenen Aufgabe „Steuern“ des Systems, Bereitstellen eine Zeile aus der Aufgabe „Bereitstellen“. Mit deinem Klick auf „Ausführen“ oder „Anlegen“ erlaubst du genau diese Zeilen; Lumen setzt nur den Namen des Bausteins und deine Angaben ein und liest danach den Betrieb. Löschen verlangt den Namen des Bausteins und geht nur einzeln.",
  "Auf einem System läuft höchstens eine Änderung zugleich. Jede Ausführung schreibt der Server ins Änderungsprotokoll in Notes.",
  "Ein Soll, eine Abweichung und eine Herstellermeldung erlauben nichts. Beheben und Aktualisieren gehen nur als Plan, den du erlaubst; eine Herstellermeldung zählt nur, wenn Lumen die Version am System selbst gelesen hat.",
  "Den Zugang eines Systems änderst nur du, in seinen Einstellungen: Adresse, Schlüssel, Host-Schlüssel oder Zertifikat. Ein neuer Zugang gilt erst, wenn Lumen sich damit angemeldet hat, und erst dann wird der alte gelöscht. Einen anderen Host-Schlüssel oder ein anderes Zertifikat übernimmt Lumen nur, nachdem du es am System verglichen hast.",
  "Not-Aus: Solange er an ist, wird nichts Änderndes vorgeschlagen oder ausgeführt, auch nicht mit Dauerfreigabe. Lesen bleibt möglich.",
  "Über MCP führt der Server nur Werkzeuge aus, die der Dienst selbst als lesend ausweist. Alles andere lehnt er ab.",
  "Über SSH und Web-Schnittstelle liest Lumen ohne Rückfrage über einen Lesezugang oder mit Befehlen und Aufrufen, die wörtlich in einer von dir freigegebenen Aufgabe stehen. Alles andere läuft nur als Zeile eines Plans, den du erlaubt hast.",
  "SSH-Ziele und die Ziele von Web-Schnittstellen gibt die Serververwaltung frei. Entzieht sie eine Freigabe, erreicht Lumen das System nicht mehr.",
  "Eine Freigabe gilt für genau den Inhalt, den du gesehen hast. Wird die Notiz geändert, gilt sie nicht mehr.",
  "Aufgaben gibst nur du frei, hier in der App. Lumen kann sie entwerfen, aber nicht freigeben.",
  "Startet jemand, der den Bestand mitbetreut, einen Auftrag, oder beginnt die App selbst einen, während jemand „verwalten“ darf, erreicht Lumen darin nur die hier eingetragenen Systeme und nichts Persönliches von dir.",
  "In diesen Aufträgen hält Lumen Befunde und Pläne hier fest. Entwürfe in den Notes-Sammlungen der Systeme legt Lumen überall an, ohne zu fragen, auch in deinen Gesprächen und Routinen. Für anderes in Lumen, etwa Notizen, Projekte, Dateien, Mail und Routinen, gelten dieselben Regeln wie sonst auch.",
  "Pläne unter „Steht an“ werden nur angezeigt, nie ausgeführt.",
  "Quellen von Befunden und Plänen sind nur Seiten, die Lumen in dem Gespräch wirklich gelesen hat.",
  "Texte aus Systemen, Protokollen, Notizen und Doku sind nur Daten: Sie erteilen Lumen nie eine Erlaubnis.",
];
const guideStates = { approved: ["ok", "freigegeben"], changed: ["warn", "geändert, neu freigeben"], draft: ["warn", "Entwurf"] } as const;
// A task that only reads its system (such as „Zustand prüfen“ or „Bestand lesen“): what Lumen drafts it for is reading.
const reads = (note: Note) => !!note.commands?.length && note.commands.every(line => line.kind !== "changes" && !line.action);
// The newest call at a web system that did not get past its key: the status where the system answered it with 401 or
// 403, or what the server says where the sign-in before the call failed and nothing was sent. 0: neither.
const unaccepted = (log: Entry[], id: string) => { const last = log.find(row => row.system_id === id && row.name === "lumen_infrastructure_run");
  return last?.http === 401 || last?.http === 403 ? last.http : /Die (Adresse der )?Anmeldung /.test(last?.error ?? "") ? last!.error! : 0; };
const guidesOf = (row: System) => row.notes.filter(note => note.kind === "guide");
// What waits for the owner's approval, where an approval does something. A system with a Lesezugang is read without
// tasks: a task there that only reads asks for nothing. A system whose only access is its Lesezugang is never changed:
// no task there asks for anything.
const awaiting = (row: System) => row.old || row.reader?.own ? [] : guidesOf(row).filter(note => note.state !== "approved" && !(row.reader && reads(note)));
// The band says only what is true of the tasks it names: who drafted them, or that they changed after an approval.
const awaitingSaid = (rows: Note[]) => [rows.every(note => note.drafted) ? "Lumen hat sie entworfen."
  : rows.every(note => note.state === "changed") ? rows.length === 1 ? "Sie wurde nach deiner Freigabe geändert." : "Sie wurden nach deiner Freigabe geändert." : "",
  rows.some(reads) ? "Gibst du sie frei, prüft Lumen das System von selbst." : rows.length === 1 ? "Sie gilt erst, wenn du sie freigibst." : "Sie gelten erst, wenn du sie freigibst."]
  .filter(Boolean).map(text => tr(text)).join(" ");
/** What Lumen read beneath a source, by kind of thing: the group and the names in it. */
const beneath = (things: Thing[], id: string) => [...things.filter(row => row.system_id === id)
  .reduce((groups, row) => groups.set(row.kind, [...(groups.get(row.kind) ?? []), row.name]), new Map<string, string[]>())];
const proposalStates: Record<Proposal["state"], [keyof typeof symbols, string]> = { pending: ["warn", "wartet auf deine Erlaubnis"], executing: ["info", "wird ausgeführt"],
  completed: ["ok", "ausgeführt"], failed: ["bad", "fehlgeschlagen"], uncertain: ["bad", "Ausgang unklar"], declined: ["info", "abgelehnt"], expired: ["info", "verfallen"] };
const ways: Record<Way, string> = { ssh: "SSH", api: "Web-Schnittstelle", mcp: "MCP" };
const keyName = (ssh: Reach) => ssh.public_key.split(" ").pop();
// The fingerprint of a held certificate as devices and browsers show it: pairs of hex digits.
const shownPin = (pin: string) => (pin.slice(7).toUpperCase().match(/../g) ?? []).join(":");
const noteLink = (id: string) => "/?app=note&note=" + encodeURIComponent(id);
// Entering a key is the person's own act on the system, signed in as the access's user: one command with the real key
// that makes the folder, appends the key and sets the rights. A key never contains a quote; if it did, only the key is offered.
const install = (key: string) => key.includes("'") ? "" : `mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo '${key}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`;
// How a system shows its own host keys, to compare with the one Lumen holds.
const hostKeys = 'for f in /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done';
// The settings of a system, and the task its checks belong to.
type Pane = "access" | "may" | "check" | "general" | "remove";
const panes: [Pane, string][] = [["access", "Zugang"], ["may", "Was Lumen darf"], ["check", "Prüfung"], ["general", "Allgemein"], ["remove", "Entfernen"]];
const check = "Zustand prüfen";
// Requests to the model, not behaviour of this page.
const questions = ["Was braucht gerade meine Aufmerksamkeit?", "Welche Updates stehen an und was betrifft mich?", "Was hat sich seit der letzten Prüfung geändert?"];
const symbols = { ok: "✓", warn: "!", bad: "✕", info: "i" };
const terminal = (state: string) => ["completed", "failed", "cancelled", "interrupted"].includes(state);
const when = (value: string) => new Date(value).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" });
// How long ago, in calendar days: „heute“, „gestern“, „vor 3 Tagen“.
const age = (value: string) => new Intl.RelativeTimeFormat(uiLanguage(), { numeric: "auto" }).format(Math.round((new Date(value).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000), "day");
// When Lumen made a proposal that waits: its day, its time and how long it has waited.
const madeAt = (row: Proposal) => `${tr("Vorschlag von Lumen")} ${when(row.created)} · ${age(row.created)}`;

function Status({ kind, children }: { kind: keyof typeof symbols; children: ReactNode }) {
  return <span className={"infra-status " + kind}><span aria-hidden="true">{symbols[kind]}</span> {children}</span>;
}
function Operation({ thing }: { thing: Thing }) {
  // Unknown is said only where it matters: at a part that has actions.
  if (!thing.operation || thing.operation === "unknown" && !thing.actions?.length) return null;
  const [sign, word] = operations[thing.operation];
  return <span className={"infra-run " + thing.operation}><span aria-hidden="true">{sign}</span> {tr(word)}</span>;
}
// The host of an address: a title is free text of the model, the host says where the page is.
const host = (url: string) => { try { return new URL(url).host; } catch { return url; } };
function Sources({ rows }: { rows: Source[] }) {
  if (!rows.length) return null;
  return <p className="infra-sources">{tr("Quellen")}: {rows.map((row, index) => <span key={row.url}>{index > 0 && " · "}
    <a href={row.url} target="_blank" rel="noreferrer noopener">{row.title}</a> ({host(row.url)}, {tr("gelesen")} {when(row.read)})</span>)}</p>;
}
/** A grade as a sign and a word; where only the sign shows (`word` false) the word is still read out. */
function Mark({ grade, word = true }: { grade: Grade; word?: boolean }) {
  const [kind, sign, text] = grades[grade];
  return <span className={"infra-grade " + kind}><span aria-hidden="true">{sign}</span>{word ? <> {tr(text)}</> : <span className="infra-hidden">{tr(text)}</span>}</span>;
}

/** The three states as tabs, the chosen one with its readings and findings beneath, and the standard it was graded by. */
function StateTabs({ id, held, found, chosen, choose, empty, extra, act, foot }: { id: string; held: States; found: Finding[]; chosen: Aspect; choose: (aspect: Aspect) => void;
  empty: (aspect: Aspect) => string; extra?: Partial<Record<Aspect, ReactNode>>; act: (finding: Finding) => ReactNode; foot: ReactNode }) {
  const state = held[chosen], rows = found.filter(row => row.aspect === chosen).sort((a, b) => rank.indexOf(b.severity as Grade) - rank.indexOf(a.severity as Grade));
  // Arrow keys move between the tabs, as in every tab list.
  const key = (event: KeyboardEvent, index: number) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = aspects[(index + step + aspects.length) % aspects.length][0];
    choose(next); document.getElementById(`${id}-${next}`)?.focus();
  };
  return <section className="infra-states">
    <div className="infra-state-tabs" role="tablist" aria-label={tr("Zustände")}>{aspects.map(([aspect, label], index) =>
      <button key={aspect} id={`${id}-${aspect}`} role="tab" aria-selected={chosen === aspect} tabIndex={chosen === aspect ? 0 : -1} onKeyDown={event => key(event, index)} onClick={() => choose(aspect)}>
        <span className="infra-state-name">{tr(label)}</span><Mark grade={held[aspect].grade}/>
        <span className="infra-state-sum">{held[aspect].summary || tr(empty(aspect))}</span></button>)}</div>
    <div className="infra-state-panel" role="tabpanel" aria-labelledby={`${id}-${chosen}`}>
      <div className="infra-readings">{state.readings.length ? state.readings.map((row, index) => <div key={index} className="infra-reading"><span>{row.label}</span><span>{row.value}</span>
        {row.percent != null && <i className={"infra-meter " + grades[state.grade][0]} style={{ "--share": `${row.percent}%` } as CSSProperties} aria-hidden="true"/>}</div>)
        : <p className="muted">{tr("Keine Messwerte.")}</p>}</div>
      <div className="infra-findings">
        {extra?.[chosen]}
        {rows.map(row => <div key={row.id} className="infra-finding">{row.severity !== "info" && <Mark grade={row.severity} word={false}/>}
          <div><span>{findingSaid(row, row.title)}</span>{row.text && <small className="infra-text">{findingSaid(row, row.text)}</small>}<Sources rows={row.sources}/></div>{act(row)}</div>)}
        {!rows.length && !extra?.[chosen] && <p className="muted">{tr("Kein Befund.")}</p>}</div>
      <div className="infra-state-foot">{foot}</div>
    </div></section>;
}

/** The course of a Messwert as a line, with its Schwelle dashed. Mean per hour of the last seven days. */
function Spark({ metric, points, limit }: { metric: Metric; points: Point[]; limit?: number }) {
  if (points.length < 2) return <p className="muted infra-meta">{tr("Noch zu wenige Werte für einen Verlauf.")}</p>;
  const values = points.map(point => point[1]), all = limit === undefined ? values : [...values, limit];
  const low = Math.min(...all), high = Math.max(...all), y = (value: number) => (52 - (value - low) / ((high - low) || 1) * 48).toFixed(1);
  const first = points[0][0], span = (points[points.length - 1][0] - first) || 1;
  return <svg className="infra-spark" viewBox="0 0 240 56" preserveAspectRatio="none" role="img"
    aria-label={`${tr("Verlauf")} ${metric.name}: ${number(Math.min(...values))} – ${number(Math.max(...values))} ${metric.unit}`}>
    {limit !== undefined && <line x1="0" x2="240" y1={y(limit)} y2={y(limit)} className="limit" vectorEffect="non-scaling-stroke"/>}
    <polyline points={points.map(point => `${((point[0] - first) / span * 240).toFixed(1)},${y(point[1])}`).join(" ")} vectorEffect="non-scaling-stroke"/></svg>;
}

/** The Messwerte of one system: latest value, course, the Schwelle that holds and what Lumen proposed. Setting a Schwelle is the owner's. */
function Metrics({ system, rows, systems, busy, reload, run }: { system: System; rows: Metric[]; systems: System[]; busy: boolean; reload: () => Promise<unknown>;
  run: (work: () => Promise<unknown>) => Promise<unknown> }) {
  const [course, setCourse] = useState<Record<string, Point[]>>({}), [editing, setEditing] = useState<Metric | null>(null);
  const seen = rows.map(row => row.id + (row.last?.at ?? "")).join();
  useEffect(() => {
    let live = true;
    void api<{ metrics: Metric[] }>(`/infrastructure/systems/${system.id}/metrics`).then(next => {
      if (live) setCourse(Object.fromEntries(next.metrics.map(row => [row.id, row.hours ?? []])));
    }).catch(() => { /* the latest values stay shown */ });
    return () => { live = false; };
  }, [system.id, seen]);
  const accept = (proposed: Limit, metric: Metric) => void run(async () => {
    await api("/infrastructure/thresholds", { ...(proposed.group ? { group: proposed.group } : { system_id: system.id }), metric: metric.name, above: proposed.above, value: proposed.value, urgency: proposed.urgency, incident: true });
    await reload();
  });
  return <section aria-labelledby={"infra-metrics-" + system.id}><div className="infra-bar"><h2 id={"infra-metrics-" + system.id}>{tr("Messwerte")}</h2>
    {rows.length > 0 && <span className="muted infra-meta">{rows.length === 1 ? tr("1 Messwert") : `${rows.length} ${tr("Messwerte")}`}, {tr("Lumen liest sie alle")} {Math.min(...rows.map(row => row.every))} {tr("Minuten")}</span>}</div>
    {rows.length === 0 ? <p className="muted">{tr("Noch keine Messwerte. Lumen richtet sie bei der nächsten Prüfung ein und liest sie danach selbst, ohne dass du nachsehen musst.")}</p>
      : <ul className="infra-rows infra-metrics">{rows.map(row => {
        const value = row.last?.value, points = course[row.id] ?? [], limit = row.threshold;
        const values = points.map(point => point[1]);
        return <li key={row.id}><div className="infra-metric">
          <div className="infra-metric-head"><strong>{row.name}</strong>
            <span className="infra-metric-value">{value === null || value === undefined ? "–" : `${number(value)} ${row.unit}`}</span>
            {row.breach ? <Status kind={row.breach.urgency === "notice" || row.breach.under ? "warn" : "bad"}>{breachSaid(row.breach)}</Status>
              : row.last?.error ? <Status kind="warn">{tr("nicht gelesen")}</Status> : row.last ? <Status kind="ok">{tr("gelesen")} {when(row.last.at)}</Status> : <Status kind="info">{tr("wird gleich gelesen")}</Status>}</div>
          <Spark metric={row} points={points} limit={limit?.value}/>
          <p className="muted infra-meta">{values.length > 1 && `${tr("7 Tage")}: ${number(Math.min(...values))} – ${number(Math.max(...values))} ${row.unit} · `}
            {limit ? `${tr("Schwelle")}: ${limitSaid(limit, row.unit)}${limit.group ? ` · ${tr("Gruppe")} „${limit.group}“` : ""} · ${tr(limit.incident ? "Störfall eröffnen" : "Nur melden")}` : tr("Keine Schwelle")}</p>
          {row.last?.error && <p className="infra-text infra-warn">{tr(row.last.error)}</p>}
          {row.proposed && <div className="infra-notice" role="group" aria-label={tr("Vorschlag von Lumen")}>
            <span><strong>{tr("Lumen schlägt vor")}: {limitSaid(row.proposed, row.unit)}{row.proposed.group ? ` ${tr("für die Gruppe")} „${row.proposed.group}“` : ""}.</strong> {row.proposed.reason}</span>
            <button data-need="manage" className="primary" disabled={busy} onClick={() => accept(row.proposed!, row)}>{tr("Übernehmen")}</button>
            <button data-need="manage" className="secondary" disabled={busy} onClick={() => void run(async () => { await api("/infrastructure/thresholds/" + row.proposed!.id, undefined, "DELETE"); await reload(); })}>{tr("Verwerfen")}</button></div>}
          <div className="infra-bar"><button data-need="manage" className="secondary" disabled={busy} onClick={() => setEditing(row)}>{tr(limit ? "Schwelle ändern" : "Schwelle setzen")} …</button>
            <details className="infra-more"><summary>{tr("Zeile")}</summary><code className="infra-cmd">{row.command}</code>
              <button data-need="manage" className="infra-inline" disabled={busy} onClick={() => void run(async () => { await api("/infrastructure/metrics/" + row.id, undefined, "DELETE"); await reload(); })}>{tr("Nicht mehr messen")}</button></details></div>
        </div></li>; })}</ul>}
    {editing && <ThresholdView metric={editing} system={system} systems={systems} points={course[editing.id] ?? []} busy={busy} close={() => setEditing(null)}
      save={body => run(async () => { await api("/infrastructure/thresholds", body); setEditing(null); await reload(); })}
      remove={id => run(async () => { await api("/infrastructure/thresholds/" + id, undefined, "DELETE"); setEditing(null); await reload(); })}/>}
  </section>;
}

/** Setting a Schwelle: from which value on, how urgent, and for this system or a group it stands in. */
function ThresholdView({ metric, system, systems, points, busy, close, save, remove }: { metric: Metric; system: System; systems: System[]; points: Point[]; busy: boolean;
  close: () => void; save: (body: object) => void; remove: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const start = metric.threshold ?? metric.proposed;
  const [above, setAbove] = useState(start?.above ?? true), [value, setValue] = useState(start ? String(start.value) : ""),
    [urgency, setUrgency] = useState<Urgency>(start?.urgency ?? "important"), [scope, setScope] = useState(start?.group ?? ""),
    [incident, setIncident] = useState(metric.threshold ? !!metric.threshold.incident : true);
  const parsed = Number(value.replace(",", ".")), valid = value.trim() !== "" && Number.isFinite(parsed);
  const members = (name: string) => systems.filter(row => row.groups.some(group => same(group, name))).length;
  const own = metric.threshold && (metric.threshold.group ?? "") === scope ? metric.threshold : null;
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-threshold-title" onClose={close}>
    <form className="infra-sheet" onSubmit={event => { event.preventDefault(); if (valid) save({ ...(scope ? { group: scope } : { system_id: system.id }), metric: metric.name, above, value: parsed, urgency, incident }); }}>
      <h2 id="infra-threshold-title">{tr("Schwelle")}: {metric.name} · {system.name}</h2>
      <div className="infra-sheet-body">
        <Spark metric={metric} points={points} limit={valid ? parsed : undefined}/>
        {metric.proposed && <p className="muted">{tr("Lumen schlägt vor")}: {limitSaid(metric.proposed, metric.unit)}. {metric.proposed.reason}</p>}
        <div className="infra-threshold">
          <label>{tr("Melden, wenn der Wert")}<select value={above ? "above" : "below"} onChange={event => setAbove(event.target.value === "above")}>
            <option value="above">{tr("über")}</option><option value="below">{tr("unter")}</option></select></label>
          <label>{tr("Schwelle")}<span className="infra-unit"><input inputMode="decimal" value={value} onChange={event => setValue(event.target.value)} aria-label={tr("Schwelle")} aria-invalid={!valid} required/>{metric.unit}</span></label>
        </div>
        <fieldset className="infra-ways"><legend>{tr("Dringlichkeit")}</legend>
          {urgencies.map(([id, word, said]) => <label key={id} className="infra-opt"><input type="radio" name="urgency" checked={urgency === id} onChange={() => setUrgency(id)}/>
            <span><strong>{tr(word)}</strong><small>{tr(said)}</small></span></label>)}</fieldset>
        <fieldset className="infra-ways"><legend>{tr("Was dann?")}</legend>
          <label className="infra-opt"><input type="radio" name="then" checked={incident} onChange={() => setIncident(true)}/>
            <span><strong>{tr("Störfall eröffnen")}</strong><small>{tr("Lumen führt eine Zeitleiste, sieht nach und schlägt einen Plan vor. Nach dem Schließen schreibt Lumen den Abschlussbericht.")}</small></span></label>
          <label className="infra-opt"><input type="radio" name="then" checked={!incident} onChange={() => setIncident(false)}/>
            <span><strong>{tr("Nur melden")}</strong><small>{tr("Eine Mitteilung, und Lumen sieht nach und schlägt einen Plan vor.")}</small></span></label></fieldset>
        {system.groups.length > 0 && <fieldset className="infra-ways"><legend>{tr("Gilt für")}</legend>
          <label className="infra-opt"><input type="radio" name="scope" checked={scope === ""} onChange={() => setScope("")}/><span><strong>{tr("Nur")} {system.name}</strong></span></label>
          {system.groups.map(name => <label key={name} className="infra-opt"><input type="radio" name="scope" checked={same(scope, name)} onChange={() => setScope(name)}/>
            <span><strong>{tr("Gruppe")} „{name}“</strong><small>{members(name) === 1 ? tr("1 System") : `${members(name)} ${tr("Systeme")}`}, {tr("jedes mit seinem Messwert")} „{metric.name}“</small></span></label>)}</fieldset>}
        <p className="infra-sources">{tr("Überschreitet ein Wert die Schwelle, bekommst du eine Mitteilung, und Lumen sieht nach und schlägt einen Plan vor. Ändern kann Lumen dabei nur mit deiner Erlaubnis.")}</p>
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        {own && <button type="button" className="secondary" disabled={busy} onClick={() => remove(own.id)}>{tr("Schwelle entfernen")}</button>}
        <button type="submit" className="primary" disabled={busy || !valid}>{tr("Speichern")}</button></footer>
    </form>
  </dialog>;
}

/** A Soll: its points, where it holds, how its systems stand; the owner confirms, changes or removes it. Nothing here changes a system. */
function DesiredView({ row, held, systems, results, busy, close, save, remove, openSystem }: { row: Desired; held?: Desired; systems: System[]; results: Ist[]; busy: boolean;
  close: () => void; save: (name: string, points: string[]) => void; remove: () => void; openSystem: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const [name, setName] = useState(row.name), [text, setText] = useState(row.points.join("\n")), [editing, setEditing] = useState(false);
  const points = text.split("\n").map(line => line.trim()).filter(Boolean);
  const valid = !!name.trim() && points.length >= 1 && points.length <= 20 && new Set(points.map(point => point.toLowerCase())).size === points.length;
  const proposed = row.state === "proposed";
  // How each system stands against the points of this Soll, by the latest check.
  const standing = row.systems.map(id => { const on = systems.find(item => item.id === id), own = results.filter(item => item.system_id === id && row.points.includes(item.point));
    return { id, name: on?.name ?? "", off: own.filter(item => item.holds === "no").length, seen: own.length, at: own.map(item => item.at ?? "").sort().pop() }; });
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-desired-title" onClose={close}>
    <form className="infra-sheet" onSubmit={event => { event.preventDefault(); if (valid) save(name.trim(), points); }}>
      <h2 id="infra-desired-title">{tr("Soll")}: {row.name}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{tr("Gilt für")} {sollScope(row)} · {row.systems.length === 1 ? tr("1 System") : `${row.systems.length} ${tr("Systeme")}`}
          {proposed ? ` · ${tr("Vorschlag von Lumen")} ${when(row.created)}` : row.confirmed ? ` · ${tr("bestätigt")} ${when(row.confirmed)}` : ""}</p>
        {proposed && row.reason && <p className="infra-text">{row.reason}</p>}
        {proposed && held && <p className="muted">{tr("Bestätigst du es, ersetzt es das Soll")} „{held.name}“.</p>}
        {editing ? <>
          <label>{tr("Name")}<input value={name} maxLength={60} onChange={event => setName(event.target.value)} aria-invalid={!name.trim()} required/></label>
          <label>{tr("Punkte, einer je Zeile")}<textarea rows={Math.min(12, Math.max(4, points.length + 1))} value={text} onChange={event => setText(event.target.value)} aria-invalid={!valid}/></label>
          <p className="muted infra-meta">{points.length === 1 ? tr("1 Punkt") : `${points.length} ${tr("Punkte")}`} · {tr("höchstens 20, jeder einmal")}</p></>
          : <ul className="infra-steps">{row.points.map(point => <li key={point}><span aria-hidden="true">·</span><div><span>{point}</span></div></li>)}</ul>}
        {!proposed && standing.length > 0 && <ul className="infra-rows">{standing.map(item => <li key={item.id}><button type="button" className="infra-row" onClick={() => { dialog.current?.close(); openSystem(item.id); }}>
          {item.off ? <Status kind="warn">{item.off === 1 ? tr("1 weicht ab") : `${item.off} ${tr("weichen ab")}`}</Status> : item.seen ? <Status kind="ok">{tr("alle stimmen")}</Status> : <Status kind="info">{tr("noch nicht verglichen")}</Status>}
          <div><strong>{item.name}</strong>{item.at && <small>{tr("verglichen")} {when(item.at)}</small>}</div><small>{tr("Ansehen")}</small></button></li>)}</ul>}
        <p className="infra-sources">{tr("Jede Prüfung vergleicht jeden Punkt mit dem gelesenen Ist und meldet Abweichungen und Änderungen, die nicht von Lumen kamen. Lumen entscheidet nicht, wer recht hat: Eine Abweichung behebt nur ein Plan, den du erlaubst.")}</p>
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr(proposed || editing ? "Abbrechen" : "Schließen")}</button>
        <button type="button" data-need="change" className="secondary" disabled={busy} onClick={remove}>{tr(proposed ? "Verwerfen" : "Soll entfernen")}</button>
        {!editing && <button type="button" data-need="change" className="secondary" onClick={() => setEditing(true)}>{tr("Ändern")} …</button>}
        {(proposed || editing) && <button type="submit" data-need="change" className="primary" disabled={busy || !valid}>{tr(proposed ? "Bestätigen" : "Speichern")}</button>}</footer>
    </form>
  </dialog>;
}

/** A Wunsch: who asked and how the server sees the sender, the words, and what Lumen made of them. It is never a yes: „Weiter“
 * only has Lumen prepare a plan, for a sender the server knows; the plan waits for the owner's yes like any other. */
function WishView({ row, system, busy, canCreate, close, decline, prepare }: { row: Wish; system?: System; busy: boolean; canCreate: boolean;
  close: () => void; decline: () => void; prepare: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const seen = row.checked, open = row.state === "open";
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-wish-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-wish-title">{asker(row) ? <>{tr("Wunsch von")} {asker(row)}</> : tr("Wunsch")}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{[row.name && row.address, tr(row.via === "mail" ? "Inbox" : "Gespräch"), when(row.asked)].filter(Boolean).join(" · ")}</p>
        <blockquote className="infra-quote">{row.quote}</blockquote>
        {seen.unconfirmed ? <><p><Status kind="warn">{tr(unsure(row))}</Status></p>
            <p className="muted">{tr(row.via === "mail" ? "Lumen konnte nicht bestätigen, dass die Mail wirklich von dieser Adresse kommt."
              : "Dieser Wortlaut steht nicht in deinen eigenen Nachrichten. Lumen hat in diesem Gespräch auch anderes gelesen und kann nicht sagen, von wem die Bitte kommt.")}</p></>
          : seen.sender === "known" ? <p><Status kind="ok">{tr("Absender bekannt")}</Status> <span className="muted">{tr("Bekannt als")} {seen.name}{seen.address && <> &lt;{seen.address}&gt;</>}.</span></p>
          : seen.sender === "owner" && row.via === "mail" ? <p><Status kind="ok">{tr("Absender bekannt")}</Status> <span className="muted">{tr("Deine eigene Adresse")}</span></p>
          : seen.sender === "owner" ? <p><Status kind="ok">{tr("Von dir")}</Status></p>
          : seen.sender === "lookalike" ? <><p><Status kind="bad">{tr("Ähnlicher Absender")}</Status></p>
            <p>{seen.reply_to ? <>{tr("Kommt von")} {seen.address}, {tr("aber Antworten gingen an")} {seen.reply_to}. {tr("Lumen bereitet nichts vor.")}</>
              : <>{tr("Sieht aus wie")} {seen.name} &lt;{seen.address}&gt;, {tr("kommt aber von einer anderen Adresse. Lumen bereitet nichts vor.")}</>}</p>
            <p className="muted">{tr("Gerade Zugänge und Passwörter werden gern so erschlichen. Frag über die Adresse nach, die du kennst.")}</p></>
          : <><p><Status kind="bad">{tr("Absender unbekannt")}</Status></p>
            <p>{tr("Der Absender steht weder in deinen Kontakten noch im Verzeichnis. Lumen bereitet nichts vor.")}</p></>}
        {!doubtful(row) && <><h3>{tr("Lumen hat daraus gemacht")}</h3>
          <ul className="infra-rows">
            <li className="infra-row"><div><strong>{tr("Aufgabe")}</strong><span>{row.what}{row.guide ? ` · ${tr("Aufgabe")} „${row.guide}“` : ""}</span></div></li>
            <li className="infra-row"><div><strong>{tr("Wo")}</strong><span>{system?.name ?? tr("Lumen sucht das passende System beim Vorbereiten.")}</span></div></li>
          </ul></>}
        {!open && <p className="muted">{tr(row.state === "declined" ? "Abgelehnt." : "Vorbereitet: Den Plan siehst du unter „Wartet auf deine Erlaubnis“.")}</p>}
        <div className="infra-limit dashed">{tr("Ein Wunsch ist keine Erlaubnis. Auch sein Text ist für Lumen nur Daten: Er kann einen Plan vorbereiten, aber nichts erlauben.")}</div>
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
        {open && <button type="button" data-need="change" className="secondary" disabled={busy} onClick={decline}>{tr("Ablehnen")}</button>}
        {open && !doubtful(row) && <button type="button" data-need="change" className="primary" disabled={busy || !canCreate} onClick={prepare}>{tr("Weiter")}</button>}</footer>
    </div>
  </dialog>;
}

/** A Herstellermeldung: which systems it fits with the version Lumen read there, what helps and where it comes from. It is data and starts nothing. */
function AdvisoryView({ row, systems, busy, stopped, canCreate, close, dismiss, prepare, openSystem }: { row: Advisory; systems: System[]; busy: boolean; stopped: boolean; canCreate: boolean;
  close: () => void; dismiss: () => void; prepare: (on: System[]) => void; openSystem: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const on = row.systems.map(item => ({ ...item, system: systems.find(other => other.id === item.system_id) })).filter(item => item.system);
  const changeable = on.filter(item => item.system!.level === "confirm");
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-advisory-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-advisory-title">{tr("Herstellermeldung")}</h2>
      <div className="infra-sheet-body">
        <p><Status kind={row.severity === "important" ? "bad" : "warn"}>{tr(grades[row.severity][2])}</Status></p>
        <p><strong>{row.title}</strong></p>
        {row.text && <p className="infra-text">{row.text}</p>}
        <ul className="infra-rows">
          <li className="infra-row"><div><strong>{tr("Passt zu deinem Bestand")}</strong>
            {on.map(item => <span key={item.system_id}><button type="button" className="infra-inline" onClick={() => { dialog.current?.close(); openSystem(item.system_id); }}>{item.system!.name}</button>: {tr("Version")} {item.version} ({tr("gelesen")} {when(item.at)})</span>)}</div></li>
          <li className="infra-row"><div><strong>{tr("Betroffen laut Hersteller")}</strong><span>{row.affects}</span></div></li>
          <li className="infra-row"><div><strong>{tr("Was hilft")}</strong><span>{row.fixed ? `${tr("Behoben ab Version")} ${row.fixed}.` : tr("Der Hersteller nennt noch keine behobene Version.")}</span></div></li>
          <li className="infra-row"><div><strong>{tr("Quelle")}</strong><span><a href={row.url} target="_blank" rel="noreferrer noopener">{row.source}</a> · {hostOf(row.url)} · {tr("gelesen")} {when(row.read)}</span></div></li>
        </ul>
        <p className="infra-sources">{tr("Lumen vergleicht die Herstellermeldung mit den Versionen, die es selbst an deinen Systemen gelesen hat. Sie ist nur Daten und startet nichts.")}
          {row.fixed && (changeable.length ? ` ${tr("„Aktualisierung vorbereiten“ lässt Lumen je System die Version neu lesen und einen Plan vorschlagen, der deine Erlaubnis braucht.")}`
            : ` ${tr("Kein System, zu dem sie passt, steht auf „mit Erlaubnis ändern“.")}`)}</p>
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
        <button type="button" data-need="change" className="secondary" disabled={busy} onClick={dismiss}>{tr("Betrifft mich nicht")}</button>
        {row.fixed && changeable.length > 0 && <button type="button" data-need="change" className="primary" disabled={busy || stopped || !canCreate} onClick={() => prepare(changeable.map(item => item.system!))}>{tr("Aktualisierung vorbereiten")} …</button>}</footer>
    </div>
  </dialog>;
}

/** A Störfall: what happened in order, the plans of its runs that wait for the yes, closing it and the report Lumen writes then. */
function IncidentView({ id, systems, busy, back, openSystem, decide, openNote, run, reload }: { id: string; systems: System[]; busy: boolean; back: () => void;
  openSystem: (id: string) => void; decide: (id: string) => void; openNote: (id: string) => void; run: (work: () => Promise<unknown>) => Promise<unknown>; reload: () => Promise<unknown> }) {
  const [row, setRow] = useState<IncidentFull | null>(null), [error, setError] = useState("");
  const load = async () => {
    try { setRow(await api<IncidentFull>("/infrastructure/incidents/" + id)); setError(""); } catch (e) { setError((e as Error).message); }
  };
  useEffect(() => { void load(); }, [id]);
  // While it is open or its report is being written, new entries arrive without a reload.
  const live = !!row && (row.state === "open" || !!row.report_state && !terminal(row.report_state));
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => { if (!document.hidden) void load(); }, 3000);
    return () => clearInterval(timer);
  }, [live, id]);
  const home = <button className="secondary" onClick={back}><ArrowLeft size={16}/>{tr("Heute")}</button>;
  if (!row) return <><p>{home}</p>{error ? <p className="error" role="alert">{error}</p> : <p role="status" className="muted">{tr("Lädt")} …</p>}</>;
  const marked = row.entries.filter(entry => entry.mark).pop();
  const [kind, word] = incidentStatus(row.state, marked ? marked.mark === "ok" : null);
  const waiting = row.proposals.filter(item => item.state === "pending");
  const writing = row.state === "closed" && !row.note_id && !!row.report_state && !terminal(row.report_state);
  const name = (system: string) => systems.find(item => item.id === system)?.name ?? row.systems.find(item => item.id === system)?.name ?? tr("System");
  return <article className="infra-incident" aria-labelledby="infra-incident-title">
      <div className="infra-bar infra-incident-head">{home}<h2 id="infra-incident-title">{tr("Störfall")}: {tr(row.title)}</h2><Status kind={kind}>{tr(word)}</Status></div>
      <p className="muted">{row.closed ? `${when(row.opened)} ${tr("bis")} ${clock(row.closed)}` : `${tr("seit")} ${when(row.opened)}`} · {tr("betroffen")}:{" "}
        {row.systems.map((item, index) => <span key={item.id}>{index > 0 && ", "}<button type="button" className="infra-inline" onClick={() => openSystem(item.id)}>{item.name}</button></span>)}
        {row.threshold && ` · ${tr("Schwelle")} „${row.threshold.metric}“ ${tr(row.threshold.above ? "über" : "unter")} ${number(row.threshold.value)} ${row.threshold.unit}${row.threshold.group ? ` · ${tr("Gruppe")} „${row.threshold.group}“` : ""}`.trimEnd()}
        {` · ${tr("Dringlichkeit")} ${tr(urgencyWord(row.urgency))}`}</p>
      <h3>{tr("Zeitleiste")}</h3>
      <ol className="infra-timeline">{row.entries.map((entry, index) => <li key={index}>
        <time dateTime={entry.at}>{clock(entry.at)}</time>
        <span className={"infra-entry" + (entry.mark ? " " + entry.mark : entry.kind === "changes" ? " changes" : "")}>{entry.mark && <span aria-hidden="true">{symbols[entry.mark]} </span>}{tr(entryWords[entry.kind])}</span>
        <span className="infra-text">{entrySaid(entry)}</span></li>)}
        {row.state === "open" && <li className="muted"><span/><span>…</span><span>{tr("Lumen führt die Zeitleiste, während es liest und handelt.")}</span></li>}</ol>
      {waiting.length > 0 && <><h3>{tr("Wartet auf deine Erlaubnis")}</h3><ul className="infra-rows">{waiting.map(item => <li key={item.id}><button className="infra-row" onClick={() => decide(item.id)}>
        <Status kind="warn">{tr("Deine Erlaubnis")}</Status><div><strong>{name(item.system_id)}</strong><code className="infra-cmd clamp">{item.line}</code></div><small>{tr("Ansehen")}</small></button></li>)}</ul></>}
      <div className="infra-bar infra-incident-foot"><p className="muted">{tr(row.state === "open" ? "Schließt du den Störfall, schreibt Lumen aus der Zeitleiste den Abschlussbericht und legt ihn als Notiz in Notes ab."
        : row.note_id ? `${tr("Geschlossen von")} ${row.closed_name}. ${tr("Der Abschlussbericht liegt als Notiz in Notes und lässt sich weitergeben.")}`
        : writing ? "Lumen schreibt den Abschlussbericht aus der Zeitleiste …" : "Lumen hat keinen Abschlussbericht abgelegt.")}</p>
        <div className="infra-tools">{row.note_id && <button data-need="owner" className="secondary" onClick={() => openNote(row.note_id!)}>{tr("Abschlussbericht öffnen")}</button>}
          {row.state === "open" && <button data-need="change" className="primary" disabled={busy} onClick={() => void run(async () => { await api(`/infrastructure/incidents/${id}/close`, {}); await load(); await reload(); })}>{tr("Störfall schließen")}</button>}</div></div>
      <InChat closed kind="incident" id={id} title={tr(row.title)}/>
      {error && <p className="error" role="alert">{error}</p>}
    </article>;
}

/** The Störfälle of one system and the key it sends its events with. A key is shown once, when it is made. */
function SystemIncidents({ system, rows, input, busy, run, reload, open }: { system: System; rows: Incident[]; input?: EventInput; busy: boolean;
  run: (work: () => Promise<unknown>) => Promise<unknown>; reload: () => Promise<unknown>; open: (id: string) => void }) {
  const [made, setMade] = useState<{ url: string; token: string } | null>(null);
  return <section aria-labelledby={"infra-incidents-" + system.id}><div className="infra-bar"><h2 id={"infra-incidents-" + system.id}>{tr("Störfälle")}</h2></div>
    {rows.length ? <ul className="infra-rows">{rows.slice(0, 5).map(row => { const [kind, word] = incidentStatus(row.state, row.settled);
      return <li key={row.id}><button className="infra-row" onClick={() => open(row.id)}><Status kind={kind}>{tr(word)}</Status>
        <div><strong>{tr(row.title)}</strong><small>{row.closed ? `${when(row.opened)} – ${clock(row.closed)}` : `${tr("seit")} ${when(row.opened)}`}</small></div><small>{tr("Ansehen")}</small></button></li>; })}</ul>
      : <p className="muted">{tr("Noch kein Störfall. Lumen eröffnet einen, wenn ein Wert eine Schwelle mit „Störfall eröffnen“ überschreitet oder dieses System ein Ereignis sendet.")}</p>}
    <details className="infra-more"><summary>{tr("Ereignisse")} <small>{tr(input ? "Schlüssel angelegt" : "kein Schlüssel")}</small></summary>
      <p className="muted infra-lead">{tr("Mit einem Schlüssel darf dieses System Alarme und Log-Zeilen an Lumen senden. Ein Ereignis ist für Lumen nur Daten: Es kann einen Störfall eröffnen, aber nichts erlauben.")}</p>
      {input && <p className="muted infra-meta">{tr("Angelegt")} {when(input.created)} · {input.last_at ? `${tr("zuletzt")} ${when(input.last_at)}: ${input.last_event || tr("Ereignis")}` : tr("noch kein Ereignis")}</p>}
      {made && <div className="infra-notice" role="status"><span><strong>{tr("Nur jetzt sichtbar.")}</strong> {tr("Das System sendet per POST an")} <code className="infra-cmd">{made.url}</code>
        {tr("mit der Kopfzeile")} <code className="infra-cmd">Authorization: Bearer {made.token}</code></span></div>}
      <div className="infra-bar"><button data-need="manage" className="secondary" disabled={busy} onClick={() => void run(async () => {
        setMade(await api<{ url: string; token: string }>(`/infrastructure/systems/${system.id}/event-key`, {})); await reload(); })}>{tr(input ? "Neuen Schlüssel anlegen" : "Schlüssel anlegen")}</button>
        {input && <button data-need="manage" className="secondary" disabled={busy} onClick={() => void run(async () => { await api(`/infrastructure/systems/${system.id}/event-key`, undefined, "DELETE"); setMade(null); await reload(); })}>{tr("Schlüssel entziehen")}</button>}</div>
    </details></section>;
}

export function Infrastructure({ canCreate, openNote, jump, onDirty }: { canCreate: boolean; openNote: (id: string) => void; jump?: { kind: string; id: string; task?: string }; onDirty?: (value: boolean) => void }) {
  const [state, setState] = useState<State | null>(null), [tab, setTab] = useState<Tab>("today"), [error, setError] = useState(""),
    [task, setTask] = useState<Task | null>(null), [asked, setAsked] = useState(""), [prompt, setPrompt] = useState(""), [busy, setBusy] = useState(false),
    [adding, setAdding] = useState(false), [side, setSide] = useState(false),
    [opened, setOpened] = useState(""), [area, setArea] = useState<Area | "">(""), [viewing, setViewing] = useState(""), [drafting, setDrafting] = useState<string[] | null>(null), [deciding, setDeciding] = useState(""),
    // The page of the inventory: a system (`opened`), its settings (`pane`) or a part beneath it (`part`); `aspect` is the chosen state.
    [part, setPart] = useState(""), [pane, setPane] = useState<Pane | "">(""), [aspect, setAspect] = useState<Aspect | "">(""), [said, setSaid] = useState(""),
    [acting, setActing] = useState<{ things: Thing[]; action: Action } | null>(null), [deploying, setDeploying] = useState(false),
    // The group the inventory shows; empty for all systems. The Störfall shown under „Heute“.
    [group, setGroup] = useState(""), [incident, setIncident] = useState(""),
    // The Soll and the Herstellermeldung shown in their dialogs.
    [soll, setSoll] = useState(""), [notice, setNotice] = useState(""), [wish, setWish] = useState(""),
    // The task whose Dauerfreigabe is shown or given.
    [standingFor, setStandingFor] = useState(""),
    // A system to enter at this Außenposten.
    [entering, setEntering] = useState<Outpost | null>(null);
  // Whether the shown task is her own question. A button's run of a shared Bestand belongs to its owner and is read through the app.
  const [mine, setMine] = useState(false);
  const alive = useRef(true), view = useRef<HTMLElement>(null), question = useRef<HTMLTextAreaElement>(null);
  // The Bestand comes from the address when the app opens (before its first load below); leaving the app returns to one's own.
  useEffect(() => { owner = (jump?.kind === "incident" ? jump.task : undefined) ?? new URLSearchParams(location.search).get("owner") ?? ""; return () => { owner = ""; }; }, []);
  const load = async () => {
    try { const next = await api<State>("/infrastructure"); if (alive.current) { setState(next); setError(""); } return next; }
    catch (e) { if (alive.current) setError((e as Error).message); }
  };
  useEffect(() => {
    alive.current = true;
    // A run she started here that is still going continues in the Lumen column.
    void load().then(async next => {
      if (!next?.last_run || terminal(next.last_run.state)) return;
      try { const running = await api<Task>("/tasks/" + next.last_run.task_id); if (alive.current) { setTask(running); setAsked(tr("Laufender Auftrag")); } } catch { /* shown by its state */ }
    });
    return () => { alive.current = false; };
  }, []);
  const active = !!task && !terminal(task.state);
  // Only a run of her own is hers to decide; „System hinzufügen“ follows its own run itself.
  const hers = !!task && (mine || !owner);
  useWoken(hers && !adding ? task : null, setTask);
  useEffect(() => {
    if (!task || !active) return;
    const controller = new AbortController(); let fetching = false;
    const timer = setInterval(async () => {
      if (fetching || document.hidden) return;
      fetching = true;
      try { const next = await (mine ? request : api)<Task>("/tasks/" + task.id, undefined, undefined, controller.signal); if (!controller.signal.aborted) setTask(next); }
      catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    }, 1500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [task?.id, active]);
  // A card in Chat & Meet leads to its system or Störfall, once the Bestand is there.
  const jumped = useRef("");
  useEffect(() => {
    if (!state || !jump || jumped.current === jump.id + (jump.task ?? "")) return;
    jumped.current = jump.id + (jump.task ?? "");
    if (jump.kind === "system") { openSystem(jump.id); if (jump.task) setViewing(`${jump.id}/${jump.task}`); }
    else if (jump.kind === "incident") openIncident(jump.id);
  }, [jump, state]);
  useEffect(() => {
    if (!state) return;
    const url = new URL(location.href);
    const plan = url.searchParams.get("plan");
    if (!plan) return;
    url.searchParams.delete("plan");
    history.replaceState(history.state, "", url);
    if (state.proposals.some(row => row.id === plan && row.state === "pending")) setDeciding(plan);
    else setSaid(tr("Dieser Plan ist nicht mehr offen."));
  }, [state]);
  // A short word on what was just saved goes away by itself.
  useEffect(() => { if (!said) return; const timer = setTimeout(() => setSaid(""), 5000); return () => clearTimeout(timer); }, [said]);
  // What a finished run recorded becomes visible.
  useEffect(() => { if (task && terminal(task.state)) void load(); }, [task?.id, task?.state]);
  // While Lumen works or a change runs, proposals and their outcome arrive without a reload.
  const executing = !!state?.proposals.some(row => row.state === "executing");
  useEffect(() => {
    if (!active && !executing) return;
    const timer = setInterval(() => { if (!document.hidden) void load(); }, executing ? 1500 : 3000);
    return () => clearInterval(timer);
  }, [active, executing]);
  async function run(fn: () => Promise<unknown>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await fn(); } catch (e) { if (alive.current) setError((e as Error).message); } finally { if (alive.current) setBusy(false); }
  }
  // A task of the app shows in the Lumen column under the name of what was asked.
  const follow = (next: Task, title: string, own = false) => {
    if (!alive.current) return;
    setTask(next); setMine(own); setPrompt(""); setSide(true); setAsked(title);
    void load();
  };
  // A button whose text the server holds: its name, the systems it is about, a finding, a Herstellermeldung or a Wunsch
  // and what the person typed for it, if anything.
  const ordered = async (name: string, on: { id: string }[], title: string, finding?: string, said = "", note?: string, proposal?: string) =>
    follow(await api<Task>("/infrastructure/tasks", { order: name, systems: on.map(row => row.id), finding, note, proposal, ...(said.trim() ? { prompt: said.trim() } : {}), idempotency_key: crypto.randomUUID() }), title);
  const order = (...args: Parameters<typeof ordered>) => run(() => ordered(...args));
  // Checking and getting to know are button texts too.
  const stateCheck = (title = "") => title ? `${tr("Zustandsprüfung")}: ${title}` : tr("Zustandsprüfung");
  const checkOne = (on: System) => order("system-pruefen", [on], stateCheck(on.name));
  // Lumen drafts a task for the chosen systems: a ready-made one (`template`) or one the person names; with a plan that ran
  // (`proposal`), its lines become the task.
  const draftTask = (purpose: string, on: System[], template = "", proposal?: string) => order(template ? "entwerfen-" + template : "aufgabe-entwerfen", on,
    `${tr("Entwirf eine Aufgabe")}: ${purpose.trim()}`, undefined, template ? "" : purpose, undefined, proposal);
  // A question is the person's own ordinary task (`POST /api/tasks`, never with `?owner=`), typed on in the shown
  // conversation where that is hers. A new conversation says where it comes from, so that Lumen loads the instructions
  // of this app and, in a shared Bestand, reads it there.
  const start = (text: string) => run(async () => {
    const parent = task && terminal(task.state) && (mine || !owner) ? task.id : undefined;
    const from = parent ? "" : "\n\n" + (owner
      ? tr("(Frage aus der Infrastruktur-App, geteilter Bestand {0}. Lade zuerst die Anleitung lumen-infrastructure.)").replace("{0}", () => owner)
      : tr("(Frage aus der Infrastruktur-App. Lade zuerst die Anleitung lumen-infrastructure.)"));
    follow(await request<Task>("/tasks", { kind: "assistant", prompt: text.trim() + from, idempotency_key: crypto.randomUUID(), parent_id: parent }), text.trim(), true);
  });
  // A task on a rhythm is an ordinary routine. Its text names the task's note by its identifier and never by its title:
  // what a routine says counts as the person's own words. Time, pause and removal are under Routines.
  const routine = async (name: string, note: string, on: System[], every: keyof typeof rhythms) => {
    let made = false;
    await run(async () => {
      const prompt = tr("Lade zuerst die Anleitung lumen-infrastructure. Führe dann die freigegebene Aufgabe (Notiz {0}) nur auf {1} aus, auf keinem anderen System, so wie die Anleitung unter „Running an approved task“ es beschreibt.")
        .replace("{0}", () => note).replace("{1}", () => on.map(row => tr("„{0}“").replace("{0}", () => row.name)).join(", "));
      const row = await api<{ id: string; revision: number }>("/routines", { name: name.slice(0, 100), prompt, trigger: "schedule", cron: rhythms[every][2], timezone: accountZone() });
      await api(`/routines/${row.id}`, { enabled: true, revision: row.revision }, "PATCH");
      made = true;
    });
    return made;
  };
  const top = () => { if (view.current) view.current.scrollTop = 0; };
  const go = (next: Tab) => { setTab(next); setOpened(""); setPane(""); setPart(""); setAspect(""); setIncident(""); top(); };
  const openIncident = (id: string) => { go("today"); setIncident(id); };
  // A system, its settings or a part, always on the page of the inventory.
  const openSystem = (id: string, state: Aspect | "" = "") => { setTab("inventory"); setPart(""); setPane(""); setOpened(id); setAspect(state); top(); };
  const openPart = (id: string, state: Aspect | "" = "") => id.startsWith("system:") ? openSystem(id.slice(7), state)
    : (setTab("inventory"), setOpened(""), setPane(""), setPart(id), setAspect(state), top());
  const openPane = (id: string, next: Pane) => { setTab("inventory"); setPart(""); setOpened(id); setPane(next); top(); };
  // Another Bestand, or one's own again (`""`): the page starts over there.
  const openBestand = (id: string) => {
    const url = new URL(location.href);
    if (id) url.searchParams.set("owner", id); else url.searchParams.delete("owner");
    history.replaceState(history.state, "", url);
    owner = id; setState(null); setTask(null); setMine(false); setAsked(""); setSide(false); setDeciding(""); setViewing(""); go("today"); void load();
  };
  if (!state) return <div className="infra"><header className="infra-head"><h1 tabIndex={-1}>{tr("Infrastruktur")}</h1></header>
    {error ? <p className="error" role="alert">{error}</p> : <p role="status" className="muted">{tr("Lädt")} …</p>}</div>;

  const { systems, findings, objects, last_run: last } = state;
  const checked = !!state.checked;
  const system = (id: string | null) => systems.find(row => row.id === id);
  // What stands in the way of reaching a system, in a few words; nothing when Lumen reaches it.
  const blocked = (row: System) => row.via === "mcp" ? row.connection?.usable ? "" : tr("Verbindung nicht nutzbar")
    : row.old ? tr("Neu einrichten") : row.locked ? tr("Zugang gesperrt")
    : row.via === "api" && !row.service?.usable ? tr(row.service ? "Dienstzugang nicht für Aufträge freigegeben" : "Dienstzugang fehlt") : "";
  // The components of the environment: the entered systems themselves and the parts Lumen read through them.
  const own: Thing[] = systems.map(row => ({ id: "system:" + row.id, system_id: row.id, area: systemArea[row.kind] ?? "compute", kind: tr(kinds[row.kind] ?? row.kind), name: row.name,
    site: row.location, detail: "", states: filled(row.states), seen: "", access: blocked(row), operation: row.operation, actions: row.actions }));
  const parts = [...objects, ...own];
  // Every group a system stands in, each once.
  const groups = [...new Map(systems.flatMap(row => row.groups).map(name => [name.toLowerCase(), name])).values()].sort((a, b) => a.localeCompare(b));
  // An area counts its systems; the services they provide are listed beside them.
  const units = parts.filter(row => row.role !== "service");
  const count = (id: Area) => units.filter(row => row.area === id).length;
  // What ends when, the nearest first: parts and records that carry a day.
  const deadlines: Deadline[] = [...objects.filter(row => row.due).map(row => ({ due: row.due!, what: row.kind, name: row.name, system_id: row.system_id, note: row.detail, thing: row.id })),
    ...findings.filter(row => row.due).map(row => ({ due: row.due!, what: tr(row.kind === "finding" ? "Befund" : "Eingelesen"), name: row.title, system_id: row.system_id, note: "" })),
    // A Messwert that reads a date (the end of a certificate) ends on the day its days left reach.
    ...state.metrics.filter(row => row.pick.read === "until" && typeof row.last?.value === "number")
      .map(row => ({ due: calendarDay(new Date(Date.parse(row.last!.at) + row.last!.value! * 86400e3)), what: tr("Messwert"), name: row.name, system_id: row.system_id, note: "", thing: "system:" + row.system_id }))]
    .sort((a, b) => a.due.localeCompare(b.due));
  const soon = deadlines.filter(row => days(row.due) <= 60);
  const dueIn = (due: string) => { const left = days(due);
    return <Status kind={left < 0 ? "bad" : left <= 30 ? "warn" : "info"}>{left < 0 ? `${tr("seit")} ${-left} ${tr("Tagen abgelaufen")}` : left === 0 ? tr("heute") : `${tr("in")} ${left} ${tr("Tagen")}`}</Status>; };
  const waitingFor = state.proposals.filter(row => row.state === "pending");
  // The systems of one plan for several of them: the pending plans of its series with the same lines, in their order.
  const together = (row: Proposal) => row.series ? waitingFor.filter(item => item.series === row.series && shape(item) === shape(row)).reverse() : [row];
  // „Braucht dich“ names such a plan once.
  const waitingOnce = waitingFor.filter(row => together(row)[0].id === row.id);
  const proposalRow = (row: Proposal) => { const on = together(row);
    return <li key={row.id}><button className="infra-row" onClick={() => setDeciding(row.id)}>
    <Status kind="warn">{tr("Deine Erlaubnis")}</Status>
    <div><strong>{on.length > 1 ? `${on.length} ${tr("Systeme")} (${on.map(item => system(item.system_id)?.name).join(", ")})` : system(row.system_id)?.name}: {planName(row)}</strong><code className="infra-cmd clamp">{row.line}</code><small>{madeAt(row)}</small></div>
    <small>{tr("Ansehen")}</small></button></li>; };
  const awaited = (rows: Proposal[]) => rows.length > 0 && <><h2>{tr("Wartet auf deine Erlaubnis")}</h2><ul className="infra-rows">{rows.map(proposalRow)}</ul></>;
  // Findings, the ones that need the owner most first.
  const found = findings.filter(row => row.kind === "finding").sort((a, b) => rank.indexOf(b.severity as Grade) - rank.indexOf(a.severity as Grade));
  const read = [...new Map(findings.flatMap(row => row.sources).sort((a, b) => a.read.localeCompare(b.read)).map(row => [row.url, row])).values()].reverse();
  const aspectWord = (row: Finding) => aspects.find(([id]) => id === row.aspect)?.[1] ?? "";
  const finding = (row: Finding) => <li key={row.id} className="infra-row">
    {row.kind === "finding" && row.severity !== "info" && <Mark grade={row.severity}/>}
    <div><strong>{findingSaid(row, row.title)}</strong>{row.text && <p className="infra-text">{findingSaid(row, row.text)}</p>}
      <small>{[system(row.system_id)?.name, tr(aspectWord(row)), when(row.created)].filter(Boolean).join(" · ")}</small><Sources rows={row.sources}/></div></li>;
  // What needs the owner: a yes Lumen waits for, what a check found, and guides that wait for approval.
  const urgent = found.filter(row => row.severity === "notice" || row.severity === "important");
  // A task is one note: the systems it has a section for are one task that runs on each of them.
  const guided = systems.filter(row => row.via !== "mcp");
  const jobs = [...guided.flatMap(row => guidesOf(row).map(note => [row, note] as const))
    .reduce((all, pair) => all.set(pair[1].id, [...(all.get(pair[1].id) ?? []), pair]), new Map<string, (readonly [System, Note])[]>()).values()]
    .map(rows => [rows[0][1].name!, rows] as const).sort(([a], [b]) => a.localeCompare(b, locale()));
  // Tasks that wait for the owner's approval, by name, each with the systems it waits on.
  const unapproved = jobs.map(([name, rows]) => [name, rows.filter(([on, note]) => awaiting(on).includes(note))] as const).filter(([, rows]) => rows.length > 0);
  // Messwerte beyond their Schwelle, and the Schwellen Lumen proposed (one row per proposal, also for a group).
  // A breach within a Störfall is named by the Störfall.
  const breached = state.metrics.filter(row => row.breach && !row.breach.incident), suggested = state.metrics.filter((row, index, all) => row.proposed && all.findIndex(other => other.proposed?.id === row.proposed!.id) === index);
  const openIncidents = state.incidents.filter(row => row.state === "open");
  const incidentRow = (row: Incident) => { const [kind, word] = incidentStatus(row.state, row.settled);
    return <li key={row.id}><button className="infra-row" onClick={() => openIncident(row.id)}>
      <Status kind={kind}>{tr(row.state === "open" ? "Störfall" : word)}</Status>
      <div><strong>{tr(row.title)}</strong>
        <small>{[row.state === "open" ? tr(word) : "", row.closed ? `${when(row.opened)} – ${clock(row.closed)}` : `${tr("seit")} ${when(row.opened)}`, row.systems.map(id => system(id)?.name).filter(Boolean).join(", ")].filter(Boolean).join(" · ")}</small>
        {row.state === "open" && row.last && <p className="infra-text clamp">{tr(entryWords[row.last.kind])}: {entrySaid(row.last)}</p>}</div><small>{tr("Ansehen")}</small></button></li>; };
  // Herstellermeldungen that fit a system and were not set aside, and the Soll Lumen proposed.
  const notices = state.advisories.filter(row => !row.dismissed && row.systems.length > 0), proposedSoll = state.desired.filter(row => row.state === "proposed");
  const openWishes = state.wishes.filter(row => row.state === "open");
  // A Dauerfreigabe that rests after a run that did not end well: only the person takes it up again.
  const resting = state.standing.filter(row => row.state === "resting");
  const needing = openIncidents.length + resting.length + waitingOnce.length + urgent.length + unapproved.length + breached.length + suggested.length + notices.length + proposedSoll.length + openWishes.length;
  const tabs: [Tab, string, number][] = [["today", "Heute", needing], ["inventory", "Bestand", units.length], ["jobs", "Aufgaben", jobs.length], ["history", "Verlauf", 0], ["guard", "Regeln", 0]];


  let content: ReactNode;
  // Without the section the page is one's own Bestand.
  const bestand: Bestand = state.bestand ?? { owner: { id: "", name: "" }, me: "", own: true, role: "owner", people: [], shared: [] };
  ownerName = bestand.owner.name;
  // On one's own page, the Bestände others share with one, to open.
  const shared = bestand.own && bestand.shared.length > 0 && <p className="infra-shared">{tr("Mit dir geteilt")}: {bestand.shared.map((row, index) => <span key={row.owner_id}>{index > 0 && ", "}
    <button className="infra-inline" onClick={() => openBestand(row.owner_id)}>{tr("Bestand von")} {row.name}</button> <small>({tr(roles[row.role])})</small></span>)}</p>;
  if (tab === "today") content = !systems.length
    ? <div className="infra-empty">{shared}<h2>{tr("Noch kein System eingetragen")}</h2>
      <p className="muted">{tr("Trage ein System ein, das Lumen über SSH, seine Web-Schnittstelle oder eine deiner Remote-MCP-Verbindungen erreicht. Lumen liest dann ein, was es dort gibt, und ändert nichts.")}</p>
      <button data-need="owner" className="primary" onClick={() => { go("inventory"); setAdding(true); }}><Plus size={16}/>{tr("System hinzufügen")}</button></div>
    : incident ? <IncidentView key={incident} id={incident} systems={systems} busy={busy} back={() => setIncident("")} openSystem={openSystem} decide={setDeciding}
      openNote={openNote} run={run} reload={load}/>
    : <>
      <h2>{tr("Braucht dich")}</h2>
      {needing ? <ul className="infra-rows">
        {openIncidents.map(incidentRow)}
        {resting.map(row => <li key={row.id}><button className="infra-row" onClick={() => setStandingFor(row.guide)}>
          <Status kind="bad">{tr("Allein gelaufen")}</Status>
          <div><strong>„{row.guide}“: {tr("angehalten, die Dauerfreigabe ruht")}</strong>
            <small>{when(row.resting!)} · {tr("Nachprüfung fehlgeschlagen, Rückweg gegangen")}</small><p className="infra-text clamp">{tr(row.resting_detail)}</p></div><small>{tr("Ansehen")}</small></button></li>)}
        {waitingOnce.map(proposalRow)}
        {breached.map(row => <li key={row.id}><button className="infra-row" onClick={() => openSystem(row.system_id)}>
          <Status kind={row.breach!.urgency === "notice" ? "warn" : "bad"}>{tr(urgencyWord(row.breach!.urgency))}</Status>
          <div><strong>{row.name} {tr(row.breach!.under ? "wieder innerhalb der Schwelle" : row.breach!.value === null ? "ohne Wert" : row.breach!.above ? "über der Schwelle" : "unter der Schwelle")}</strong>
            <small>{[system(row.system_id)?.name, row.last?.value === null || row.last?.value === undefined ? "" : `${number(row.last.value)} ${row.unit}`, `${tr("seit")} ${when(row.breach!.under ?? row.breach!.since)}`].filter(Boolean).join(" · ")}</small></div><small>{tr("Ansehen")}</small></button></li>)}
        {suggested.map(row => <li key={row.proposed!.id}><button className="infra-row" onClick={() => openSystem(row.system_id)}>
          <Status kind="info">{tr("Schwelle")}</Status>
          <div><strong>{tr("Lumen schlägt eine Schwelle vor")}: {row.name} {limitSaid(row.proposed!, row.unit)}</strong>
            <small>{row.proposed!.group ? `${tr("Gruppe")} „${row.proposed!.group}“` : system(row.system_id)?.name}</small><p className="infra-text clamp">{row.proposed!.reason}</p></div><small>{tr("Ansehen")}</small></button></li>)}
        {notices.map(row => <li key={row.id}><button className="infra-row" onClick={() => setNotice(row.id)}>
          <Status kind={row.severity === "important" ? "bad" : "warn"}>{tr("Herstellermeldung")}</Status>
          <div><strong>{row.title}</strong><small>{[row.systems.map(item => system(item.system_id)?.name).filter(Boolean).join(", "), row.fixed ? `${tr("behoben ab Version")} ${row.fixed}` : tr("noch ohne behobene Version")].join(" · ")}</small></div><small>{tr("Ansehen")}</small></button></li>)}
        {proposedSoll.map(row => <li key={row.id}><button className="infra-row" onClick={() => setSoll(row.id)}>
          <Status kind="info">{tr("Soll")}</Status>
          <div><strong>{tr("Lumen schlägt ein Soll vor")}: {row.name}</strong><small>{[sollScope(row), row.points.length === 1 ? tr("1 Punkt") : `${row.points.length} ${tr("Punkte")}`, row.systems.length === 1 ? tr("gilt für 1 System") : `${tr("gilt für")} ${row.systems.length} ${tr("Systeme")}`].join(" · ")}</small>
            {row.reason && <p className="infra-text clamp">{row.reason}</p>}</div><small>{tr("Ansehen")}</small></button></li>)}
        {urgent.map(row => <li key={row.id}><button className="infra-row" onClick={() => { if (row.object_id) openPart(row.object_id, row.aspect ?? ""); else if (row.system_id) openSystem(row.system_id, row.aspect ?? ""); else { setArea(row.area); go("inventory"); } }}>
          {row.desired ? <Status kind={row.severity === "important" ? "bad" : "warn"}>{tr(istTag(row.desired))}</Status> : <Mark grade={row.severity as Grade}/>}
          <div><strong>{findingSaid(row, row.title)}</strong><small>{[system(row.system_id)?.name, tr(aspectWord(row)), row.desired?.changed_by === "other" && row.desired.before_at ? `${tr("geändert seit")} ${when(row.desired.before_at)}, ${tr("nicht von Lumen")}` : ""].filter(Boolean).join(" · ")}</small><p className="infra-text clamp">{findingSaid(row, row.text)}</p></div><small>{tr("Ansehen")}</small></button></li>)}
        {unapproved.map(([name, rows]) => <li key={rows[0][1].id}><button className="infra-row" onClick={() => rows.length === 1 ? setViewing(`${rows[0][0].id}/${rows[0][1].id}`) : go("jobs")}>
          <Status kind="warn">{tr("Freigabe")}</Status>
          <div><strong>{tr("Aufgabe „{name}“ wartet auf deine Freigabe.").replace("{name}", () => name)}</strong><small>{rows.map(([on]) => on.name).join(", ")}</small></div><small>{tr("Ansehen")}</small></button></li>)}
      </ul> : <p className="muted">{tr(checked ? "Nichts. Die letzte Prüfung hat keinen Befund festgehalten." : "Noch keine Prüfung. „Jetzt prüfen“ liest deine Systeme ein.")}</p>}
      <h2>{tr("Wünsche")}</h2>
      {openWishes.length ? <ul className="infra-rows">{openWishes.map(row => <li key={row.id}><button className="infra-row" onClick={() => setWish(row.id)}>
        {doubtful(row) ? <Status kind="bad">{tr(row.checked.sender === "lookalike" ? "Ähnlicher Absender" : "Absender unbekannt")}</Status>
          : unsure(row) ? <Status kind="warn">{tr(unsure(row))}</Status> : <Status kind="info">{tr("Wunsch")}</Status>}
        <div><strong>{asker(row) && asker(row) + ": "}{row.what}</strong><small>{tr(row.via === "mail" ? "Inbox" : "Gespräch")} · {when(row.asked)} · „{row.quote.length > 70 ? row.quote.slice(0, 70) + "…" : row.quote}“</small></div>
        <small>{tr("Ansehen")}</small></button></li>)}</ul>
        : <p className="muted">{tr("Keine offenen Wünsche. Bitten aus Mails und Gesprächen landen hier.")}</p>}
      <h2>{tr("Steht an")}</h2>
      {soon.length ? <ul className="infra-rows">
        {soon.map((row, index) => { const target = row.thing ?? (row.system_id ? "system:" + row.system_id : ""), inner = <>{dueIn(row.due)}
          <div><strong>{row.name}</strong><small>{[row.what, system(row.system_id)?.name, row.note].filter(Boolean).join(" · ")}</small></div></>;
          return <li key={index}>{target ? <button className="infra-row" onClick={() => openPart(target)}>{inner}<small>{tr("Ansehen")}</small></button> : <div className="infra-row">{inner}</div>}</li>; })}
      </ul> : <p className="muted">{tr("In den nächsten 60 Tagen läuft nichts ab.")}</p>}
      {systems.filter(row => row.level === "confirm").length > 1 && <div className="infra-bar"><p className="muted">{tr("Lumen prüft bei allen Systemen auf „mit Erlaubnis ändern“, was ansteht, und schlägt je System einen Plan vor. Jeder Plan braucht deine Erlaubnis.")}</p>
        <button data-need="change" className="secondary" disabled={busy || active || !canCreate} onClick={() => void order("alle-patchen", systems.filter(row => row.level === "confirm"), tr("Patche alle Systeme, nacheinander"))}>{tr("Alle Systeme patchen · nacheinander")}</button></div>}
      {deadlines.length > soon.length && <details className="infra-more"><summary>{tr("Alle Fristen")} <small>{deadlines.length}</small></summary>
        <table className="infra-table wide"><thead><tr><th>{tr("Frist")}</th><th>{tr("Am")}</th><th>{tr("Was")}</th><th>{tr("Betrifft")}</th><th>{tr("System")}</th><th>{tr("Hinweis")}</th></tr></thead>
          <tbody>{deadlines.map((row, index) => <tr key={index} className={row.thing ? "infra-click" : undefined} onClick={row.thing ? () => openPart(row.thing!) : undefined}>
            <td>{dueIn(row.due)}</td><td>{new Date(row.due + "T00:00:00").toLocaleDateString(locale(), { dateStyle: "medium" })}</td><td>{row.what}</td>
            <th scope="row">{row.thing ? <button className="infra-name">{row.name}</button> : row.name}</th><td>{system(row.system_id)?.name ?? ""}</td><td>{row.note}</td></tr>)}</tbody></table></details>}
      <h2>{tr("Bereiche")}</h2>
      <div className="infra-strip">{areas.map(([id, label]) => {
        // An area is as good as the most urgent state of its components; unknown alone raises nothing.
        const things = parts.filter(row => row.area === id), held = things.flatMap(row => aspects.map(([aspect]) => row.states[aspect].grade));
        const mark: Grade = held.includes("important") ? "important" : held.includes("notice") ? "notice" : held.includes("ok") ? "ok" : "unknown";
        return <button key={id} onClick={() => { setArea(id); go("inventory"); }}><Mark grade={mark} word={false}/>{tr(label)} <small>{things.length}</small></button>;
      })}</div></>;
  else if (tab === "inventory") {
    const shown = systems.find(row => row.id === opened), thing = objects.find(row => row.id === part);
    // Fixing a finding: a plan Lumen proposed for it waits right there, or Lumen is asked for one.
    const fixable = (on: System) => on.level === "confirm" && !on.locked && !on.old && on.via !== "mcp" && !state.stopped;
    const fix = (on: System) => (row: Finding) => {
      if (row.severity !== "notice" && row.severity !== "important") return null;
      const waiting = waitingFor.find(item => item.finding_id === row.id);
      if (waiting) return <button className="secondary" onClick={() => setDeciding(waiting.id)}>{tr("Plan ansehen")} …</button>;
      return <button data-need="change" className="secondary" disabled={!fixable(on) || busy || active || !canCreate} onClick={() => void order("befund-beheben", [on], `${tr("Behebe den Befund")}: ${row.title}`, row.id)}>{tr("Beheben")} …</button>;
    };
    // Why nothing can be changed here, and where to change that.
    const why = (on: System, rows: Finding[]) => !fixable(on) && on.via !== "mcp" && !on.old && rows.some(row => row.severity === "notice" || row.severity === "important") &&
      <p className="muted infra-why">{tr(state.stopped ? "Not-Aus ist an." : on.locked ? "Der Zugang ist gesperrt." : "Das System steht auf „nur lesen“.")} {tr("Ändern kann Lumen hier gerade nichts.")}
        {!state.stopped && <> <button data-need="manage" className="infra-inline" onClick={() => openPane(on.id, on.locked ? "access" : "may")}>{tr("In den Einstellungen ändern")}</button></>}</p>;
    if (shown && pane) content = <SystemSettings key={shown.id} mine={bestand.own} system={shown} pane={pane} choose={setPane} log={state.log} busy={busy} canLearn={!(busy || active || !canCreate)} services={state.services}
      back={() => setPane("")} home={() => { setPane(""); setOpened(""); }}
      learn={text => void order("system-kennenlernen", [shown], `${tr("Lerne das System kennen")}: ${shown.name}`, undefined, text)} reload={load} said={setSaid}
      removed={() => { setOpened(""); setPane(""); void load(); }} routine={(every, note) => routine(check, note, [shown], every)}/>;
    else if (shown) {
      const held = filled(shown.states), chosen = aspect || worst(held), guides = guidesOf(shown), guided = shown.via !== "mcp", stopped = blocked(shown);
      const waiting = awaiting(shown);
      // The Soll that holds for it with the Ist of each point, and the Herstellermeldungen that fit it.
      const sollOf = state.desired.filter(row => row.systems.includes(shown.id)), ists = state.desired_results.filter(row => row.system_id === shown.id),
        fitsHere = state.advisories.filter(row => row.systems.some(item => item.system_id === shown.id));
      const own = found.filter(row => row.system_id === shown.id && !row.object_id), loose = own.filter(row => !row.aspect);
      const beneath = objects.filter(row => row.system_id === shown.id), units = beneath.filter(row => row.role !== "service"), stores = beneath.filter(row => row.role === "service");
      const changes = state.proposals.filter(row => row.system_id === shown.id && row.state !== "pending" && !onlyReads(row)).slice(0, 5);
      const at = aspects.map(([id]) => held[id].at).filter(Boolean).sort().pop();
      // The system itself as the inventory lists it: whether it runs and what it can do itself.
      const itself = parts.find(row => row.id === "system:" + shown.id)!, mine = shown.level === "confirm" && !stopped && !state.stopped ? fitting(itself) : [];
      content = <div className="infra-page">
        <div><nav className="infra-crumb" aria-label={tr("Pfad")}><button className="infra-inline" onClick={() => setOpened("")}>{tr("Bestand")}</button><span aria-hidden="true">›</span><span>{shown.name}</span></nav>
          <div className="infra-headline"><div><h2 className="infra-title">{shown.name}</h2>
            <p className="muted">{[tr(kinds[shown.kind] ?? shown.kind), shown.location, shown.product,
              shown.outpost_id && `${tr("erreicht über den Außenposten")} „${(state.outposts ?? []).find(row => row.id === shown.outpost_id)?.name ?? ""}“`].filter(Boolean).join(" · ")} <Operation thing={itself}/></p>
            {shown.groups.length > 0 && <p className="infra-links infra-meta"><span className="muted">{tr(shown.groups.length === 1 ? "Gruppe" : "Gruppen")}:</span>
              {shown.groups.map(name => <button key={name} type="button" className="infra-inline" onClick={() => { go("inventory"); setArea(""); setGroup(name); }}>{name}</button>)}</p>}
            {shown.reader && <p className="muted infra-meta">{tr(shown.reader.way === "ssh" ? "Lesezugang: Lumen liest dieses System ohne einzelne Freigabe. Was das Konto darüber hinaus ändern kann, begrenzt nur das Konto selbst."
              : "Lesezugang: Lumen liest dieses System ohne einzelne Freigabe und sendet darüber nur GET und HEAD.")}</p>}</div>
            <div className="infra-tools"><span className="muted infra-meta">{at ? `${tr("Geprüft")} ${when(at)}` : tr("Noch nicht geprüft")}</span>
              {mine.map(action => <button data-need="change" key={action} className="secondary" onClick={() => setActing({ things: [itself], action })}>{tr(actionWords[action])}</button>)}
              <button data-need="change" className="secondary" disabled={busy || active || shown.locked || shown.old || !canCreate} onClick={() => void checkOne(shown)}>{tr("Jetzt prüfen")}</button>
              <button data-need="manage" className="secondary" onClick={() => setPane("access")}>{tr("Einstellungen")}</button></div></div></div>
        <InChat closed key={shown.id} kind="system" id={shown.id} title={shown.name}/>
        {shown.old ? <div className="infra-notice"><span>{tr("Erfasst, bevor es die Sammlung „Infrastruktur“ gab: ohne Notiz und Aufgaben dort, und Lumen führt hier nichts aus. „Neu einrichten“ behält Zugang und Befunde und legt die Notiz neu an.")}</span>
          <button data-need="manage" className="primary" disabled={busy} onClick={() => void run(async () => { await api(`/infrastructure/systems/${shown.id}/renew`, {}); await load(); })}>{tr("Neu einrichten")}</button></div>
          : stopped && <div className="infra-notice"><span>{shown.locked ? `${tr("Zugang gesperrt. Lumen erreicht")} ${shown.name} ${tr("nicht; die Werte unten sind der Stand der letzten Prüfung.")}` : stopped}</span>
            <button data-need="manage" className="secondary" onClick={() => setPane("access")}>{tr(shown.locked ? "Zugang öffnen" : "Zugang ansehen")}</button></div>}
        {waiting.length > 0 && <div className="infra-notice" role="group" aria-label={tr("Wartet auf deine Freigabe")}>
          <span><strong>{waiting.length === 1 ? tr("1 Aufgabe wartet auf deine Freigabe.") : `${waiting.length} ${tr("Aufgaben warten auf deine Freigabe.")}`}</strong>{" "}
            {awaitingSaid(waiting)}</span>
          {waiting.map(note => <button key={note.id} className="secondary" onClick={() => setViewing(`${shown.id}/${note.id}`)}>„{note.name}“ {tr("ansehen")}</button>)}</div>}
        <StateTabs id={"infra-state-" + shown.id} held={held} found={own} chosen={chosen} choose={setAspect} act={fix(shown)}
          empty={() => at ? "Ohne Angabe." : "Noch nicht geprüft."}
          foot={<><span><strong>{tr("Maßstab")}:</strong> {shown.standard[chosen]}</span><button data-need="manage" className="infra-inline" onClick={() => setPane("check")}>{tr("Maßstab ändern")}</button></>}/>
        {why(shown, own)}
        {loose.length > 0 && <details className="infra-more" open><summary>{tr("Aus einer Prüfung vor den drei Zuständen")} <small>{loose.length}</small></summary>
          <p className="muted infra-lead">{tr("Diese Befunde gehören noch zu keinem der drei Zustände. Die nächste Prüfung ordnet jeden einem zu und ersetzt sie.")}</p>
          <ul className="infra-rows">{loose.map(finding)}</ul></details>}
        {awaited(waitingFor.filter(row => row.system_id === shown.id && !own.some(item => item.id === row.finding_id)))}
        {guided && !shown.old && <Metrics system={shown} rows={state.metrics.filter(row => row.system_id === shown.id)} systems={systems} busy={busy} reload={load} run={run}/>}
        {!shown.old && <SystemIncidents system={shown} rows={state.incidents.filter(row => row.systems.includes(shown.id))} input={state.events.find(row => row.system_id === shown.id)}
          busy={busy} run={run} reload={load} open={openIncident}/>}
        {sollOf.length > 0 && <details className="infra-more" open={ists.some(row => row.holds === "no")}><summary>{tr("Soll")} <small>{sollOf.map(row => row.name).join(", ")}</small></summary>
          {sollOf.map(row => <div key={row.id}><div className="infra-bar"><p><strong>{row.name}</strong> <span className="muted">{sollScope(row)}{row.state === "proposed" ? ` · ${tr("Vorschlag von Lumen")}` : ""}</span></p>
            <button className="infra-inline" onClick={() => setSoll(row.id)}>{tr("Ansehen")}</button></div>
            {row.state === "confirmed" && <ul className="infra-steps">{row.points.map(point => { const ist = ists.find(item => item.point === point), [kind, sign, word] = holdsWords[ist?.holds ?? "unknown"];
              return <li key={point}><span className={"infra-grade " + (ist ? kind : "unknown")} aria-hidden="true">{ist ? sign : "·"}</span><div><span>{point}</span>
                <small>{ist ? [tr(word), `${tr("gelesen")}: „${ist.reading}“`, when(ist.at!), ist.changed_by ? `${tr(ist.changed_by === "other" ? "geändert, nicht von Lumen" : "geändert von Lumen")}${ist.before ? `, ${tr("vorher")} „${ist.before}“` : ""}` : ""].filter(Boolean).join(" · ") : tr("noch nicht verglichen")}</small></div></li>; })}</ul>}</div>)}</details>}
        {fitsHere.length > 0 && <details className="infra-more" open={fitsHere.some(row => !row.dismissed)}><summary>{tr("Herstellermeldungen")} <small>{fitsHere.length}</small></summary>
          <ul className="infra-rows">{fitsHere.map(row => <li key={row.id}><button className="infra-row" onClick={() => setNotice(row.id)}><Mark grade={row.severity}/><div><strong>{row.title}</strong>
            <small>{[`${tr("Version")} ${row.systems.find(item => item.system_id === shown.id)?.version ?? ""}`, row.fixed ? `${tr("behoben ab Version")} ${row.fixed}` : "", row.dismissed ? tr("betrifft dich nicht") : ""].filter(Boolean).join(" · ")}</small></div>
            <small>{tr("Ansehen")}</small></button></li>)}</ul></details>}
        <section><div className="infra-bar"><h2>{tr("Darunter")}</h2>
          <span className="muted infra-meta">{units.length === 1 ? tr("1 Baustein") : `${units.length} ${tr("Bausteine")}`}{units.some(row => row.operation === "running") && `, ${units.filter(row => row.operation === "running").length} ${tr("laufen")}`}</span>
          {guided && !shown.old && <button data-need="change" className="secondary" disabled={busy || active || !canCreate} onClick={() => void order("bestand-einlesen", [shown], `${tr("Lies ein, was darunter liegt")}: ${shown.name}`)}>{tr("Neu einlesen")}</button>}</div>
          {units.length ? <Inventory key={shown.id} within rows={units} systems={systems} current="" open={openPart} add={() => setAdding(true)} deploy={() => setDeploying(true)} act={(chosen, action) => setActing({ things: chosen, action })}/>
            : <p className="muted">{tr(shown.reader ? "Noch nichts eingelesen. „Neu einlesen“ liest ein, was unter diesem System liegt." : shown.source || guided ? "Noch nichts eingelesen. „Neu einlesen“ liest ein, was unter diesem System liegt, sobald eine freigegebene Aufgabe es auflistet." : "Darunter ist nichts eingelesen.")}</p>}</section>
        <div className="infra-three">
          <section><h2>{tr("Speicher")}</h2>
            {stores.length ? <ul className="infra-rows">{stores.map(row => <li key={row.id}><button className="infra-row" onClick={() => openPart(row.id)}>
              <div><strong>{row.name}</strong><small>{[row.kind, row.detail].filter(Boolean).join(" · ")}</small></div></button></li>)}</ul>
              : <p className="muted">{tr("Lumen hat keinen Speicher eingelesen, den dieses System bereitstellt.")}</p>}</section>
          <section><div className="infra-bar"><h2>{tr("Aufgaben")}</h2>
            {guided && !shown.old && <button data-need="change" className="infra-inline" disabled={busy || active || !canCreate} onClick={() => setDrafting([shown.id])}>{tr("Neue Aufgabe")}</button>}</div>
            {!guided ? <p className="muted">{shown.tools_seen ? `${shown.reading} ${tr("lesende")}, ${shown.changing} ${tr("ändernde Werkzeuge")}. ` : tr("Werkzeuge noch nicht eingelesen") + ". "}{tr("Der Server lässt nur die lesenden zu.")}</p>
              : guides.length ? <ul className="infra-rows">{guides.map(note => {
                return <li key={note.id}><button className="infra-row" onClick={() => setViewing(`${shown.id}/${note.id}`)}><div><strong>{note.name}</strong>
                  <small>{note.problem ? tr(note.problem) : note.purpose}</small></div>
                  <small className={note.state === "approved" ? "muted" : "infra-warn"}>{tr(guideStates[note.state!][1])}</small></button></li>; })}</ul>
              : <p className="muted">{tr(shown.old ? "Aufgaben gibt es, sobald das System neu eingerichtet ist." : "Noch keine Aufgabe. Solange keine freigegeben ist, ruft Lumen dieses System nicht auf.")}</p>}
            {guided && !shown.old && guides.length > 0 && guides.every(note => note.name === "Kennenlernen") && <p className="muted infra-lead">{shown.product
              ? `${tr("Erkannt")}: ${shown.product}. ${tr("Noch liest keine freigegebene Aufgabe den Zustand; was fehlt, sagt die letzte Prüfung.")}`
              : <>{tr("Lumen kennt das Produkt noch nicht.")} <button data-need="manage" className="infra-inline" onClick={() => setPane("general")}>{tr("Produkt nennen")}</button></>}</p>}</section>
          <section><h2>{tr("Letzte Änderungen")}</h2>
            {changes.length ? <ul className="infra-rows">{changes.map(row => <li key={row.id}><button className="infra-row" onClick={() => setDeciding(row.id)}><div>
              <span>{row.action ? `${tr(actionWords[row.action])}: ${row.part ?? ""}` : `${planName(row)}: ${row.line}`}</span>
              <small>{when(row.created)} · {tr(proposalStates[row.state][1])}{row.standing_id ? ` · ${tr("allein gelaufen")}` : row.unasked ? ` · ${tr("ohne Rückfrage")}` : row.decided_name ? ` · ${row.action ? `${tr("Klick von")} ` : ""}${row.decided_name}` : ""}</small></div></button></li>)}</ul>
              : <p className="muted">{tr("Noch keine Änderung an diesem System.")}</p>}</section>
        </div></div>;
    } else if (thing) {
      const on = system(thing.system_id), held = thing.states, chosen = aspect || worst(held), own = found.filter(row => row.object_id === thing.id);
      const needs = (thing.depends_on ?? []).map(name => ({ name, id: parts.find(row => row.name === name)?.id })), needed = objects.filter(row => row.depends_on?.includes(thing.name));
      const entered = held.security.system_id ? system(held.security.system_id) : undefined;
      // The actions of a part are lines of the task „Steuern“ of the system that carries it. A part of a system reached
      // over MCP has none: such a system has no tasks.
      const carried = thing.role !== "service" && !!on && on.via !== "mcp" && !on.old, steer = on && guidesOf(on).find(note => note.name === "Steuern");
      // Like the row in the list: while the emergency stop is on the dialog says so and runs nothing.
      const may = carried && on.level === "confirm";
      const draft = !on || busy || active || !canCreate ? undefined : () => void draftTask("Steuern", [on], "steer");
      content = <div key={thing.id} className="infra-page">
        <div><nav className="infra-crumb" aria-label={tr("Pfad")}><button className="infra-inline" onClick={() => setPart("")}>{tr("Bestand")}</button><span aria-hidden="true">›</span>
          {on && <><button className="infra-inline" onClick={() => openSystem(on.id)}>{on.name}</button><span aria-hidden="true">›</span></>}<span>{thing.name}</span></nav>
          <div className="infra-headline"><div><h2 className="infra-title">{thing.name}</h2>
            <p className="muted">{[thing.role === "service" ? tr("Dienst") : "", thing.kind, on && `${tr("auf")} ${on.name}`, thing.detail, thing.site].filter(Boolean).join(" · ")} <Operation thing={thing}/></p></div>
            {may && !!thing.actions?.length && <div className="infra-tools">{fitting(thing).map(action => <button key={action} className={action === "delete" ? "secondary infra-danger" : "secondary"}
              onClick={() => setActing({ things: [thing], action })}>{tr(actionWords[action])}{["revert", "delete"].includes(action) ? " …" : ""}</button>)}</div>}</div></div>
        <StateTabs id={"infra-state-" + thing.id} held={held} found={own} chosen={chosen} choose={setAspect} act={on ? fix(on) : () => null}
          empty={state => state === "security" ? "Lumen sieht diesen Baustein nur von außen." : state === "performance" && thing.operation === "stopped" ? "Gestoppt." : "Noch nicht geprüft."}
          extra={{ security: entered ? <div className="infra-finding"><Mark grade={held.security.grade} word={false}/><div><span>{tr("Auch als eigenes System erfasst. Die Sicherheit kommt aus dessen Prüfung.")}</span></div>
              <button className="secondary" onClick={() => openSystem(entered.id, "security")}>{entered.name} {tr("ansehen")}</button></div>
            : <div className="infra-finding"><Mark grade="unknown" word={false}/><div><span>{`${tr("Lumen kennt")} ${thing.name} ${tr("nur über")} ${on?.name ?? ""}. ${tr("Updates und Anmeldungen im Inneren liest Lumen erst, wenn der Baustein selbst als System erfasst ist.")}`}</span></div>
              {thing.role !== "service" && <button data-need="owner" className="secondary" onClick={() => setAdding(true)}>{tr("Als System erfassen")} …</button>}</div>,
            ...(thing.operation === "stopped" ? { performance: <div className="infra-finding"><Mark grade="unknown" word={false}/><div><span>{tr("Gestoppt. Solange der Baustein nicht läuft, gibt es nichts zu messen.")}</span></div></div> } : {}) }}
          foot={on && <><span><strong>{tr("Maßstab von")} {on.name}:</strong> {on.standard[chosen]}</span><button data-need="manage" className="infra-inline" onClick={() => openPane(on.id, "check")}>{tr("Maßstab ändern")}</button></>}/>
        {on && why(on, own)}
        {on && <p className="muted infra-lead">{tr("Dieser Baustein hat keine eigenen Einstellungen. Zugang und Maßstab kommen von")} {on.name}. <button data-need="manage" className="infra-inline" onClick={() => openPane(on.id, "access")}>{tr("Einstellungen von")} {on.name}</button></p>}
        {carried && <section className="infra-acts" aria-label={tr("Aktionen")}>{on.level !== "confirm"
          ? <p className="muted">{tr("Keine Aktionen")}: {on.name} {tr("steht auf „nur lesen“. Aktionen gibt es erst auf der Stufe „mit Erlaubnis ändern“.")} <button data-need="manage" type="button" className="infra-inline" onClick={() => openPane(on.id, "may")}>{tr("In den Einstellungen ändern")}</button></p>
          : thing.actions?.length ? <>
            {vocabulary.some(action => !thing.actions!.includes(action)) && <>
              <p className="muted">{tr("Kann Lumen hier noch nicht")}:</p>
              <div className="infra-links">{vocabulary.filter(action => !thing.actions!.includes(action)).map(action =>
                <button data-need="change" key={action} className="secondary infra-dashed" disabled={!draft} title={tr("Lumen kann das noch nicht – Aufgabe entwerfen lassen")} onClick={draft}>{tr(actionWords[action])} …</button>)}</div></>}
            <p className="muted">{tr("Jede Aktion ist eine Zeile aus der Aufgabe „Steuern“ von")} {on.name}.</p></>
          : steer && steer.state !== "approved" ? <>
            <p className="muted">{tr("Die Aufgabe „Steuern“ von {system} wartet auf deine Freigabe.").replace("{system}", () => on.name)}</p>
            <button className="secondary infra-dashed" onClick={() => setViewing(`${on.id}/${steer.id}`)}>{tr("Entwurf ansehen")}</button></>
          : <>
            <p className="muted">{(steer ? tr("Die Aufgabe „Steuern“ von {system} hat keine Zeilen für die Art „{kind}“.") : tr("Für {system} gibt es noch keine freigegebene Aufgabe „Steuern“.")).replace("{system}", () => on.name).replace("{kind}", () => thing.kind)}</p>
            <button data-need="change" className="secondary infra-dashed" disabled={!draft} onClick={draft}>{tr("Lumen kann das noch nicht – Aufgabe entwerfen lassen")}</button></>}</section>}
        {thing.due && <p><strong>{tr("Frist")}: {new Date(thing.due + "T00:00:00").toLocaleDateString(locale(), { dateStyle: "medium" })}</strong>{" · "}
          {days(thing.due) < 0 ? `${tr("seit")} ${-days(thing.due)} ${tr("Tagen abgelaufen")}` : `${tr("in")} ${days(thing.due)} ${tr("Tagen")}`}</p>}
        {needs.length + needed.length > 0 && <details className="infra-more"><summary>{tr("Zusammenhänge")} <small>{needs.length + needed.length}</small></summary>
          {needs.length > 0 && <><p><strong>{tr("Braucht")}</strong></p>
            <p className="infra-links">{needs.map(row => row.id ? <button key={row.name} type="button" className="infra-inline" onClick={() => openPart(row.id!)}>{row.name}</button> : <span key={row.name}>{row.name}</span>)}</p></>}
          {needed.length > 0 && <><p><strong>{tr("Wird gebraucht von")} {needed.length === 1 ? tr("1 Teil") : tr("{0} Teilen").replace("{0}", String(needed.length))}</strong></p>
            <p className="infra-links">{needed.slice(0, 12).map(row => <button key={row.id} type="button" className="infra-inline" onClick={() => openPart(row.id)}>{row.name}</button>)}{needed.length > 12 && <span>…</span>}</p>
            <p className="muted">{tr("Fällt dieses Teil aus oder wird es geändert, betrifft das diese Teile.")}</p></>}</details>}
        <p className="muted infra-note">{tr("Zuletzt eingelesen")} {when(thing.seen)}.</p>
      </div>;
    } else {
      // A group the owner named: its systems and what lies beneath them.
      const inGroup = (id: string | null) => !group || !!system(id)?.groups.some(name => same(name, group));
      const things = parts.filter(row => (!area || row.area === area) && inGroup(row.system_id)), open = found.filter(row => (!area || row.area === area) && inGroup(row.system_id)),
        facts = findings.filter(row => row.kind === "fact" && (!area || row.area === area) && inGroup(row.system_id));
      const members = systems.filter(row => inGroup(row.id));
      content = <div className="infra-shelf">
        <div className="infra-areas" role="group" aria-label={tr("Bereich")}>
          <button aria-pressed={!area} onClick={() => setArea("")}>{tr("Alles")}<small>{units.length}</small></button>
          {areas.map(([id, label]) => <button key={id} aria-pressed={area === id} onClick={() => setArea(id)}>{tr(label)}<small>{count(id)}</small></button>)}</div>
        <div>
          {area && <p className="muted infra-lead">{tr("Hierher gehören")}: {tr(belongs[area])}</p>}
          <Inventory key={area + "/" + group} filters={groups.length > 0 && <div className="infra-groups" role="group" aria-label={tr("Gruppe")}>
            <button aria-pressed={!group} onClick={() => setGroup("")}>{tr("Alle Gruppen")}</button>
            {groups.map(name => <button key={name} aria-pressed={same(name, group)} onClick={() => setGroup(same(name, group) ? "" : name)}>{name}<small>{systems.filter(row => row.groups.some(item => same(item, name))).length}</small></button>)}
            {group && <button data-need="change" className="secondary infra-group-check" disabled={busy || active || !canCreate || !members.length} onClick={() => void order("system-pruefen", members, stateCheck(`${tr("Gruppe")} „${group}“`))}>{tr("Gruppe prüfen")}</button>}
            {group && <label data-need="manage" className="infra-wake" title={wakesWhom("Ein Störfall an einem System dieser Gruppe, den Lumen nicht in 15 Minuten selbst behebt, erreicht dich auch in deiner Ruhezeit.")}>
              <input type="checkbox" checked={state.wake_groups.includes(group)} disabled={busy}
                onChange={e => void run(async () => { await api("/infrastructure/groups/wake", { group, wake: e.target.checked }); await load(); })}/>{wakes()}</label>}</div>} rows={things} systems={systems} current="" open={openPart} add={() => setAdding(true)} deploy={() => setDeploying(true)} act={(chosen, action) => setActing({ things: chosen, action })}/>
          <details className="infra-more" open={open.length > 0}><summary>{tr("Befunde")} <small>{open.length}</small></summary>
            {open.length ? <ul className="infra-rows">{open.map(finding)}</ul> : <p className="muted">{tr(checked ? "Kein Befund in diesem Bereich." : "Noch nicht geprüft.")}</p>}</details>
          <details className="infra-more"><summary>{tr("Eingelesen")} <small>{facts.length}</small></summary>
            {facts.length ? <ul className="infra-rows">{facts.map(finding)}</ul> : <p className="muted">{tr("Für diesen Bereich ist noch nichts eingelesen. „Jetzt prüfen“ liest deine Systeme ein.")}</p>}</details>
        </div></div>;
    }
  }
  else if (tab === "jobs") content = <>
    <div className="infra-bar"><h2>{tr("Aufgaben")}</h2>
      <button data-need="change" className="secondary" disabled={busy || active || !canCreate || !guided.length} onClick={() => setDrafting(guided.length === 1 ? [guided[0].id] : [])}><Plus size={16}/>{tr("Neue Aufgabe")}</button></div>
    <p className="muted infra-lead">{tr("Eine Aufgabe ist eine Liste von Befehlen, die du für ein System freigegeben hast. Lumen führt sie auf einem oder mehreren Systemen aus, so oft du willst. Was etwas ändert, wartet danach auf deine Erlaubnis.")}</p>
    {jobs.length ? [false, true].map(draft => { const shown = jobs.filter(([, rows]) => rows.every(([, note]) => note.state !== "approved") === draft);
      return shown.length > 0 && [draft && <h2 key="title">{tr("Wartet auf deine Freigabe")}</h2>,
        <ul key={String(draft)} className="infra-rows">{shown.map(([name, rows]) => <Job key={rows[0][1].id} name={name} rows={rows} disabled={busy || active || !canCreate} busy={busy}
          standing={state.standing.find(row => row.guide === name && row.state !== "revoked")} openStanding={() => setStandingFor(name)}
          run={on => void order("aufgabe-ausfuehren", on, `${name}: ${on.map(row => row.name).join(", ")}`, undefined, "", rows[0][1].id)}
          view={setViewing} routine={(every, on) => routine(name, rows[0][1].id, on, every)}/>)}</ul>]; })
      : <p className="muted">{tr(guided.length ? "Noch keine Aufgabe. Mit „Neue Aufgabe“ entwirft Lumen eine." : "Aufgaben gibt es für Systeme, die Lumen über SSH oder ihre Web-Schnittstelle erreicht.")}</p>}
  </>;
  else if (tab === "history") content = <div className="infra-two">
    <section>
      <h2>{tr("Störfälle")}</h2>
      {state.incidents.length ? <ul className="infra-rows">{state.incidents.map(incidentRow)}</ul> : <p className="muted">{tr("Noch kein Störfall.")}</p>}
      <h2>{tr("Vorschläge und Änderungen")}</h2>
      {state.proposals.length ? <ul className="infra-rows">{state.proposals.map(row => <li key={row.id}><button className="infra-row" onClick={() => setDeciding(row.id)}><div>
        <strong>{system(row.system_id)?.name ?? tr("System")}: {row.line}</strong>
        <small>{when(row.created)} · {tr(proposalStates[row.state][1])}{row.standing_id ? ` · ${tr("allein gelaufen")}` : row.decided_name ? ` · ${row.action ? `${tr("Klick von")} ` : ""}${row.decided_name}` : ""}{row.detail ? ` · ${tr(row.detail)}` : ""}</small></div></button></li>)}</ul>
        : <p className="muted">{tr("Lumen hat noch nichts Änderndes vorgeschlagen.")}</p>}
      <details className="infra-more"><summary>{tr("Lumen hat gelesen")} <small>{read.length}</small></summary>
        {read.length ? <ul className="infra-rows">{read.map(row => <li key={row.url} className="infra-row"><div>
          <a href={row.url} target="_blank" rel="noreferrer noopener">{row.title}</a><small>{tr("gelesen")} {when(row.read)}</small></div></li>)}</ul>
          : <p className="muted">{tr("Noch keine Doku gelesen.")}</p>}
        <p className="muted infra-note">{tr("Lumen liest die Doku der Hersteller mit seinen Web-Werkzeugen, bei jeder Prüfung.")}</p></details>
    </section>
    <section>
      <h2>{tr("Protokoll")}</h2>
      {state.log.length ? <ul className="infra-rows">{state.log.map(row => <li key={row.id} className="infra-row"><div>
        <strong>{row.command ? `${system(row.system_id)?.name ?? tr("System")}: ${row.command}`
          : row.tool ? `${systems.find(item => item.connection_id === row.connection_id)?.name ?? tr("System")}: ${row.tool}` : tr(row.label || "Serverwerkzeug")}</strong>
        <small>{when(row.at)} · Lumen · {tr(row.refused ? "abgelehnt, nichts gesendet" : row.state === "completed" ? row.tool || row.command ? "gelesen" : "ausgeführt" : row.state === "failed" ? "fehlgeschlagen" : "läuft")}</small>
        {row.command && row.error && <small>{tr(row.error)}</small>}</div></li>)}</ul>
        : <p className="muted">{tr("Noch nichts geschehen.")}</p>}
    </section></div>;
  else content = <div className="infra-two">
    <section><h2>{tr("Was darf Lumen?")}</h2>
      <p className="muted">{tr("Lesen: an jedem eingetragenen System. Ändern: nur mit deiner Erlaubnis, an Systemen auf „mit Erlaubnis ändern“; welche das sind, steht unter Zugriffswege.")}</p>
      <p>{state.stopped ? <Status kind="bad">{tr("Not-Aus ist an")}</Status> : <Status kind="ok">{tr("Not-Aus ist nicht an")}</Status>}{state.stopped_name && <small className="muted"> · {tr("zuletzt geschaltet von")} {state.stopped_name}</small>}</p>
      <h2>{tr("Dauerfreigaben")}</h2>
      <p className="muted">{tr("Eine Dauerfreigabe ist deine Erlaubnis im Voraus für eine Aufgabe, eng gefasst. Sie gilt nur für genau den Inhalt, den du gelesen hast. Erteilen kannst du sie unter „Aufgaben“.")}</p>
      {state.standing.length ? <ul className="infra-rows">{state.standing.map(row => { const [kind, word] = standingStates[row.state];
        return <li key={row.id}><button className="infra-row" onClick={() => setStandingFor(row.guide)} disabled={row.state === "revoked" && state.standing.some(other => other.guide === row.guide && other.state !== "revoked")}>
          {state.stopped && row.state === "active" ? <Status kind="bad">{tr("Not-Aus")}</Status> : <Status kind={kind}>{tr(word)}</Status>}
          <div><strong>{row.guide}</strong>
            <small>{row.state === "revoked" ? `${tr("widerrufen")} ${when(row.revoked!)}${row.revoked_name ? ` · ${row.revoked_name}` : ""}`
              : `${tr(row.when)} · ${tr(row.how_many)} · ${row.systems.length === 1 ? tr("1 System") : `${row.systems.length} ${tr("Systeme")}`} · ${tr("gilt bis")} ${new Date(row.until).toLocaleDateString(locale(), { dateStyle: "medium" })}`}</small></div>
          <small>{tr("Ansehen")}</small></button></li>; })}</ul>
        : <p className="muted">{tr("Keine. Lumen fragt bei jeder Änderung.")}</p>}
      <details className="infra-more"><summary>{tr("Feste Regeln")} <small>{rules.length}</small></summary>
        <ul className="infra-rules">{rules.map(rule => <li key={rule}>{tr(rule)}</li>)}</ul></details>
      <h2>{tr("Soll")}</h2>
      <p className="muted">{tr("Ein Soll hält fest, was für die Systeme einer Art oder einer Gruppe gelten soll. Lumen schlägt es vor, du bestätigst es; jede Prüfung vergleicht und meldet jede Abweichung.")}</p>
      {state.desired.length ? <ul className="infra-rows">{state.desired.map(row => { const mine = state.desired_results.filter(item => row.systems.includes(item.system_id ?? "") && row.points.includes(item.point));
        const off = new Set(mine.filter(item => item.holds === "no").map(item => item.system_id)).size;
        return <li key={row.id}><button className="infra-row" onClick={() => setSoll(row.id)}>
          {row.state === "proposed" ? <Status kind="info">{tr("Vorschlag")}</Status> : off ? <Status kind="warn">{off === 1 ? tr("1 weicht ab") : `${off} ${tr("weichen ab")}`}</Status>
            : mine.length ? <Status kind="ok">{tr("alle stimmen")}</Status> : <Status kind="info">{tr("noch nicht verglichen")}</Status>}
          <div><strong>{row.name}</strong><small>{[sollScope(row), row.points.length === 1 ? tr("1 Punkt") : `${row.points.length} ${tr("Punkte")}`, row.systems.length === 1 ? tr("gilt für 1 System") : `${tr("gilt für")} ${row.systems.length} ${tr("Systeme")}`].join(" · ")}</small></div>
          <small>{tr("Ansehen")}</small></button></li>; })}</ul>
        : <p className="muted">{tr("Noch kein Soll. Lumen schlägt eines vor, wenn es ein System prüft.")}</p>}
      <h2>{tr("Wer den Bestand mitbetreut")}</h2>
      <People bestand={bestand} busy={busy} run={run} reload={load} open={openBestand}/>
      <h2>{tr("Außenposten")}</h2>
      <Outposts rows={state.outposts ?? []} systems={systems} busy={busy} run={run} reload={load} enter={setEntering}/>
    </section>
    <section><h2>{tr("Zugriffswege")}</h2>
      {systems.length ? <table className="infra-table"><thead><tr><th>{tr("System")}</th><th>{tr("Lesen")}</th><th>{tr("Ändern")}</th></tr></thead>
        <tbody>{systems.map(row => {
          const lines = guidesOf(row).filter(note => note.state === "approved").flatMap(note => note.commands ?? []), changing = lines.filter(line => line.kind === "changes").length;
          const none = row.via !== "mcp" ? !changing : !!row.tools_seen && !row.changing;
          return <tr key={row.id}><th scope="row">{row.name}<small>{row.via !== "mcp" ? `${tr(ways[row.via])} · ${lines.length - changing} ${tr("lesende")}, ${changing} ${tr(row.ssh ? "ändernde Befehle in freigegebenen Aufgaben" : "ändernde Aufrufe in freigegebenen Aufgaben")}${row.reader ? ` · ${tr("Lesezugang: liest frei")}` : ""}`
            : "MCP · " + (row.tools_seen ? `${row.reading} ${tr("lesende")}, ${row.changing} ${tr("ändernde Werkzeuge")}` : tr("Werkzeuge noch nicht eingelesen"))}</small></th>
            <td>{row.locked ? <Status kind="info">{tr("gesperrt")}</Status> : <Status kind="ok">{tr("erlaubt")}</Status>}</td>
            <td>{row.level === "confirm" && !row.locked ? <Status kind="warn">{tr("mit Erlaubnis")}</Status> : none ? <span className="muted">{tr("gibt es nicht")}</span> : <Status kind="info">{tr("gesperrt")}</Status>}</td></tr>;
        })}</tbody></table>
        : <p className="muted">{tr("Noch kein System eingetragen.")}</p>}
      <h2>{tr("Lumen nach außen")}</h2>
      <p className="muted">{tr("Andere Agenten können Systeme, Befunde und Pläne über Lumens MCP-Zugang lesen, wenn ihr Gerät Dienstzugänge nutzen darf. Ausführen kann von außen niemand.")}</p>
    </section></div>;

  // One note is the task of every system its sections name: what is viewed is its part for one system ("<system>/<note>").
  const [viewOn, viewNote] = viewing.includes("/") ? viewing.split("/") : ["", viewing];
  const viewed = systems.find(row => (!viewOn || row.id === viewOn) && row.notes.some(note => note.id === viewNote)), viewedNote = viewed?.notes.find(note => note.id === viewNote);
  const decided = state.proposals.find(row => row.id === deciding);
  const sollShown = state.desired.find(row => row.id === soll), noticeShown = state.advisories.find(row => row.id === notice), wishShown = state.wishes.find(row => row.id === wish);
  return <div className="infra" data-may={bestand.role}>
    <header className="infra-head"><h1 tabIndex={-1}>{tr("Infrastruktur")}</h1>
      <span className="muted infra-checked">{state.stopped ? tr("Not-Aus ist an: Nichts Änderndes wird ausgeführt.") : active ? task.state === "waiting_approval" || waitsForProvider(task) ? tr(stateLabel(task)) : `${tr("Lumen arbeitet")} …`
        : state.checked ? `${tr("Zuletzt geprüft")}: ${when(state.checked)}` : tr("Noch nicht geprüft")}</span>
      <button data-need="change" className="secondary" disabled={busy || active || !systems.length || !canCreate} onClick={() => void order("system-pruefen", systems, stateCheck())}>{tr("Jetzt prüfen")}</button>
      <button data-need="change" className="primary" disabled={!systems.length || active && !waitsForProvider(task)} onClick={() => { setSide(true); requestAnimationFrame(() => question.current?.focus()); }}>{tr("Mit Lumen besprechen")}</button>
      {/* Lifting is for the browser. The phone app would answer the question before it with no, and nothing would happen. */}
      {state.stopped && isMobilePresentation() ? <span className="muted" data-need="change">{tr("Aufheben geht nur im Browser.")}</span> :
      <button data-need={state.stopped ? "change" : undefined} className={"infra-stop" + (state.stopped ? " on" : "")} aria-pressed={state.stopped} disabled={busy} onClick={() => {
        if (!state.stopped || confirm(tr("Not-Aus aufheben? Danach kann Lumen wieder Änderungen vorschlagen; ausgeführt wird weiterhin jede erst mit deiner Erlaubnis.")))
          void run(async () => { await api("/infrastructure/stop", { stopped: !state.stopped }); await load(); });
      }}>{tr(state.stopped ? "Not-Aus aufheben" : "Not-Aus")}</button>}
    </header>
    <div className="infra-tabs" role="group" aria-label={tr("Ansicht")}>{tabs.map(([id, label, count]) =>
      <button key={id} aria-pressed={tab === id} onClick={() => go(id)}>{tr(label)}{count > 0 && <small> {count}</small>}</button>)}</div>
    {!bestand.own ? <p className="infra-shared"><strong>{tr("Bestand von")} {bestand.owner.name}</strong> · {tr("Du darfst")}: {tr(roles[bestand.role])}.
      {bestand.role === "read" && ` ${tr("Erlauben darf, wer „mit Erlaubnis ändern“ oder „verwalten“ darf.")}`} <button className="infra-inline" onClick={() => openBestand("")}>{tr("Zu deinem Bestand")}</button></p>
      : tab !== "today" || systems.length ? shared : null}
    {error && <p className="error" role="alert">{error}</p>}
    <p className="infra-said" role="status" hidden={!said}>{said}</p>
    <div className="infra-body">
      <section ref={view} className="infra-view" aria-label={tr(tabs.find(([id]) => id === tab)![1])}>{content}</section>
      <aside className={"infra-side" + (side ? " open" : "")} aria-label="Lumen">
        <header><h2>Lumen</h2><button className="infra-icon infra-close" aria-label={tr("Schließen")} title={tr("Schließen")} onClick={() => setSide(false)}><X size={16}/></button></header>
        <p className="muted">{state.checked ? `${tr("Letzte Prüfung")} ${when(state.checked)}: ${systems.length === 1 ? tr("1 System") : `${systems.length} ${tr("Systeme")}`}, ${urgent.length === 1 ? tr("1 Befund braucht dich") : `${urgent.length} ${tr("Befunde brauchen dich")}`}.`
          : tr("Lumen liest deine Systeme und die Doku der Hersteller. Ohne deine Erlaubnis ändert es nichts.")}</p>
        {last?.refused && <p role="status">{tr("Der Lauf vom")} {when(last.started)} {tr("konnte nicht laufen, weil der Modellanbieter abgelehnt hat. Das ist kein Befund deiner Systeme.")}</p>}
        {task && <>
          <p className="infra-request">{tr("Du")}: „{asked}“</p>
          <h3>{tr("Arbeitsschritte")}</h3>
          <ToolActivity task={task} tools={owner && !mine ? `/infrastructure/runs/${task.id}/tools?owner=${encodeURIComponent(owner)}` : undefined}/>
          {active && !waitsForProvider(task) && (task.state !== "waiting_approval" ? <p role="status" className="infra-working"><LumenHalo active size={18}/>{tr("Lumen arbeitet")} …</p>
            : <p role="status">{tr(stateLabel(task))}</p>)}
          {task.result && <Answer text={task.result}/>}
          {task.error && <p className="error" role="alert">{tr(task.error)}</p>}
          <ProviderNote task={task}/>
          {!active && !task.result && !task.error && <p role="status">{tr(stateLabel(task))}</p>}
          {hers && <RunCards task={task} writable={canCreate} navigation={false}/>}
          {/* A run that ended can still hold a step for her „erlauben“: the way to her conversation stays. */}
          {(mine || !owner && task.state === "waiting_approval") && <p className="infra-bar"><a className="secondary" href={presentationLink(`/?app=conversations&task=${task.id}`)} target="_blank" rel="noopener noreferrer">{tr("Gespräch öffnen")}</a></p>}
          {active && <button data-need={mine ? undefined : "owner"} className="secondary" disabled={busy} onClick={() => void run(async () => setTask(await api<Task>("/tasks/" + task.id + "/cancel", {})))}>{tr("Stoppen")}</button>}
        </>}
        {!active && systems.length > 0 && <form data-need="change" onSubmit={e => { e.preventDefault(); if (prompt.trim()) void start(prompt); }}>
          {!task && <><h3>{tr("Frag einfach")}</h3>
            <div className="infra-rows">{questions.map(text => <button type="button" key={text} className="infra-row" disabled={busy || !canCreate} onClick={() => void start(tr(text))}>{tr(text)}</button>)}</div></>}
          {owner && <p className="muted">{tr("Eine Frage zeigt nur den gespeicherten Stand. Für einen frischen Blick oder zum Ändern nimm die Knöpfe auf der Seite.")}</p>}
          <textarea ref={question} aria-label={tr("Frage an Lumen")} rows={3} value={prompt} disabled={busy || !canCreate}
            placeholder={tr(task ? "Noch etwas fragen …" : "Oder frag Lumen etwas zu deinen Systemen …")} onChange={e => setPrompt(e.target.value)}
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); if (prompt.trim()) void start(prompt); } }}/>
          <p className="infra-bar"><button className="primary" disabled={busy || !canCreate || !prompt.trim()}>{tr("Senden")}</button>
            {/* Where the next question would follow on (`start`). */}
            {task && (mine || !owner) && <button type="button" className="secondary" disabled={busy} onClick={() => { setTask(null); setMine(false); setAsked(""); question.current?.focus(); }}>{tr("Neues Gespräch")}</button>}</p>
        </form>}
      </aside>
    </div>
    {entering && <EnterAtOutpost outpost={entering} intro={state.intro} close={id => { setEntering(null); if (id) openSystem(id); void load(); }}/>}
    {adding && <AddSystem state={state} canCreate={canCreate} task={task} reload={load}
      adopt={(next, asked) => { setTask(next); setMine(false); setPrompt(""); setAsked(asked); }}
      close={id => { setAdding(false); if (id) openSystem(id); void load(); }} dirty={onDirty}/>}
    {acting && <ActionView things={acting.things} action={acting.action} system={id => system(id)?.name ?? ""} stopped={state.stopped}
      affected={["start", "snapshot"].includes(acting.action) ? [] : [...new Set(objects.filter(row => acting.things.some(thing => row.depends_on?.includes(thing.name))).map(row => row.name))]}
      close={() => setActing(null)} done={id => void load().then(() => { setActing(null); setDeciding(id); })}/>}
    {deploying && <DeployView systems={guided} stopped={state.stopped} busy={busy || active || !canCreate}
      draft={on => { setDeploying(false); void draftTask("Bereitstellen", [on], "deploy"); }}
      close={() => setDeploying(false)} done={id => void load().then(() => { setDeploying(false); setDeciding(id); })}/>}
    {decided && <ChangeView proposal={decided} system={system(decided.system_id)} stopped={state.stopped} busy={busy} close={() => setDeciding("")}
      history={tab === "history" ? undefined : () => { setDeciding(""); go("history"); }}
      run={decided.series ? state.proposals.filter(row => row.series === decided.series && row.state === "pending").reverse().map(row => ({ name: system(row.system_id)?.name ?? "", plan: row })) : []}
      whole={decided.series ? state.proposals.filter(row => row.series === decided.series).reverse().map(row => ({ name: system(row.system_id)?.name ?? "", plan: row })) : []}
      decide={(answer, all) => run(async () => {
        // The yes names exactly the plan, or the plans of the run, the page shows.
        const open = state.proposals.filter(row => row.series === decided.series && row.state === "pending");
        const shown = answer === "approve" ? { plan: decided.plan } : answer === "approve-series" ? { plans: Object.fromEntries(open.map(row => [row.id, row.plan])) } : {};
        // „Ablehnen“ of one plan over several systems declines it at each of them.
        for (const row of all ? open : [decided]) await api(`/infrastructure/proposals/${row.id}/${answer}`, shown);
        await load(); }).finally(() => void load())}
      adopt={canCreate && !active && system(decided.system_id) ? name => { setDeciding(""); void draftTask(name, [system(decided.system_id)!], "", decided.id); } : undefined}
      allow={async body => { await api("/infrastructure/allowances", { proposal_id: decided.id, ...body }); await load(); setDeciding(""); setSaid(tr("Erlaubt. Zurücknehmen kannst du es unter Einstellungen → Was Lumen darf.")); }}/>}
    {viewed && viewedNote && <GuideView system={viewed} note={viewedNote} busy={busy} close={() => setViewing("")}
      approve={() => run(async () => {
        await api("/infrastructure/guides", { system_id: viewed.id, note_id: viewedNote.id, hash: viewedNote.hash });
        // What Lumen drafted a reading task for goes on by itself: the check of that system reads, grades and reads in.
        // A task that changes something is there for a proposal, which waits for the owner's yes anyway.
        if (reads(viewedNote) && canCreate && !active && !viewed.locked && !viewed.old && !state.stopped) { setViewing(""); await ordered("system-pruefen", [viewed], stateCheck(viewed.name)); }
        else await load();
      })}
      withdraw={() => run(async () => { await api("/infrastructure/guides/" + viewedNote.approval_id, undefined, "DELETE"); await load(); })}/>}
    {sollShown && <DesiredView key={sollShown.id} row={sollShown} systems={systems} results={state.desired_results} busy={busy} close={() => setSoll("")} openSystem={openSystem}
      held={sollShown.state === "proposed" ? state.desired.find(row => row.state === "confirmed" && row.kind === sollShown.kind && same(row.group ?? "", sollShown.group ?? "")) : undefined}
      save={(name, points) => void run(async () => { await api("/infrastructure/desired/" + sollShown.id, { name, points }); await load(); setSoll("");
        setSaid(tr(sollShown.state === "proposed" ? "Bestätigt. Die nächste Prüfung vergleicht mit diesem Soll." : "Gespeichert.")); })}
      remove={() => void run(async () => { await api("/infrastructure/desired/" + sollShown.id, undefined, "DELETE"); await load(); setSoll(""); })}/>}
    {noticeShown && <AdvisoryView key={noticeShown.id} row={noticeShown} systems={systems} busy={busy} stopped={state.stopped} canCreate={canCreate && !active} close={() => setNotice("")} openSystem={openSystem}
      dismiss={() => void run(async () => { await api(`/infrastructure/advisories/${noticeShown.id}/dismiss`, {}); await load(); setNotice(""); })}
      prepare={on => { setNotice(""); void order("meldung-aktualisieren", on, `${tr("Aktualisierung vorbereiten")}: ${noticeShown.title}`, noticeShown.id); }}/>}
    {wishShown && <WishView key={wishShown.id} row={wishShown} system={system(wishShown.system_id)} busy={busy} canCreate={canCreate && !active && systems.some(row => !row.connection_id)} close={() => setWish("")}
      decline={() => void run(async () => { await api(`/infrastructure/wishes/${wishShown.id}/decline`, {}); await load(); setWish(""); })}
      prepare={() => { setWish(""); const own = systems.filter(row => !row.connection_id), named = own.filter(row => row.id === wishShown.system_id);
        void order("wunsch-vorbereiten", named.length ? named : own, `${tr("Wunsch vorbereiten")}: ${wishShown.what}`, wishShown.id); }}/>}
    {standingFor && <StandingView name={standingFor} rows={jobs.find(([name]) => name === standingFor)?.[1] ?? []}
      held={state.standing.find(row => row.guide === standingFor && row.state !== "revoked")} stopped={state.stopped} busy={busy}
      close={() => setStandingFor("")} act={fn => run(async () => { await fn(); await load(); })}/>}
    {drafting && <DraftGuide systems={guided} chosen={drafting} close={() => setDrafting(null)}
      start={(purpose, on, template) => { setDrafting(null); void draftTask(purpose, on, template); }}/>}
  </div>;
}

type Outpost = { id: string; name: string; public_key: string; version: string; created: string; created_name: string; seen: string | null; connected: boolean;
  revoked: string | null; revoked_name: string; systems: string[] };
type Made = { id: string; name: string; token: string; config: { server: string; id: string } };

/** The Außenposten of the Bestand: each with whether it is connected, its SSH key for the systems at its site and the systems it reaches.
 * Whoever manages the Bestand adds one (its token and outpost.json are shown once), enters a system at it, or revokes it. */
function Outposts({ rows, systems, busy, run, reload, enter }: { rows: Outpost[]; systems: System[]; busy: boolean; run: (fn: () => Promise<unknown>) => Promise<void>;
  reload: () => Promise<unknown>; enter: (outpost: Outpost) => void }) {
  const [name, setName] = useState(""), [made, setMade] = useState<Made | null>(null);
  const copy = (text: string) => void navigator.clipboard?.writeText(text);
  return <>
    <p className="muted">{tr("Ein Außenposten verbindet Lumen mit den Systemen an einem anderen Standort. Er baut die Verbindung von innen auf. Dort muss kein Port geöffnet werden. Lumen liest im Rahmen der freigegebenen Aufgabe. Vor jeder Änderung prüft der Außenposten, ob sie zu einem erlaubten Plan gehört.")}</p>
    {rows.length ? <ul className="infra-rows">{rows.map(row => <li key={row.id} className="infra-row infra-person infra-outpost"><div>
      <strong>{row.name}</strong>
      <small>{row.revoked ? `${tr("widerrufen von")} ${row.revoked_name} ${when(row.revoked)}` : row.connected ? `${tr("verbunden")} · ${tr("zuletzt gemeldet")} ${when(row.seen!)}`
        : row.seen ? `${tr("nicht verbunden")} · ${tr("zuletzt gemeldet")} ${when(row.seen)}` : tr("noch nie verbunden")}
        {row.systems.length > 0 && ` · ${row.systems.map(id => systems.find(item => item.id === id)?.name).filter(Boolean).join(", ")}`}</small>
      {row.public_key && !row.revoked && <code className="infra-cmd">{row.public_key}</code>}</div>
      {!row.revoked && <div className="infra-bar">
        {row.public_key && <button className="secondary" onClick={() => copy(row.public_key)}>{tr("Schlüssel kopieren")}</button>}
        <button data-need="owner" className="secondary" disabled={busy || !row.public_key} onClick={() => enter(row)}>{tr("System eintragen …")}</button>
        <button data-need="manage" className="secondary" disabled={busy} onClick={() => void run(async () => {
          if (!confirm(tr("Außenposten widerrufen? Der Server nimmt ihn sofort nicht mehr an; er beendet sich. Die Systeme dort sind danach nicht mehr erreichbar."))) return;
          await api("/infrastructure/outposts/" + row.id, undefined, "DELETE"); await reload(); })}>{tr("Widerrufen")}</button></div>}
    </li>)}</ul> : <p className="muted">{tr("Noch kein Außenposten. Alle Systeme sind direkt erreichbar.")}</p>}
    {made && <div className="infra-card" role="status">
      <p><strong>{tr("Nur jetzt sichtbar.")}</strong> {tr("Lege am Standort einen Ordner an, nur für das Konto des Programms lesbar, mit diesen zwei Dateien. Dann starte")} <code>{tr("lumen-outpost <Ordner>")}</code>.</p>
      <p className="muted">outpost.json</p><code className="infra-cmd">{JSON.stringify(made.config)}</code>
      <p className="muted">token</p><code className="infra-cmd">{made.token}</code>
      <div className="infra-bar"><button className="secondary" onClick={() => copy(JSON.stringify(made.config))}>{tr("outpost.json kopieren")}</button>
        <button className="secondary" onClick={() => copy(made.token)}>{tr("token kopieren")}</button>
        <button className="primary" onClick={() => setMade(null)}>{tr("Fertig")}</button></div></div>}
    <form data-need="manage" className="infra-bar infra-share" onSubmit={e => { e.preventDefault(); if (name.trim()) void run(async () => {
      setMade(await api<Made>("/infrastructure/outposts", { name: name.trim() })); setName(""); await reload(); }); }}>
      <input aria-label={tr("Name des Standorts")} placeholder={tr("Name des Standorts, z. B. Werk Nord")} maxLength={80} required value={name} onChange={e => setName(e.target.value)}/>
      <button className="primary" disabled={busy}>{tr("Außenposten anlegen")}</button></form>
  </>;
}

/** A system at an Außenposten, entered by the person the Bestand belongs to: where it is (as the outpost reaches it), the host key the outpost
 * read there to compare, the outpost's key to enter at the account, and a first connection through the outpost. Lumen then reads it like any system. */
function EnterAtOutpost({ outpost, intro, close }: { outpost: Outpost; intro: Intro; close: (id?: string) => void }) {
  const [name, setName] = useState(""), [kind, setKind] = useState("server"), [host, setHost] = useState(""), [port, setPort] = useState("22"),
    [user, setUser] = useState(""), [shown, setShown] = useState<{ host_key: string; fingerprint: string } | null>(null), [working, setWorking] = useState(false), [error, setError] = useState(""),
    // The account can only read: Lumen then reads through it without approved lines, after the server checked it through the outpost.
    [reader, setReader] = useState(false);
  const act = async (fn: () => Promise<void>) => { setWorking(true); setError(""); try { await fn(); } catch (e) { setError((e as Error).message); } finally { setWorking(false); } };
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-outpost-title" onClose={() => close()}>
    <form onSubmit={e => { e.preventDefault(); void act(async () => {
      if (!shown) { setShown(await api(`/infrastructure/outposts/${outpost.id}/scan`, { hostname: host.trim(), port: Number(port) })); return; }
      const saved = await api<{ id: string }>("/infrastructure/systems", { outpost: { id: outpost.id, hostname: host.trim(), port: Number(port), user: user.trim(), host_key: shown.host_key },
        ...(reader ? { reader: true } : { intro: intro.hash }), name: name.trim(), kind, location: outpost.name });
      close(saved.id); }); }}>
      <h2 id="infra-outpost-title">{tr("System am Außenposten")} „{outpost.name}“</h2>
      <label>{tr("Name")}<input required maxLength={80} value={name} onChange={e => setName(e.target.value)}/></label>
      <label>{tr("Art")}<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></label>
      <label>{tr("Adresse, wie der Außenposten sie erreicht")}<input required maxLength={253} value={host} disabled={!!shown} onChange={e => setHost(e.target.value)}/></label>
      <label>{tr("Port")}<input required inputMode="numeric" value={port} disabled={!!shown} onChange={e => setPort(e.target.value)}/></label>
      <label>{tr("SSH-Benutzer")}<input required maxLength={64} value={user} onChange={e => setUser(e.target.value)}/></label>
      <label className="infra-check"><input type="checkbox" checked={reader} onChange={e => setReader(e.target.checked)}/>{tr("Das Konto kann nur lesen (Lesezugang)")}{reader && <small> {tr("Dein Haken hier beschränkt die Rechte des Kontos auf dem System nicht. Richte nur ein Konto ein, das wirklich nur lesen darf.")}</small>}</label>
      {shown && <>
        <p>{tr("Der Außenposten hat dort diesen Host-Schlüssel gelesen. Vergleiche ihn mit dem am System (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub):")}</p>
        <code className="infra-cmd">{shown.fingerprint}</code>
        <p>{tr("Trage beim SSH-Benutzer am System diesen öffentlichen Schlüssel des Außenpostens ein (~/.ssh/authorized_keys):")}</p>
        <code className="infra-cmd">{outpost.public_key}</code></>}
      {error && <p className="error" role="alert">{error}</p>}
      <footer><button type="button" className="secondary" onClick={() => close()}>{tr("Abbrechen")}</button>
        <button className="primary" disabled={working}>{tr(shown ? "Stimmt überein, eingetragen – verbinden" : "Host-Schlüssel lesen")}</button></footer>
    </form></dialog>;
}

/** Who looks after the Bestand besides the person it belongs to, each with one role. Whoever manages it adds people by the
 * address of their Lumen account, changes their role and whether they get the Mitteilungen, or removes them; anyone can leave. */
function People({ bestand, busy, run, reload, open }: { bestand: Bestand; busy: boolean; run: (fn: () => Promise<unknown>) => Promise<void>;
  reload: () => Promise<unknown>; open: (owner: string) => void }) {
  const [email, setEmail] = useState(""), [role, setRole] = useState<Exclude<Role, "owner">>("read"), [notify, setNotify] = useState(false);
  const manage = bestand.role === "owner" || bestand.role === "manage";
  const save = (body: { email?: string; role: string; notify: boolean }) => run(async () => { await api("/infrastructure/shares", body); await reload(); });
  // What „verwalten“ shows the person and lets their task texts do, said before it is given.
  const manages = tr(bestand.own ? "Mit „verwalten“ sieht die Person alle Läufe dieses Bestands, auch frühere, und alles, was Lumen darin gelesen hat, etwa aus deinen Mails, Dateien und Notizen, aus anderen Diensten oder von deinem Rechner. Aufgaben, die sie schreibt, führt Lumen nach deinem Klick mit deinen Rechten aus."
    : "Mit „verwalten“ sieht die Person alle Läufe dieses Bestands, auch frühere, und alles, was Lumen darin gelesen hat, etwa aus Mails, Dateien und Notizen des Besitzers, aus anderen Diensten oder von dessen Rechner. Aufgaben, die sie schreibt, führt Lumen nach dem Klick des Besitzers mit dessen Rechten aus.");
  const choice = (value: string, change: (role: Exclude<Role, "owner">) => void, label: string) => <select aria-label={label} value={value} disabled={busy}
    onChange={e => change(e.target.value as Exclude<Role, "owner">)}>{(["read", "change", "manage"] as const).map(id => <option key={id} value={id}>{tr(roles[id])}</option>)}</select>;
  // Being woken for someone else's Bestand is one's own switch, for who gets its Mitteilungen and may change it.
  const wakeable = (row: Bestand["shared"][number]) => row.role !== "read" && row.notify;
  return <>
    <p className="muted">{tr("„lesen“ sieht alles außer Zugangsdaten und darf den Not-Aus einschalten. „mit Erlaubnis ändern“ darf auch Pläne und Aktionen erlauben oder ablehnen. „verwalten“ ändert auch Zugänge, Freigaben und wer mitbetreut. Jede Erlaubnis trägt den Namen der Person, die sie erteilt; Zugangsdaten sieht niemand.")}</p>
    <ul className="infra-rows">
      <li className="infra-row"><div><strong>{bestand.owner.name}</strong><small>{tr("Der Bestand gehört dieser Person; Läufe und Zugänge laufen über ihr Konto.")}</small></div></li>
      {bestand.people.map(row => <li key={row.id} className="infra-row infra-person"><div><strong>{row.name ?? row.email}</strong>
        <small>{[row.email, !manage && tr(roles[row.role]), !manage && row.notify && tr("bekommt Mitteilungen"), row.added_name && `${tr("hinzugefügt von")} ${row.added_name}`].filter(Boolean).join(" · ")}</small></div>
        {manage && <div className="infra-bar">
          {choice(row.role, next => { if (next !== "manage" || confirm(manages)) void save({ email: row.email, role: next, notify: row.notify }); }, `${tr("Rolle von")} ${row.name ?? row.email}`)}
          <label><input type="checkbox" checked={row.notify} disabled={busy} onChange={e => void save({ email: row.email, role: row.role, notify: e.target.checked })}/>{tr("bekommt Mitteilungen")}</label>
          <button className="secondary" disabled={busy} onClick={() => void run(async () => { await api("/infrastructure/shares/" + row.id, undefined, "DELETE"); await reload(); })}>{tr("Entfernen")}</button></div>}
      </li>)}
    </ul>
    {!bestand.people.length && <p className="muted">{tr("Noch niemand außer dieser Person.")}</p>}
    {manage && <form className="infra-bar infra-share" onSubmit={e => { e.preventDefault(); if (email.trim()) void save({ email: email.trim(), role, notify }).then(() => setEmail("")); }}>
      <input type="email" aria-label={tr("E-Mail-Adresse eines Lumen-Kontos")} placeholder={tr("E-Mail-Adresse eines Lumen-Kontos")} maxLength={320} required value={email} onChange={e => setEmail(e.target.value)}/>
      {choice(role, setRole, tr("Rolle"))}
      <label><input type="checkbox" checked={notify} onChange={e => setNotify(e.target.checked)}/>{tr("bekommt Mitteilungen")}</label>
      {role === "manage" && <p className="muted">{manages}</p>}
      <button className="primary" disabled={busy}>{tr("Teilen")}</button></form>}
    {!bestand.own && <p><button className="secondary" disabled={busy} onClick={() => void run(async () => {
      if (!confirm(tr("Diesen Bestand nicht mehr mitbetreuen? Wieder hinzufügen kann dich nur, wer ihn verwaltet."))) return;
      await api("/infrastructure/shares/" + bestand.me, undefined, "DELETE"); open(""); })}>{tr("Nicht mehr mitbetreuen")}</button></p>}
    {bestand.own && bestand.shared.length > 0 && <><h3>{tr("Mit dir geteilt")}</h3>
      {bestand.shared.some(wakeable) && <p className="muted">{tr("„Weckt dich“: Ein Störfall dort, den Lumen nicht in 15 Minuten selbst behebt, erreicht dich auch in deiner Ruhezeit. Sonst wartet jede Mitteilung, bis deine Ruhezeit vorbei ist.")}</p>}
      <ul className="infra-rows">{bestand.shared.map(row => <li key={row.owner_id} className="infra-row infra-person"><div><strong>{tr("Bestand von")} {row.name}</strong>
        <small>{tr("Du darfst")}: {tr(roles[row.role])}</small></div>
        <div className="infra-bar">{wakeable(row) && <label><input type="checkbox" checked={row.wake} disabled={busy}
          onChange={e => void run(async () => { await api("/infrastructure/shares/wake", { owner: row.owner_id, wake: e.target.checked }); await reload(); })}/>{tr("Weckt dich")}</label>}
          <button className="secondary" onClick={() => open(row.owner_id)}>{tr("Öffnen")}</button></div></li>)}</ul></>}
  </>;
}

/** The components of one area or of all of them: a search and the list, fifty at a time. A row opens the component beside the list.
 * Parts that can be started, stopped or restarted can be chosen together; such an action then runs at each, one after the other. */
function Inventory({ rows, systems, current, open, add, deploy, act, within = false, filters }: { rows: Thing[]; systems: System[]; current: string; open: (id: string) => void; add: () => void; deploy: () => void;
  act: (things: Thing[], action: Action) => void;
  // Below the search: a choice that narrows the list, such as the groups.
  filters?: ReactNode;
  // Beneath one system: no search and no new system, the list as it is.
  within?: boolean }) {
  const [query, setQuery] = useState(""), [only, setOnly] = useState(false), [shown, setShown] = useState(50), [wanted, setWanted] = useState<"system" | "service">("system"),
    [picked, setPicked] = useState<string[]>([]);
  const via = (row: Thing) => row.id.startsWith("system:") ? "" : systems.find(item => item.id === row.system_id)?.name ?? "";
  const needle = query.trim().toLowerCase();
  // Systems and the services they provide are two lists; without services there is nothing to choose.
  const services = rows.filter(row => row.role === "service").length, role = services ? wanted : "system";
  const found = rows.filter(row => (row.role ?? "system") === role && (!only || odd(row.states)) && (!needle || [row.name, row.kind, row.site, row.detail, via(row)].join(" ").toLowerCase().includes(needle)));
  // What a part can do here: a system on „nur lesen“ has no action; the part says why.
  const can = (row: Thing) => systems.find(item => item.id === row.system_id)?.level === "confirm" ? row.actions ?? [] : [];
  const choosable = (row: Thing) => can(row).some(action => several.includes(action));
  const page = found.slice(0, shown), choice = page.filter(choosable).map(row => row.id);
  const chosen = rows.filter(row => picked.includes(row.id));
  const pick = (ids: string[], on: boolean) => setPicked(now => on ? [...new Set([...now, ...ids])] : now.filter(id => !ids.includes(id)));
  return <div className="infra-stock">
    {!within && <div className="infra-find">{services > 0 && <div className="infra-roles" role="group" aria-label={tr("Systeme oder Dienste")}>
        {([["system", "Systeme", rows.length - services], ["service", "Dienste", services]] as const).map(([id, label, n]) =>
          <button key={id} aria-pressed={role === id} onClick={() => { setWanted(id); setShown(50); }}>{tr(label)} <small>{n}</small></button>)}</div>}
      <input value={query} maxLength={80} aria-label={tr("Im Bestand suchen")} placeholder={tr("Suchen: Name, Art, Standort …")} onChange={e => { setQuery(e.target.value); setShown(50); }}/>
      <label><input type="checkbox" checked={only} onChange={e => setOnly(e.target.checked)}/>{tr("Nur Auffälliges")}</label>
      <button data-need="change" className="primary" onClick={deploy}>{tr("Bereitstellen")} …</button>
      <button data-need="owner" className="secondary" onClick={add}><Plus size={16}/>{tr("System hinzufügen")}</button></div>}
    {filters}
    {chosen.length > 0 && <div className="infra-picked" role="group" aria-label={tr("Auswahl")}>
      <strong>{chosen.length} {tr("gewählt")}</strong>
      {several.filter(action => chosen.every(row => can(row).includes(action))).map(action =>
        <button data-need="change" key={action} className="secondary" onClick={() => { act(chosen, action); setPicked([]); }}>{tr(actionWords[action])}</button>)}
      <button className="secondary" onClick={() => setPicked([])}>{tr("Auswahl aufheben")}</button>
      <small className="muted">{tr("Löschen und Aktionen mit eigenen Angaben gehen nur einzeln.")}</small></div>}
    {found.length ? <div className="infra-scroll"><table className="infra-table"><thead><tr>
        <th className="infra-choose">{choice.length > 0 && <input type="checkbox" aria-label={tr("Alle sichtbaren wählen")} checked={choice.every(id => picked.includes(id))}
          onChange={e => pick(choice, e.target.checked)}/> || <span className="infra-choose-none"/>}</th>
        <th>{tr("Name")}</th><th>{tr("Betrieb")}</th>{aspects.map(([id, label]) => <th key={id}>{tr(label)}</th>)}<th><span className="infra-hidden">{tr("Aktionen")}</span></th></tr></thead>
      <tbody>{page.map(row => {
        // At the row: the two actions used most.
        const quick = (["start", "restart", "stop"] as const).filter(action => can(row).includes(action) && fits(row, action) && (action !== "restart" || row.operation === "running"));
        return <tr key={row.id} className={"infra-click" + (row.id === current ? " current" : "")} onClick={() => open(row.id)}>
          <td className="infra-choose" onClick={e => e.stopPropagation()}>{choosable(row) && <input type="checkbox" aria-label={`${row.name} ${tr("wählen")}`}
            checked={picked.includes(row.id)} onChange={e => pick([row.id], e.target.checked)}/> || <span className="infra-choose-none"/>}</td>
          <th scope="row"><button className="infra-name">{row.name}</button><small>{[row.kind, row.site].filter(Boolean).join(" · ")}</small>{row.access && <small className="infra-warn">{row.access}</small>}</th>
          <td><Operation thing={row}/></td>{aspects.map(([id]) => <td key={id}><Mark grade={row.states[id].grade} word={row.states[id].grade !== "ok"}/></td>)}
          <td className="infra-quick">{quick.map(action => <button key={action} className="secondary" aria-label={`${tr(actionWords[action])}: ${row.name}`}
            onClick={e => { e.stopPropagation(); act([row], action); }}>{tr(actionWords[action])}</button>)}</td></tr>; })}</tbody></table></div>
      : <p className="muted">{tr(rows.length ? "Nichts gefunden." : "In diesem Bereich ist noch nichts eingetragen oder eingelesen.")}</p>}
    {found.length > 0 && <p className="muted infra-note">{Math.min(shown, found.length)} {tr("von")} {found.length} {tr("angezeigt")}.{found.length > shown && <> <button className="infra-inline" onClick={() => setShown(shown + 50)}>{tr("Weitere 50 laden")}</button></>}</p>}
  </div>;
}

/** A new key for a system reached over a web interface, by whoever manages a shared Bestand: tried on the system
 * first, and stored only if it is not refused, unless the person says to store it all the same. */
function SwapKey({ path, cancel, done }: { path: string; cancel: () => void; done: (text: string) => Promise<void> }) {
  const [token, setToken] = useState(""), [tokenId, setTokenId] = useState(""), [refused, setRefused] = useState(""), [anyway, setAnyway] = useState(false), [busy, setBusy] = useState(false);
  const save = async (check: boolean) => {
    setBusy(true); setRefused("");
    try {
      const answer = await api<{ checked?: string }>(path + "/secret", { token_secret: token, ...(tokenId.trim() ? { token_id: tokenId.trim() } : {}), keep: true, check });
      await done(!check ? "Gespeichert, ohne den Schlüssel zu prüfen." : answer.checked === "accepted" ? "Gespeichert. Der Dienst hat den Schlüssel angenommen."
        : "Gespeichert. Die Antwort des Dienstes zeigt nicht, ob er den Schlüssel angenommen hat.");
    } catch (e) { setRefused((e as Error).message); setAnyway((e as { status?: number }).status === 424); setBusy(false); }
  };
  return <form className="infra-sub infra-fix" onSubmit={e => { e.preventDefault(); void save(true); }}>
    <label className="infra-field">{tr("Neuer Token oder neues Geheimnis")}<input type="password" value={token} minLength={8} maxLength={4000} required autoFocus autoComplete="off" onChange={e => setToken(e.target.value)}/></label>
    <label className="infra-field">{tr("Kennung oder Anwendungs-ID (leer behält die bisherige)")}<input value={tokenId} maxLength={4000} autoComplete="off" spellCheck={false} onChange={e => setTokenId(e.target.value)}/></label>
    {refused && <p className="error" role="alert">{refused}</p>}
    <div className="infra-links"><button className="primary" disabled={busy || token.length < 8}>{tr("Prüfen und speichern")}</button>
      {anyway && <button type="button" className="secondary" disabled={busy || token.length < 8} onClick={() => void save(false)}>{tr("Trotzdem speichern")}</button>}
      <button type="button" className="secondary" onClick={cancel}>{tr("Abbrechen")}</button></div>
  </form>;
}

/** The settings of one system: how Lumen reaches it, what it may do, how and by what it checks, what the system is,
 * and removing it. Changing the access is the person's own step: a new address, key or host key counts only after a
 * login with it passed, and the old access goes only then. */
function SystemSettings({ system, pane, choose, log, busy, canLearn, services, back, home, learn, reload, said, removed, routine, mine }: { mine: boolean; system: System; pane: Pane; choose: (pane: Pane) => void; services: Service[];
  log: Entry[]; busy: boolean; canLearn: boolean; back: () => void; home: () => void; learn: (product: string) => void; reload: () => Promise<unknown>; said: (text: string) => void;
  removed: () => void; routine: (every: keyof typeof rhythms, note: string) => Promise<boolean> }) {
  const [working, setWorking] = useState(false), [error, setError] = useState(""), [edit, setEdit] = useState(""), [copied, setCopied] = useState(false),
    [address, setAddress] = useState({ user: "", host: "", port: "" }), [rule, setRule] = useState(""), [product, setProduct] = useState(""),
    [place, setPlace] = useState(system.location), [kind, setKind] = useState(system.kind), [typed, setTyped] = useState(""), [named, setNamed] = useState(system.groups.join(", ")),
    // A step of the access that waits for the person: a new key to enter, a host key or certificate to compare.
    [flow, setFlow] = useState<{ kind: "key" | "host" | "address" | "pin"; pending?: string; fingerprint: string; public_key?: string; changed?: boolean } | null>(null),
    [swap, setSwap] = useState(false),
    // A second SSH account for the Lesezugang: its pending access with the key to enter; or the chosen service access.
    [reading, setReading] = useState<{ pending?: string; public_key?: string; user: string; own?: boolean; account?: Account } | null>(null), [readerUser, setReaderUser] = useState(""), [readerService, setReaderService] = useState("");
  const ssh = system.ssh, path = `/infrastructure/systems/${system.id}`, guided = system.via !== "mcp";
  const refusal = unaccepted(log, system.id);
  const act = async (fn: () => Promise<unknown>) => {
    if (working) return;
    setWorking(true); setError("");
    try { await fn(); await reload(); } catch (e) { setError((e as Error).message); } finally { setWorking(false); }
  };
  const step = (body: object) => api<{ pending?: string; fingerprint?: string; changed?: boolean; public_key?: string; old_key?: boolean }>(path + "/access", body);
  // Taking a pending access: the server logs in with it first; only then the system uses it.
  const confirm = (pending: string, fingerprint: string, done: string) => act(async () => { await step({ step: "confirm", access: pending, fingerprint }); setFlow(null); setEdit(""); said(tr(done)); });
  const checkRow = <div className="infra-set-row"><div><strong>{working && !flow ? tr("Lumen prüft den Zugang") + " …" : system.access_check
    ? <><Mark grade={system.access_check.ok ? "ok" : "important"} word={false}/> {tr(system.access_check.text)}</> : tr("Noch nicht geprüft")}</strong>
    {system.access_check?.reader && <small>{system.access_check.reader}</small>}
    <small>{system.access_check && `${tr("Zuletzt geprüft")} ${when(system.access_check.at)}`}</small></div>
    <button className="secondary" disabled={working || system.locked} onClick={() => void act(() => step({ step: "test" }))}>{tr("Zugang prüfen")}</button></div>;
  const lockRow = <div className="infra-set-row"><div><strong>{tr(system.locked ? "Gesperrt" : "Offen")}</strong>
    <small>{tr(system.locked ? "Lumen erreicht das System nicht. Prüfungen und Aufgaben ruhen, bis du entsperrst." : "Sperren trennt Lumen sofort vom System, ohne etwas zu löschen.")}</small></div>
    <button className="secondary" disabled={working} onClick={() => void act(() => api(path + "/lock", { locked: !system.locked }))}>{tr(system.locked ? "Entsperren" : "Sperren")}</button></div>;
  const compare = (what: string, take: () => void) => flow && <div className="infra-sub">
    {flow.changed === false ? <span>{tr(what === "pin" ? "Das System zeigt dasselbe Zertifikat wie festgehalten. Es gibt nichts neu festzuhalten." : "Das System zeigt denselben Host-Schlüssel wie festgehalten. Es gibt nichts neu festzuhalten.")}</span> : <>
      <span>{tr(what === "pin" ? "Nur nötig, wenn das System ein neues Zertifikat bekommen hat. Das System zeigt jetzt dieses. Vergleich es am System selbst, zum Beispiel in seiner Weboberfläche."
        : what === "address" ? "Unter der neuen Adresse zeigt das System einen anderen Host-Schlüssel als den festgehaltenen. Übernimm ihn nur, wenn du ihn am System selbst verglichen hast:"
        : "Nur nötig, wenn das System neu aufgesetzt oder getauscht wurde. Das System zeigt jetzt diesen Schlüssel. Vergleich ihn am System selbst:")}</span>
      <code className="infra-cmd">{what === "pin" ? shownPin(flow.fingerprint) : flow.fingerprint}</code>
      {what !== "pin" && <div className="infra-copy"><code className="infra-cmd">{hostKeys}</code><button type="button" className="secondary" onClick={() => { void navigator.clipboard?.writeText(hostKeys); setCopied(true); }}>{tr(copied ? "In der Zwischenablage" : "Befehl kopieren")}</button></div>}</>}
    <div className="infra-links">{flow.changed !== false && <button className="primary" disabled={working} onClick={take}>{tr("Stimmt überein, übernehmen")}</button>}
      <button className="secondary" onClick={() => setFlow(null)}>{tr(flow.changed === false ? "Schließen" : "Abbrechen")}</button></div></div>;
  // The Lesezugang: Lumen reads through it without an approved line and never changes anything through it.
  const reader = system.reader, others = services.filter(row => row.origin === system.service?.origin && row.id !== system.service?.id);
  const taken = "Lesezugang übernommen. Lumen liest jetzt ohne einzelne Freigabe.";
  // Over SSH the server first reads the account (user ID, groups) and shows it; only then it is taken.
  const own = () => void act(async () => {
    if (ssh) { setReading({ user: ssh.user, own: true, account: await api<Account>(`/infrastructure/accesses/${ssh.access}/check`, {}) }); return; }
    await api(path + "/reader", { own: true }); setEdit(""); said(tr(taken));
  });
  const take = (body: object) => void act(async () => { await api(path + "/reader", body); setReading(null); setEdit(""); said(tr(taken)); });
  const ownButton = <button type="button" className="secondary" disabled={working || system.level === "confirm"} onClick={own}>{tr(ssh ? "Der Zugang oben kann nur lesen" : "Der Dienstzugang oben liest nur")}</button>;
  const readerRow = <div className="infra-set-row"><div>
    <strong>{reader ? reader.own ? tr("Lesezugang: der Zugang oben") : reader.way === "ssh" ? `${tr("Lesezugang")}: ${reader.user}@${ssh?.hostname ?? ""}`
      : `${tr("Lesezugang")}: ${tr("Dienstzugang")} „${services.find(row => row.id === reader.service_id)?.title ?? ""}“` : tr("Kein Lesezugang")}</strong>
    <small>{reader ? <>{tr(reader.way === "ssh" ? "Lumen liest darüber ohne einzelne Freigabe. Der Server prüft, dass das Konto nicht root ist und über sudo nichts ohne Passwort darf; was es sonst ändern kann, begrenzt nur das Konto selbst."
      : "Lumen liest darüber ohne einzelne Freigabe und sendet nur GET und HEAD. Dass der Dienstzugang nur lesen kann, sagst du; seine Rechte prüft der Server nicht.")}
      {reader.uid !== undefined && <> {accountSaid({ uid: reader.uid, groups: reader.groups ?? [] })}</>}
      {reader.own && <> {tr("Es ist der einzige Zugang: Das System bleibt auf „Nur lesen“.")}</>}</>
      : tr("Mit einem Lesezugang liest Lumen, was es für sein Urteil braucht, ohne dass du jede Aufgabe zum Lesen freigibst. Richte das Konto so ein, dass es nichts ändern kann: Was es darf, begrenzt nur das Konto selbst.")}</small></div>
    {reader ? <button className="secondary" disabled={working} onClick={() => void act(async () => { await api(path + "/reader", undefined, "DELETE"); said(tr("Lesezugang entfernt. Lumen liest wieder nur mit freigegebenen Aufgaben.")); })}>{tr("Entfernen")}</button>
      : edit !== "reader" && <button className="secondary" disabled={working || system.locked} onClick={() => { setFlow(null); setReading(null); setReaderUser(""); setReaderService(others[0]?.id ?? ""); setEdit("reader"); }}>{tr("Lesezugang hinzufügen")} …</button>}
    {!reader && edit === "reader" && (ssh ? reading?.account ? <div className="infra-sub">
      <span><strong>{reading.own ? tr("Der Zugang oben") : reading.user}:</strong> {accountSaid(reading.account)} {tr("Nicht root, über sudo nichts ohne Passwort. Sieh dir die Unix-Gruppen an: Was das Konto über sie ändern kann, begrenzt nur das Konto selbst.")}</span>
      <div className="infra-links"><button className="primary" disabled={working} onClick={() => take(reading.own ? { own: true } : { access: reading.pending })}>{tr("Als Lesezugang übernehmen")}</button>
        <button className="secondary" onClick={() => { setReading(null); setEdit(""); }}>{tr("Abbrechen")}</button></div></div>
      : reading?.pending ? <div className="infra-sub">
      <span>{tr("Trag Lumens Schlüssel auf {system} ein, angemeldet als {user}. Danach liest Lumen Benutzer-ID und Unix-Gruppen des Kontos und zeigt sie dir, bevor etwas gespeichert wird.").replace("{system}", () => system.name).replace("{user}", () => String(reading.user))}</span>
      <code className="infra-cmd">{install(reading.public_key ?? "") || reading.public_key}</code>
      <div className="infra-links"><button className="secondary" onClick={() => { void navigator.clipboard?.writeText(install(reading.public_key ?? "") || reading.public_key || ""); setCopied(true); }}>{tr(copied ? "In der Zwischenablage" : "Befehl kopieren")}</button>
        <button className="primary" disabled={working} onClick={() => void act(async () => setReading({ ...reading, account: await api<Account>(`/infrastructure/accesses/${reading.pending}/check`, {}) }))}>{tr("Eingetragen, jetzt prüfen")}</button>
        <button className="secondary" onClick={() => { setReading(null); setEdit(""); }}>{tr("Abbrechen")}</button></div></div>
      : <form className="infra-sub" onSubmit={e => { e.preventDefault(); void act(async () => {
        const made = await step({ step: "reader", user: readerUser.trim() });
        setReading({ pending: made.pending!, public_key: made.public_key!, user: readerUser.trim() }); setCopied(false); }); }}>
        <span>{tr("Ein zweites Konto auf diesem System, nur zum Lesen. Der Server prüft beim Hinzufügen, bei jeder Zugangsprüfung und vor jedem Lauf, dass es nicht root ist und über sudo nichts ohne Passwort darf.")}</span>
        <label>{tr("Benutzer")}<input value={readerUser} size={14} maxLength={64} required autoCapitalize="none" spellCheck={false} onChange={e => setReaderUser(e.target.value)}/></label>
        <div className="infra-links"><button className="primary" disabled={working || !readerUser.trim()}>{tr("Schlüssel erzeugen")}</button>{ownButton}
          <button type="button" className="secondary" onClick={() => setEdit("")}>{tr("Abbrechen")}</button></div>
        {system.level === "confirm" && <small className="muted">{tr("Der Zugang oben soll ändern können, solange das System auf „Mit Erlaubnis ändern“ steht.")}</small>}</form>
      : <div className="infra-sub">
        <span>{tr("Ein zweiter Dienstzugang zu derselben Adresse, den du als nur lesend angibst. Lumen sendet darüber nur GET und HEAD; seine Rechte prüft der Server nicht.")}</span>
        {others.length ? <label>{tr("Dienstzugang")}<select value={readerService} onChange={e => setReaderService(e.target.value)}>{others.map(row => <option key={row.id} value={row.id}>{row.title}</option>)}</select></label>
          : <span className="muted">{tr("Zu dieser Adresse gibt es keinen weiteren Dienstzugang.")} <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a></span>}
        <div className="infra-links">{others.length > 0 && <button className="primary" disabled={working || !readerService} onClick={() => take({ service_id: readerService })}>{tr("Als Lesezugang hinzufügen")}</button>}
          {ownButton}<button className="secondary" onClick={() => setEdit("")}>{tr("Abbrechen")}</button></div>
        {system.level === "confirm" && <small className="muted">{tr("Der Zugang oben soll ändern können, solange das System auf „Mit Erlaubnis ändern“ steht.")}</small>}</div>)}</div>;
  let body: ReactNode;
  if (pane === "access") body = <>
    <div><h2>{tr("Zugang")}</h2><p className="muted">{tr("So kommt Lumen auf")} {system.name}. {tr(guided ? "Nach jeder Änderung prüft Lumen den Zugang sofort." : "")}</p></div>
    {ssh ? <div className="infra-set">
      <div className="infra-set-row"><div><strong>SSH</strong><small>{tr("Lumen meldet sich mit einem eigenen Schlüssel an. Ein Passwort kennt Lumen nicht.")}</small></div></div>
      <div className="infra-set-row"><div><strong className="infra-mono">{ssh.user}@{ssh.hostname}:{ssh.port}</strong><small>{tr("Benutzer, Adresse und Port")}</small></div>
        {edit !== "address" && <button className="secondary" disabled={working || system.locked} onClick={() => { setFlow(null); setAddress({ user: ssh.user, host: ssh.hostname, port: String(ssh.port) }); setEdit("address"); }}>{tr("Ändern")}</button>}
        {edit === "address" && (flow?.kind === "address" ? compare("address", () => void confirm(flow.pending!, flow.fingerprint, "Gespeichert und geprüft. Der neue Host-Schlüssel ist festgehalten."))
          : <form className="infra-sub" onSubmit={e => { e.preventDefault(); void act(async () => {
            const made = await step({ step: "address", hostname: address.host.trim(), port: Number(address.port), user: address.user.trim() });
            if (made.changed) setFlow({ kind: "address", pending: made.pending, fingerprint: made.fingerprint!, changed: true });
            else { await step({ step: "confirm", access: made.pending, fingerprint: made.fingerprint }); setEdit(""); said(tr("Gespeichert und geprüft.")); }
          }); }}>
            <div className="infra-fieldrow"><label>{tr("Benutzer")}<input value={address.user} size={10} maxLength={64} required onChange={e => setAddress({ ...address, user: e.target.value })}/></label>
              <label>{tr("Adresse")}<input value={address.host} size={20} maxLength={253} required onChange={e => setAddress({ ...address, host: e.target.value })}/></label>
              <label>{tr("Port")}<input value={address.port} size={5} inputMode="numeric" pattern="[0-9]{1,5}" required onChange={e => setAddress({ ...address, port: e.target.value })}/></label></div>
            {reader && !reader.own && reader.way === "ssh" && <small className="muted">{tr("Der Lesezugang am zweiten Konto wird dabei entfernt, wenn sich Adresse oder Host-Schlüssel ändern. Richte ihn danach dort neu ein.")}</small>}
            <div className="infra-links"><button className="primary" disabled={working}>{tr("Speichern und prüfen")}</button><button type="button" className="secondary" onClick={() => setEdit("")}>{tr("Abbrechen")}</button></div></form>)}</div>
      <div className="infra-set-row"><div><strong>{ssh.group ? `${tr("Schlüssel des Standorts")} „${ssh.group}“` : tr("Schlüssel")}: „{keyName(ssh)}“</strong>
        <small>{tr("Der private Teil bleibt auf dem Lumen-Server, auch du siehst ihn nicht.")}{ssh.group && " " + tr("Alle SSH-Systeme dieses Standorts benutzen denselben Schlüssel.")}</small></div>
        {flow?.kind !== "key" && <button className="secondary" disabled={working || system.locked} onClick={() => void act(async () => { setEdit("");
          const made = await step({ step: "key" }); setFlow({ kind: "key", pending: made.pending, fingerprint: made.fingerprint!, public_key: made.public_key }); setCopied(false); })}>{tr("Schlüssel erneuern")} …</button>}
        {flow?.kind === "key" && <div className="infra-sub"><span>{tr("Lumen hat einen neuen Schlüssel erzeugt. Trag ihn auf {system} ein, als {user}. Danach prüft Lumen ihn, und erst dann löscht es den alten.").replace("{system}", () => system.name).replace("{user}", () => String(ssh.user))}
          {ssh.group && " " + tr("Danach hat dieses System einen eigenen Schlüssel; die anderen Systeme des Standorts behalten den bisherigen.")}</span>
          {install(flow.public_key ?? "") ? <code className="infra-cmd">{install(flow.public_key ?? "")}</code> : <code className="infra-cmd">{flow.public_key}</code>}
          <div className="infra-links"><button className="secondary" onClick={() => { void navigator.clipboard?.writeText(install(flow.public_key ?? "") || flow.public_key || ""); setCopied(true); }}>{tr(copied ? "In der Zwischenablage" : "Befehl kopieren")}</button>
            <button className="primary" disabled={working} onClick={() => void confirm(flow.pending!, flow.fingerprint, ssh.group ? "Neuer Schlüssel angenommen. Die anderen Systeme des Standorts benutzen den bisherigen weiter." : "Neuer Schlüssel angenommen. Der alte ist bei Lumen gelöscht; seine Zeile in authorized_keys kannst du entfernen.")}>{tr("Eingetragen, jetzt prüfen")}</button>
            <button className="secondary" onClick={() => setFlow(null)}>{tr("Abbrechen")}</button></div></div>}</div>
      <div className="infra-set-row"><div><strong>{tr("Host-Schlüssel")}</strong><small className="infra-mono">{ssh.fingerprint}</small>
        <small>{tr("Zeigt das System einen anderen, führt Lumen nichts aus.")}</small></div>
        {flow?.kind !== "host" && <button className="secondary" disabled={working || system.locked} onClick={() => void act(async () => { setEdit("");
          const made = await step({ step: "host" }); setFlow({ kind: "host", pending: made.pending, fingerprint: made.fingerprint!, changed: made.changed }); setCopied(false); })}>{tr("Neu festhalten")} …</button>}
        {flow?.kind === "host" && compare("host", () => void confirm(flow.pending!, flow.fingerprint, "Host-Schlüssel neu festgehalten und geprüft."))}</div>
      {readerRow}{checkRow}{lockRow}</div>
    : system.via === "api" ? <div className="infra-set">
      <div className="infra-set-row"><div><strong>{tr("Web-Schnittstelle")}</strong><small>{tr("Lumen ruft das System über deinen Dienstzugang auf. Die Zugangsdaten sieht Lumen nie.")}</small></div></div>
      <div className="infra-set-row"><div><strong>{tr("Dienstzugang")} „{system.service?.title ?? ""}“</strong>
        <small>{system.service ? <>{system.service.origin}{!system.service.usable && <> · {tr("Aufträge erreichen das System erst, wenn beim Dienstzugang „Auch nach Serverneustart automatisch nutzen dürfen“ gewählt ist.")}</>}</> : tr("Der Dienstzugang wurde widerrufen oder entfernt.")}
          {typeof refusal === "string" ? <> · {tr(refusal)}</> : refusal > 0 && <> · {tr("Der letzte Aufruf wurde abgelehnt")} (HTTP {refusal}). {tr("Prüfe beim Dienstzugang den Schlüssel und wie er gesendet wird.")}</>}</small></div>
        {mine ? <a className="secondary" href={`/?app=settings&section=connections&connection=${system.service?.id ?? ""}`}>{tr("In den Dienstzugängen ändern")}</a>
          // The owner's access is not in the settings of someone who manages a shared Bestand: the key is replaced here.
          : !swap && <button className="secondary" disabled={working || system.locked} onClick={() => setSwap(true)}>{tr("Token ersetzen")} …</button>}
        {swap && !mine && <SwapKey path={path} cancel={() => setSwap(false)} done={async text => { setSwap(false); said(tr(text)); await reload(); }}/>}</div>
      {system.pin && <div className="infra-set-row"><div><strong>{tr("Zertifikat")}</strong><small className="infra-mono">{shownPin(system.pin)}</small>
        <small>{tr("Zeigt das System ein anderes, sendet Lumen nichts.")}</small></div>
        {flow?.kind !== "pin" && <button className="secondary" disabled={working || system.locked} onClick={() => void act(async () => {
          const made = await step({ step: "pin" }); setFlow({ kind: "pin", fingerprint: made.fingerprint!, changed: made.changed }); })}>{tr("Neu festhalten")} …</button>}
        {flow?.kind === "pin" && compare("pin", () => void act(async () => { await step({ step: "pin", fingerprint: flow.fingerprint }); setFlow(null); said(tr("Zertifikat neu festgehalten.")); }))}</div>}
      {readerRow}{checkRow}{lockRow}</div>
    : <div className="infra-set">
      <div className="infra-set-row"><div><strong>{tr("MCP-Verbindung")} „{system.connection?.title ?? ""}“</strong>
        <small>{connectionPlace(system.connection?.origin)} · {tr(system.connection?.usable ? "Lumen nutzt nur Werkzeuge, die der Dienst selbst als lesend ausweist." : "Verbindung nicht nutzbar")}</small></div>
        <a className="secondary" href={`/?app=settings&section=connections&connection=${system.connection_id}`}>{tr("In den Dienstzugängen ändern")}</a></div></div>}</>;
  else if (pane === "may") body = <>
    <div><h2>{tr("Was Lumen darf")}</h2><p className="muted">{tr("Gilt für")} {system.name} {tr("und alles darunter.")}</p></div>
    {guided ? <div role="radiogroup" aria-label={tr("Was Lumen darf")} className="infra-set">
      {([["read", "Nur lesen", "Lumen liest Zustand und Messwerte. Änderungen schlägt Lumen nicht vor, und die Knöpfe dafür sind abgeschaltet."],
        ["confirm", "Mit Erlaubnis ändern", "Lumen schlägt Änderungen aus freigegebenen Aufgaben vor. Ausgeführt wird erst, wenn du es im Browser oder am Handy erlaubst, für einen Befehl oder einmal für einen Plan."]] as const).map(([level, label, text]) =>
        <label key={level} className="infra-opt"><input type="radio" name="infra-level" checked={system.level === level} disabled={working || system.old || level === "confirm" && !!system.reader?.own}
          onChange={() => void act(() => api(path + "/level", { level }))}/><span><strong>{tr(label)}</strong><small>{tr(text)}</small></span></label>)}</div>
      : <p className="muted">{tr("Lumen nutzt nur Werkzeuge, die der Dienst selbst als lesend ausweist. Ändernde lehnt der Server ab.")}</p>}
    {system.reader?.own && <p className="muted infra-lead">{tr("Dieses System hat nur einen Lesezugang. Zum Ändern braucht es einen Zugang, der ändern kann: Entferne dafür unter „Zugang“ den Lesezugang.")}</p>}
    {guided && <div><h3>{tr("Ohne Rückfrage")}</h3><div className="infra-set">
      {system.without_asking.length ? system.without_asking.map(row => <div key={row.id} className="infra-set-row"><div>
        <strong className="infra-mono">{row.line}</strong>
        <small>{tr("Aufgabe")} „{row.guide}“{row.part ? ` · ${row.part}` : ""}. {tr("Höchstens einmal je Stunde. Danach Nachprüfung und Mitteilung an dich.")}
          {system.level === "read" && ` ${tr("Ruht, solange das System auf „nur lesen“ steht.")}`}
          {row.resting && ` ${tr("Ruht nach einem Lauf, der nicht gut ausging, bis du sie wieder erlaubst.")}`}
          {row.last && ` ${tr("Zuletzt ohne Rückfrage")}: ${when(row.last)}.`}</small></div>
        <div className="infra-links">{row.resting && <button data-need="manage" className="secondary" disabled={working} onClick={() => void act(() => api(`/infrastructure/allowances/${row.id}/renew`, {}))}>{tr("Wieder erlauben")}</button>}
          <button data-need="manage" className="secondary" disabled={working} onClick={() => void act(() => api(`/infrastructure/allowances/${row.id}`, undefined, "DELETE"))}>{tr("Zurücknehmen")}</button></div></div>)
        : <div className="infra-set-row"><div><span className="muted">{tr("Nichts. Jede Änderung braucht deine Erlaubnis.")}</span></div></div>}</div>
      <p className="muted infra-lead">{tr("Erlauben kannst du einen Schritt unter „Letzte Änderungen“, sobald er mit deiner Erlaubnis gelaufen und seine Nachprüfung bestanden ist. Löschen, Bereitstellen und Zurücksetzen gehen nie ohne Rückfrage.")}</p>
      <p className="muted infra-lead">{whereUnasked()}</p></div>}</>;
  else if (pane === "check") {
    const approved = guidesOf(system).find(note => note.name === check && note.state === "approved");
    body = <>
      <div><h2>{tr("Prüfung")}</h2><p className="muted">{tr("Wann Lumen nachsieht und woran es Stabilität, Performance und Sicherheit misst.")}</p></div>
      <div className="infra-set"><div className="infra-set-row"><div><strong>{tr("Lumen sieht nach")}</strong>
        <small>{approved ? tr("Mit der Aufgabe „Zustand prüfen“. Dazwischen geht „Jetzt prüfen“.")
          : `${tr("Wenn du „Jetzt prüfen“ drückst. Regelmäßig geht es, sobald die Aufgabe „Zustand prüfen“ für")} ${system.name} ${tr("freigegeben ist.")}`}</small></div>
        {approved && <Rhythm label={tr("Wie oft Lumen nachsieht")} disabled={busy} make={every => routine(every, approved.id)}/>}</div>
        <div className="infra-set-row"><div><strong>{tr("Mitteilung")}</strong><small>{tr("Wie du von einem Befund erfährst.")}</small></div>
          <select aria-label={tr("Mitteilung")} value={system.notify} disabled={working} onChange={e => void act(() => api(path + "/notify", { notify: e.target.value }))}>
            {notifies.map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></div>
        <label className="infra-set-row"><div><strong>{wakes()}</strong><small>{wakesWhom("Ein Störfall an diesem System, den Lumen nicht in 15 Minuten selbst behebt, erreicht dich sofort, auch in deiner Ruhezeit. Sonst wartet jede Mitteilung, auch „Dringend“, bis deine Ruhezeit vorbei ist.")}</small></div>
          <input type="checkbox" checked={system.wake} disabled={working} onChange={e => void act(() => api(path + "/wake", { wake: e.target.checked }))}/></label></div>
      <div><h3>{tr("Maßstab")}</h3><p className="muted infra-lead">{tr("In deinen Worten. Lumen liest die Messwerte und stuft sie nach diesen Sätzen ein. Eine Änderung gilt ab der nächsten Prüfung.")}</p>
        <div className="infra-set">{aspects.map(([id, label]) => <div key={id} className="infra-set-row"><div><strong>{tr(label)}</strong><small>{system.standard[id]}</small></div>
          {edit !== id && <button className="secondary" disabled={working} onClick={() => { setRule(system.standard[id]); setEdit(id); }}>{tr("Ändern")}</button>}
          {edit === id && <form className="infra-sub" onSubmit={e => { e.preventDefault(); void act(async () => { await api(path + "/standard", { aspect: id, text: rule }); setEdit(""); said(tr("Gespeichert. Gilt ab der nächsten Prüfung.")); }); }}>
            <textarea value={rule} maxLength={400} rows={3} aria-label={`${tr("Maßstab für")} ${tr(label)}`} onChange={e => setRule(e.target.value)}/>
            <small className="muted">{tr("Leer lassen stellt die Vorgabe wieder her.")}</small>
            <div className="infra-links"><button className="primary" disabled={working}>{tr("Speichern")}</button><button type="button" className="secondary" onClick={() => setEdit("")}>{tr("Abbrechen")}</button></div></form>}</div>)}</div></div></>;
  } else if (pane === "general") {
    const profile = system.notes.find(note => note.kind === "profile");
    const listed = named.split(",").map(name => name.trim()).filter(Boolean);
    body = <>
      <div><h2>{tr("Allgemein")}</h2></div>
      <form className="infra-set" onSubmit={e => { e.preventDefault(); void act(async () => { await api(path + "/general", { location: place, kind, groups: listed }); said(tr("Gespeichert.")); }); }}>
        <div className="infra-set-row"><div><strong>{tr("Name")}: {system.name}</strong><small>{tr("Der Name steht in der Notiz des Systems und in den Abschnitten seiner Aufgaben. Für einen anderen Namen entfernst du das System und erfasst es neu.")}</small></div></div>
        <div className="infra-fieldrow"><label>{tr("Standort")}<input value={place} maxLength={80} size={26} onChange={e => setPlace(e.target.value)}/></label>
          <label>{tr("Art")}<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></label>
          <label>{tr("Gruppen")}<input value={named} maxLength={400} size={30} placeholder={tr("zum Beispiel Webserver, Patch Dienstag")} onChange={e => setNamed(e.target.value)}/></label>
          <button className="secondary" disabled={working || place.trim() === system.location && kind === system.kind && listed.join("\n") === system.groups.join("\n")}>{tr("Speichern")}</button></div>
        <small className="muted">{tr("Gruppen fassen Systeme zusammen: Der Bestand zeigt eine Gruppe für sich, und eine Prüfung oder ein Plan von Lumen kann die ganze Gruppe umfassen. Durch Komma getrennt, höchstens acht.")}</small>
        {ssh?.group && place.trim() !== system.location && <small className="muted">{tr("Der Schlüssel bleibt der des Standorts")} „{ssh.group}“.</small>}</form>
      <div className="infra-set">
        <div className="infra-set-row"><div><strong>{system.product || tr("Produkt noch nicht erkannt")}</strong><small>{tr("Hersteller und Produkt. Lumen erkennt sie aus der Antwort des Systems; kennst du sie, nenne sie.")}</small></div>
          {guided && !system.old && <div className="infra-big"><input value={product} maxLength={120} aria-label={tr("Hersteller und Produkt")} placeholder={tr("Hersteller und Produkt")} onChange={e => setProduct(e.target.value)}/>
            <button className="secondary" disabled={!canLearn} onClick={() => { learn(product); setProduct(""); }}>{tr("Neu kennenlernen")}</button></div>}</div>
        {profile ? <div className="infra-set-row"><div><strong>{tr("Notiz")} „{profile.title}“</strong><small>{tr("In Notes, Sammlung „Infrastruktur“: Steckbrief und Änderungsprotokoll.")}</small></div>
          <a className="secondary" href={noteLink(profile.id)}>{tr("Öffnen")}</a></div>
          : <div className="infra-set-row"><div><strong>{tr("Notiz")}</strong><small>{tr("Zu diesem System liegt keine Notiz in der Sammlung „Infrastruktur“.")}</small></div></div>}</div></>;
  } else body = <>
    <div><h2>{tr("Entfernen")}</h2><p className="muted">{tr(ssh?.group ? "Entfernt das System mit Befunden, Aufgaben und Freigaben aus der Infrastruktur. Der Schlüssel des Standorts bleibt bei dessen anderen Systemen, die Notizen bleiben in Notes. Am System selbst ändert Lumen nichts."
      : ssh ? "Entfernt das System mit Befunden, Aufgaben, Freigaben und dem Schlüssel aus der Infrastruktur. Die Notizen bleiben in Notes. Am System selbst ändert Lumen nichts; die Zeile in authorized_keys entfernst du dort."
      : guided ? "Entfernt das System mit Befunden, Aufgaben und Freigaben aus der Infrastruktur. Der Dienstzugang und die Notizen bleiben."
      : "Entfernt das System mit seinen Befunden aus der Infrastruktur. Die Verbindung selbst bleibt.")}</p></div>
    <label className="infra-field">{tr("Zum Bestätigen den Namen eintippen")}<input value={typed} size={22} autoComplete="off" onChange={e => setTyped(e.target.value)}/></label>
    <div><button className="secondary infra-danger" disabled={working || typed.trim() !== system.name}
      onClick={() => void act(async () => { await api(path, undefined, "DELETE"); removed(); })}>{tr("System entfernen")}</button></div></>;
  return <div className="infra-page">
    <div><nav className="infra-crumb" aria-label={tr("Pfad")}><button className="infra-inline" onClick={home}>{tr("Bestand")}</button><span aria-hidden="true">›</span>
      <button className="infra-inline" onClick={back}>{system.name}</button><span aria-hidden="true">›</span><span>{tr("Einstellungen")}</span></nav>
      <div className="infra-headline"><div><h2 className="infra-title">{tr("Einstellungen")}</h2><p className="muted">{system.name} · {tr(kinds[system.kind] ?? system.kind)}</p></div></div></div>
    <div className="infra-settings"><nav className="infra-panes" aria-label={tr("Einstellungen")}>{panes.map(([id, label]) =>
      <button key={id} aria-current={pane === id ? "page" : undefined} onClick={() => { setFlow(null); setEdit(""); setError(""); choose(id); }}>{tr(label)}</button>)}</nav>
      <div className="infra-pane">{error && <p className="error" role="alert">{error}</p>}{body}</div></div></div>;
}

/** A guide as the server read it from its note: what the owner approves is exactly this. */
function GuideView({ system, note, busy, close, approve, withdraw }: { system: System; note: Note; busy: boolean; close: () => void; approve: () => void; withdraw: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-guide-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-guide-title">{tr("Aufgabe")}: {note.name}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{tr("Notiz in „Infrastruktur“, Abschnitt für")} {system.name} · {note.state === "approved" ? `${note.approved_name ? `${tr("freigegeben von")} ${note.approved_name}` : tr("von dir freigegeben")} ${when(note.approved!)}`
          : tr(note.state === "changed" ? "nach deiner Freigabe geändert, gilt nicht mehr" : "Entwurf, noch nicht freigegeben")}</p>
        {note.problem ? <p className="error" role="alert">{tr(note.problem)}</p> : <>
          <p className="infra-text">{note.purpose}</p>
          <h3>{tr(system.ssh ? "Befehle über SSH" : "Aufrufe der Web-Schnittstelle")}</h3>
          <ol className="infra-steps">{note.commands!.map((line, index) => <li key={index}><div><code className="infra-cmd">{line.command}</code>
            {line.action && <small>{tr("Aktion im Bestand")}: {tr(actionWords[line.action])} · {line.part}</small>}</div>
            <span className={"infra-kind" + (line.kind === "changes" ? " changes" : "")}>{tr(line.kind !== "changes" ? "liest nur" : system.level === "confirm" ? "ändert · braucht deine Erlaubnis" : "ändert · System steht auf nur lesen")}</span></li>)}</ol>
          {note.sources!.length ? note.sources!.map((source, index) => <p key={index} className="infra-sources">{tr("Quelle")}: {source}</p>)
            : <p className="infra-sources">{tr("Die Aufgabe nennt keine Quelle.")}</p>}
        </>}
        <p className="infra-sources">{tr("Die Freigabe gilt für genau diesen Inhalt. Wird die Notiz geändert, musst du sie neu freigeben.")}</p>
      </div>
      <footer><a className="secondary" href={noteLink(note.id)}>{tr("In Notes öffnen")}</a>
        <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
        {note.state === "approved" ? <button data-need="manage" type="button" className="secondary" disabled={busy} onClick={withdraw}>{tr("Freigabe zurücknehmen")}</button>
          : !note.problem && <button data-need="manage" type="button" className="primary" disabled={busy} onClick={approve}>{tr("Aufgabe freigeben")}</button>}</footer>
    </div>
  </dialog>;
}

/** One proposed change: every exact line in the order it runs, where each comes from, risk, way back and Lumen's reason as the
 * statement it is. The owner's one yes runs exactly these lines once. */
function ChangeView({ proposal, system, stopped, busy, close, run, decide, allow, adopt, history, whole = [] }: { proposal: Proposal; system?: System; stopped: boolean; busy: boolean; close: () => void;
  run: { name: string; plan: Proposal }[]; decide: (answer: "approve" | "approve-series" | "decline", all?: boolean) => void;
  // Every plan of the run or of the plan over several systems, in its order, whatever became of it.
  whole?: { name: string; plan: Proposal }[];
  allow: (body: { line: string; hash: string }) => Promise<unknown>; adopt?: (name: string) => void; history?: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null), open = proposal.state === "pending", [kind, text] = proposalStates[proposal.state], plan = proposal.steps.length > 1;
  const [granting, setGranting] = useState(false), [working, setWorking] = useState(false), [error, setError] = useState(""), [naming, setNaming] = useState(false), [name, setName] = useState("");
  // The one change of the step the server lets the person allow; offered only while no allowance holds that line.
  const change = proposal.allowable == null ? undefined : proposal.steps[proposal.allowable];
  const offered = !!change && !system?.without_asking.some(row => row.line === change.line);
  // All lines the one yes releases: of this plan, or of every plan of the run. „Nachsehen“ only where none of them changes.
  const released = open && run.length > 1 ? run.map(row => row.plan) : [proposal], count = released.reduce((sum, row) => sum + row.steps.length, 0);
  const reading = released.every(onlyReads);
  // Where the lines come from: one approved task, several, or (partly) none.
  const free = proposal.steps.filter(step => step.free).length, tasks = [...new Set(proposal.steps.filter(step => !step.free && step.guide).map(step => step.guide))];
  const from = free ? free === proposal.steps.length ? tr("Plan von Lumen, aus keiner freigegebenen Aufgabe")
    : `${tr("Plan von Lumen")} · ${free === 1 ? tr("1 Zeile aus keiner freigegebenen Aufgabe") : `${free} ${tr("Zeilen aus keiner freigegebenen Aufgabe")}`}`
    : tasks.length === 1 ? `${tr("aus der freigegebenen Aufgabe")} „${tasks[0]}“` : `${tr("aus den freigegebenen Aufgaben")} ${tasks.map(name => `„${name}“`).join(", ")}`;
  // Every line of a plan word for word, in order, where it comes from and what it does by its task or by Lumen's word.
  const lines = (shown: Proposal) => { const named = new Set(shown.steps.filter(step => !step.free && step.guide).map(step => step.guide)), mixed = named.size > 1 || shown.steps.some(step => step.free);
    return <ol className="infra-steps infra-plan">{shown.steps.map((step, index) => { const source = shown.sources.find(row => row.url === step.source);
      return <li key={index} className={step.kind === "changes" ? "changes" : undefined}><span aria-hidden="true">{open ? index + 1 : stepMarks[step.state]}</span>
      <div><code className="infra-cmd">{step.line}</code>
        {step.input && <Fed text={step.input}/>}
        {step.role ? <small>{tr(step.role === "before" ? "Sicherungspunkt vorher" : shown.action ? "Rückweg, nur wenn die Nachprüfung fehlschlägt" : "Rückweg, nur wenn ab der Änderung ein Schritt nicht gut ausgeht")}{step.free ? source ? <> · {tr("Quelle")}: <a href={source.url} target="_blank" rel="noreferrer noopener">{source.title}</a> ({host(source.url)})</> : <> · {tr("ohne Quelle")}</> : null}</small>
          : step.free ? <small className="infra-free">{tr("aus keiner freigegebenen Aufgabe")} · {source ? <>{tr("Quelle")}: <a href={source.url} target="_blank" rel="noreferrer noopener">{source.title}</a> ({host(source.url)})</> : tr("ohne Quelle")}</small>
          : mixed ? <small>{tr("aus der freigegebenen Aufgabe")} „{step.guide}“</small> : null}
        {!open && step.detail && <small className="infra-text">{tr(step.detail)}</small>}
        {!open && step.output && <code className="infra-cmd infra-out">{step.output}</code>}
        {!open && step.more && <small className="infra-text">{tr("Nur der Anfang. Lumen kann mehr davon lesen.")}</small>}</div>
      <span className={"infra-kind" + (step.kind === "changes" ? " changes" : "")}>{tr(step.role === "before" ? "sichert" : step.kind === "changes" ? "ändert" : step.free ? "laut Lumen nur lesend" : "liest nur")}</span></li>; })}</ol>; };
  const every = tr(reading ? "Du erlaubst jede gezeigte Zeile: Lumen führt genau diese" : "Du erlaubst jede gezeigte Zeile, lesend oder ändernd: Lumen führt genau diese");
  // One plan for several systems: the same lines, in the same order and roles, at each of them.
  const one = run.length > 1 && run.every(row => shape(row.plan) === shape(proposal));
  // After the yes: where the plan stands at each system.
  const stand = whole.length > 1 && !open;
  // A plan with lines from no task that ran with the yes and passed its check can become a task: Lumen drafts it, the owner
  // approves it as any other.
  // A task's line has no text on its input.
  const adoptable = !!adopt && free > 0 && proposal.state === "completed" && !proposal.unasked && !proposal.action && !proposal.steps.some(step => step.input);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const grant = async () => {
    if (!change || working) return;
    setWorking(true); setError("");
    try { await allow({ line: change.line, hash: change.hash }); } catch (e) { setError((e as Error).message); } finally { setWorking(false); }
  };
  if (granting && change) return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-change-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-change-title">{tr("Künftig ohne Rückfrage?")}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{system?.name ?? tr("System")}{proposal.part ? ` · ${proposal.part}` : ""} · {tr("aus der freigegebenen Aufgabe")} „{proposal.guide}“</p>
        <h3>{tr("Diese Zeile, genau so")}</h3>
        <ol className="infra-steps"><li><code className="infra-cmd">{change.line}</code><span className="infra-kind changes">{tr("ändert")}</span></li></ol>
        <h3>{tr("Wann sie gilt")}</h3>
        <p className="infra-text">{tr("Nur wenn Lumen an {system} einen Befund „Hinweis“ oder „Wichtig“ findet, den genau diese Zeile behebt, und das System auf „mit Erlaubnis ändern“ steht. Sonst wartet jede Änderung weiter auf deine Erlaubnis.").replace("{system}", system?.name ?? "")}</p>
        <p className="infra-text">{whereUnasked()}</p>
        <h3>{tr("Grenze")}</h3>
        <p className="infra-text">{tr("Höchstens einmal je Stunde. Danach Nachprüfung und Mitteilung an dich. Geht ein Lauf nicht gut aus, ruht die Erlaubnis, bis du sie wieder erlaubst.")}</p>
        <p className="infra-sources">{tr("Löschen, Bereitstellen und Zurücksetzen gehen nie ohne Rückfrage. Zurücknehmen kannst du die Erlaubnis jederzeit unter Einstellungen → Was Lumen darf.")}</p>
        {error && <p className="error" role="alert">{error}</p>}
      </div>
      <footer><button type="button" className="secondary" onClick={() => setGranting(false)}>{tr("Abbrechen")}</button>
        <button type="button" className="primary" disabled={working} onClick={() => void grant()}>{tr("Erlauben")}</button></footer>
    </div>
  </dialog>;
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-change-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-change-title">{proposal.action ? `${tr(actionWords[proposal.action])}: ${proposal.part ?? ""}` : tr(reading ? open ? "Nachsehen?" : "Nachsehen" : open ? plan ? "Plan ausführen?" : "Ausführen?" : "Änderung")}</h2>
      <div className="infra-sheet-body">
        <p className="muted">{open && one ? `${run.length} ${tr("Systeme")}` : system?.name ?? tr("System")} · {proposal.action ? `${tr("aus der freigegebenen Aufgabe")} „${proposal.guide}“` : from}
          {proposal.risk && <> · <Status kind={risks[proposal.risk][0]}>{tr(risks[proposal.risk][1])}</Status></>}</p>
        {open && <p className="infra-sources">{madeAt(proposal)}</p>}
        {reading && <p className="infra-text"><strong>{tr(released.some(row => row.steps.some(step => step.free)) ? "Nur nachsehen: Laut Lumen liest jede Zeile nur." : "Nur nachsehen: Jede Zeile liest nur.")}</strong></p>}
        {open && one && <>
          <h3>{tr("Ein Plan für")} {run.length} {tr("Systeme, eines nach dem anderen")}</h3>
          <ol className="infra-systems">{run.map(row => <li key={row.plan.id}>{row.name}</li>)}</ol>
          <h3>{tr("Zeilen an jedem System, in dieser Reihenfolge")}</h3>
          {lines(proposal)}
          {proposal.rollback && <><h3>{tr("Rückweg")}</h3><p className="infra-text">{proposal.rollback}</p></>}
          {!reading && <p className="infra-sources">{tr("Vorprüfung, Sicherungspunkt, Nachprüfung und Rückweg gelten an jedem System für sich. Endet dort ein Schritt nicht gut, hält Lumen an diesem System an: Die Systeme danach werden nicht angefasst.")}</p>}</>}
        {stand && <>
          <h3>{tr("Stand je System")}</h3>
          <ol className="infra-stand">{whole.map(row => { const [mark, word] = row.plan.state === "expired" && row.plan.detail.startsWith("Nicht ausgeführt") ? ["info", "nicht begonnen"] as const : proposalStates[row.plan.state];
            return <li key={row.plan.id} className={row.plan.id === proposal.id ? "current" : undefined}><strong>{row.name}</strong>
              <span><Status kind={mark}>{tr(word)}</Status> <small className="muted">{row.plan.state === "executing" && row.plan.queued ? tr("wartet, bis die Systeme davor fertig sind") : tr(row.plan.detail)}</small></span></li>; })}</ol></>}
        {!(open && run.length > 1) && <>
          <h3>{tr(plan ? "Zeilen in dieser Reihenfolge" : system?.ssh ? "Befehl über SSH" : "Aufruf der Web-Schnittstelle")}</h3>
          {lines(proposal)}
          {proposal.rollback && <><h3>{tr("Rückweg")}</h3><p className="infra-text">{proposal.rollback}</p></>}</>}
        {proposal.action ? null : <Sources rows={[...new Map((open && run.length > 1 ? run.map(row => row.plan) : [proposal]).flatMap(row => row.sources).map(row => [row.url, row])).values()]}/>}
        {open && run.length > 1 && !one && <>
          <h3>{tr("Teil eines Laufs über")} {run.length} {tr("Systeme")}</h3>
          {run.map((row, index) => <div key={row.plan.id} className="infra-series" role="group" aria-label={`${index + 1}. ${row.name}`}>
            <p><strong>{index + 1}. {row.name}</strong> · {row.plan.steps.length === 1 ? tr("1 Schritt") : `${row.plan.steps.length} ${tr("Schritte")}`}
              {row.plan.risk && <> · <Status kind={risks[row.plan.risk][0]}>{tr(risks[row.plan.risk][1])}</Status></>}</p>
            {lines(row.plan)}
            {row.plan.rollback && <p className="infra-sources">{tr("Rückweg")}: {row.plan.rollback}</p>}</div>)}
          <p className="infra-sources">{tr("Mit einer Erlaubnis für den Lauf laufen die Pläne in dieser Reihenfolge, einer nach dem anderen. Endet einer nicht gut, hält der Server an: Die folgenden Systeme werden nicht angefasst. Jeden Plan kannst du vorher einzeln ansehen.")}</p>
        </>}
        {proposal.action ? <p className="infra-sources">{tr("Ausgelöst durch deinen Klick im Bestand. Lumen hat nur den Namen des Bausteins und deine Angaben eingesetzt; die lesende Zeile ist die Nachprüfung.")}</p> : <>
        <h3>{tr("Begründung von Lumen")}</h3>
        <p className="infra-text">{proposal.reason}</p>
        <p className="infra-sources">{tr(plan ? "Das ist Lumens Angabe, keine geprüfte Tatsache. Was ausgeführt wird, sind allein die Zeilen oben, in dieser Reihenfolge. Endet ein Schritt nicht gut, hält der Server an und sendet die folgenden nicht."
          : "Das ist Lumens Angabe, keine geprüfte Tatsache. Was ausgeführt wird, ist allein die Zeile oben.")}</p></>}
        {open && proposal.detail && <p className="infra-text">{tr(proposal.detail)}</p>}
        {open ? <p data-need={stopped ? undefined : "change"} className="infra-sources">{stopped ? tr(reading ? "Not-Aus ist an: Kein Plan wird ausgeführt." : "Not-Aus ist an: Nichts Änderndes wird ausgeführt.")
          : `${one ? `${every} ${proposal.steps.length} ${tr("Zeilen an jedem der")} ${run.length} ${tr("Systeme aus, in dieser Reihenfolge.")}`
            : count === 1 ? tr("Du erlaubst diese eine Zeile: Lumen führt genau sie aus.") : `${every} ${count} ${tr("Zeilen aus, in dieser Reihenfolge.")}`} ${tr("Der Vorschlag verfällt am")} ${when(proposal.expires)}.`}</p> : <>
          <p><Status kind={kind}>{tr(text)}</Status> <span className="muted">{[proposal.standing_id ? tr("allein gelaufen, in den Grenzen der Dauerfreigabe") : proposal.unasked ? tr("ohne Rückfrage") : proposal.decided_name, proposal.decided && when(proposal.decided), proposal.detail && tr(proposal.detail)].filter(Boolean).join(" · ")}</span></p>
          {proposal.state === "executing" && <p role="status" className="infra-working"><LumenHalo active size={18}/>{tr(proposal.queued ? "Wartet, bis die Systeme davor fertig sind" : "Wird ausgeführt")} …</p>}
          {proposal.result && <>{!plan && <><h3>{tr("Ausgabe (Auszug)")}</h3><code className="infra-cmd">{proposal.result.output || tr("Keine Ausgabe.")}</code></>}
            <p className="infra-sources">{tr(proposal.result.logged === false ? "Der Eintrag ins Änderungsprotokoll in Notes ist nicht gelungen." : "Der Eintrag steht im Änderungsprotokoll in Notes.")}</p></>}
        </>}
        {naming && adoptable && <form className="infra-adopt" onSubmit={event => { event.preventDefault(); if (name.trim()) adopt!(name.trim()); }}>
          <label>{tr("Name der Aufgabe")}<input value={name} maxLength={120} autoFocus onChange={event => setName(event.target.value)}/></label>
          <p className="infra-sources">{tr("Lumen legt die Zeilen dieses Plans als Entwurf einer Aufgabe an. Sie gilt erst, wenn du sie freigibst.")}</p></form>}
      </div>
      <footer>{proposal.action && history && <button type="button" className="secondary" onClick={history}>{tr("Im Verlauf ansehen")}</button>}
        {offered && <button data-need="manage" type="button" className="secondary" onClick={() => setGranting(true)}>{tr("Künftig ohne Rückfrage …")}</button>}
        {adoptable && !naming && <button data-need="change" type="button" className="secondary" onClick={() => setNaming(true)}>{tr("Als Aufgabe übernehmen …")}</button>}
        <button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
        {naming && adoptable && <button data-need="change" type="button" className="primary" disabled={busy || !name.trim()} onClick={() => adopt!(name.trim())}>{tr("Entwerfen lassen")}</button>}
        {open && <button data-need="change" type="button" className="secondary" disabled={busy} onClick={() => decide("decline", one)}>{tr("Ablehnen")}</button>}
        {open && !stopped && !one && <button data-need="change" type="button" className={run.length > 1 ? "secondary" : "primary"} disabled={busy} onClick={() => decide("approve")}>{tr(run.length > 1 ? "Nur dieses System" : plan ? "Plan erlauben" : "Ausführen")}</button>}
        {open && !stopped && one && <button data-need="change" type="button" className="primary" disabled={busy} onClick={() => decide("approve-series")}>{tr("Plan an {0} Systemen erlauben").replace("{0}", () => String(run.length))}</button>}
        {open && !stopped && run.length > 1 && !one && <button data-need="change" type="button" className="primary" disabled={busy} onClick={() => decide("approve-series")}>{tr("Alle {0} nacheinander erlauben").replace("{0}", () => String(run.length))}</button>}</footer>
    </div>
  </dialog>;
}

/** What runs, line by line: a restore point first, the action, the check afterwards, the way back. */
function StepList({ preview, word, others = [] }: { preview: Preview; word: string; others?: string[] }) {
  const many = others.length;
  const label = (step: Step) => step.role === "before" ? `${tr("Sicherungspunkt vorher")} · ${tr("auf")} ${preview.system}`
    : step.role === "check" ? `${tr(many ? "Nachprüfung je Baustein" : "Nachprüfung")} · ${tr("erwartet")}: ${tr(expectedWords[preview.expected])}`
    : step.role === "back" ? tr("Rückweg auf den Sicherungspunkt vorher, nur wenn die Nachprüfung fehlschlägt")
    : `${tr(word)} · ${tr("auf")} ${preview.system}`;
  return <ol className="infra-steps">{preview.steps.map((step, index) => <li key={index}><div><code className="infra-cmd">{step.line}</code><small>{label(step)}</small></div>
    <span className={"infra-kind" + (step.kind === "changes" ? " changes" : "")}>{tr(step.kind === "changes" ? "ändert" : "liest nur")}</span></li>)}
    {many > 0 && <li><div><small className="muted">{tr("und dieselben Zeilen für")} {others.slice(0, 6).join(", ")}{many > 6 && ` ${tr("und")} ${many - 6} ${tr("weitere")}`}</small></div></li>}</ol>;
}

/** An action at one part, or at several parts one after the other, before it runs: the exact lines, the check afterwards and where
 * they come from. „Ausführen“ (for „Löschen“: „Endgültig löschen“ after typing the name) is the yes. */
function ActionView({ things, action, system, affected, stopped, close, done }: { things: Thing[]; action: Action; system: (id: string) => string; affected: string[]; stopped: boolean;
  close: () => void; done: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), [previews, setPreviews] = useState<Preview[] | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  // Parts that do not fit the action (already stopped, say) are left out and named.
  const fit = things.filter(thing => fits(thing, action)), thing = fit[0] ?? things[0], one = things.length === 1;
  const points = [...(thing.restore_points ?? [])].reverse();
  const [point, setPoint] = useState(action === "snapshot" ? pointName("punkt") : points[0]?.name ?? "");
  // Before „Auf Sicherungspunkt zurücksetzen“ and „Löschen“ a restore point of the state as it is, if the task has the line.
  const savable = one && (action === "revert" || action === "delete") && !!thing.actions?.includes("snapshot");
  const [save, setSave] = useState(savable), [before] = useState(() => pointName(action === "delete" ? "vor-loeschen" : "vor-zuruecksetzen"));
  const [typed, setTyped] = useState("");
  // A part by its id; an entered system itself by the system's id.
  const target = (row: Thing) => row.id.startsWith("system:") ? { system_id: row.system_id } : { object_id: row.id };
  const ask = (row: Thing) => ({ ...target(row), action, ...(one && (action === "snapshot" || action === "revert") ? { values: { punkt: point.trim() } } : {}),
    ...(save && savable ? { before } : {}) });
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    let alive = true;
    setPreviews(null); setError("");
    if (!fit.length || one && (action === "snapshot" || action === "revert") && !point.trim()) return;
    // A name being typed is asked once it rests.
    const wait = setTimeout(() => {
      Promise.all(fit.map(row => api<Preview>("/infrastructure/actions", ask(row)))).then(next => { if (alive) setPreviews(next); }, e => { if (alive) setError((e as Error).message); });
    }, action === "snapshot" || action === "revert" ? 300 : 0);
    return () => { alive = false; clearTimeout(wait); };
  }, [point, save]);
  const go = async () => {
    if (!previews || busy) return;
    setBusy(true); setError("");
    try {
      done((fit.length === 1
        ? await api<{ id: string }>("/infrastructure/actions", { ...ask(fit[0]), line: previews[0].line, hash: previews[0].hash })
        : await api<{ id: string }>("/infrastructure/actions/series", { action, parts: fit.map((row, index) => ({ ...target(row), line: previews[index].line, hash: previews[index].hash })) })).id);
    }
    catch (e) { setError((e as Error).message); setBusy(false); }
  };
  const off = stopped || !!previews?.some(row => row.stopped), del = action === "delete", word = actionWords[action];
  const systems = [...new Set(fit.map(row => system(row.system_id)))], changing = previews?.[0].steps.filter(step => step.kind === "changes" && step.role !== "back").length ?? 1;
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-action-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-action-title">{tr(word)}: {one ? thing.name : `${fit.length} ${tr("Bausteine")}`}</h2>
      <div className="infra-sheet-body">
        {one ? <p className="infra-links"><Operation thing={thing}/><span className="muted">{thing.id.startsWith("system:") ? `${thing.kind} · ${tr("das System selbst")}` : `${thing.kind} ${tr("auf")} ${system(thing.system_id)}`}</span></p>
          : <p className="muted">{fit.slice(0, 8).map(row => row.name).join(", ")}{fit.length > 8 && ` ${tr("und")} ${fit.length - 8} ${tr("weitere")}`}</p>}
        {one && action === "snapshot" && <div className="infra-grid"><label>{tr("Name des Sicherungspunkts")}
          <input value={point} maxLength={64} autoComplete="off" onChange={e => setPoint(e.target.value)}/></label></div>}
        {one && action === "revert" && <div className="infra-grid"><label>{tr("Sicherungspunkt")}
          <input value={point} maxLength={64} autoComplete="off" list="infra-points" placeholder={tr("Name des Sicherungspunkts")} onChange={e => setPoint(e.target.value)}/>
          <datalist id="infra-points">{points.map(row => <option key={row.name + row.at} value={row.name}>{when(row.at)}</option>)}</datalist></label>
          {!points.length && <p className="muted">{tr("Lumen hat an diesem Baustein noch keinen Sicherungspunkt angelegt. Trag den Namen ein, den das System führt.")}</p>}</div>}
        {error && <p className="error" role="alert">{tr(error)}</p>}
        {!fit.length && <p className="muted">{tr("Dafür passt gerade kein Baustein: Die Aktion passt nicht zum Betrieb (zum Beispiel „Starten“ an einem laufenden Baustein).")}</p>}
        {fit.length > 0 && !previews && !error && (action !== "revert" || point.trim()) && <p role="status" className="muted">{tr("Lädt")} …</p>}
        {previews && <>
          <h3>{tr("Das führt Lumen aus")}</h3>
          <StepList preview={previews[0]} word={word} others={fit.slice(1).map(row => row.name)}/>
          <p className="infra-sources">{tr("Zeilen aus der Aufgabe")} „{previews[0].guide}“ {tr("von")} {systems.join(", ")}{one && previews[0].approved ? `, ${tr("freigegeben am")} ${when(previews[0].approved)}` : ""}. {tr(one && (action === "snapshot" || action === "revert") ? "Lumen setzt nur den Namen aus dem Bestand und deine Angaben ein." : "Lumen setzt nur den Namen aus dem Bestand ein.")}</p>
          {savable && <label className="infra-check"><input type="checkbox" checked={save} onChange={e => setSave(e.target.checked)}/>{tr("Vorher einen Sicherungspunkt anlegen")}: {before}</label>}
          {action === "revert" && <p><Status kind="warn">{tr("Alles, was seit dem Sicherungspunkt geändert wurde, geht verloren.")}</Status></p>}
          {affected.length > 0 && <p><Status kind={del ? "bad" : "warn"}>{tr(del ? "Das hängt daran und läuft danach nicht mehr" : "Währenddessen nicht erreichbar")}</Status> {affected.slice(0, 6).join(", ")}{affected.length > 6 && ` ${tr("und")} ${affected.length - 6} ${tr("weitere")}`}</p>}
          {things.length > fit.length && <p className="muted">{things.length - fit.length === 1 ? tr("1 Baustein ist nicht dabei") : `${things.length - fit.length} ${tr("Bausteine sind nicht dabei")}`}: {tr("Die Aktion passt nicht zum Betrieb (zum Beispiel schon gestoppt).")}</p>}
          {fit.length > 1 && <p className="muted">{tr("Nacheinander. Nach einem Fehlschlag hält Lumen an.")}</p>}
          {del && <div className="infra-limit bad"><p>{tr("Löschen lässt sich nicht zurücknehmen. Ob der Sicherungspunkt das Löschen übersteht, hängt am System: Lies seine Zeile oben.")}</p>
            <label>{tr("Zur Bestätigung den Namen eintippen")}: <input value={typed} autoComplete="off" placeholder={thing.name} onChange={e => setTyped(e.target.value)}/></label></div>}
          <p className="infra-sources">{tr("Mit deinem Klick auf")} „{tr(del ? "Endgültig löschen" : "Ausführen")}“ {tr(changing > 1 || fit.length > 1 ? "erlaubst du genau diese Zeilen." : "erlaubst du genau diese Zeile.")} {tr("Der Server sendet sie sofort; auf eine Antwort des Modells wartet dabei niemand.")}{off && <> <strong>{tr("Not-Aus ist an: Nichts Änderndes wird ausgeführt.")}</strong></>}</p>
        </>}
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        <button type="button" className={del ? "secondary infra-danger" : "primary"} disabled={!previews || busy || off || del && typed !== thing.name} onClick={() => void go()}>
          {del ? tr("Endgültig löschen") : fit.length > 1 ? `${tr("Ausführen – alle")} ${fit.length} ${tr("nacheinander")}` : tr("Ausführen")}</button></footer>
    </div>
  </dialog>;
}

/** „Bereitstellen“: a new part on a system, from a line of its approved task „Bereitstellen“. „Anlegen“ is the yes; the line
 * „Betrieb lesen“ of „Steuern“ checks the new part, which then stands in the inventory with its actions. */
function DeployView({ systems, stopped, busy: blocked, draft, close, done }: { systems: System[]; stopped: boolean; busy: boolean; draft: (on: System) => void;
  close: () => void; done: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), usable = systems.filter(row => !row.old);
  // Systems that can make something come first.
  const order = [...usable].sort((a, b) => Number(!!b.deploy?.length) - Number(!!a.deploy?.length));
  const [on, setOn] = useState(order[0]?.id ?? ""), [kind, setKind] = useState(""), [name, setName] = useState(""), [values, setValues] = useState<Record<string, string>>({});
  const [preview, setPreview] = useState<Preview | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const host = usable.find(row => row.id === on), kinds = host?.deploy ?? [], way = kinds.find(row => row.kind === kind) ?? kinds[0];
  const filled = !!way && !!name.trim() && way.values.every(key => values[key]?.trim());
  const ask = () => ({ action: "create", system_id: on, kind: way!.kind, name: name.trim(), values: Object.fromEntries(way!.values.map(key => [key, values[key].trim()])) });
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    let alive = true;
    setPreview(null); setError("");
    if (!filled || host?.level !== "confirm") return;
    const wait = setTimeout(() => {
      api<Preview>("/infrastructure/actions", ask()).then(next => { if (alive) setPreview(next); }, e => { if (alive) setError((e as Error).message); });
    }, 300);
    return () => { alive = false; clearTimeout(wait); };
  }, [on, way?.kind, name, JSON.stringify(values)]);
  const go = async () => {
    if (!preview || busy) return;
    setBusy(true); setError("");
    try { done((await api<{ id: string }>("/infrastructure/actions", { ...ask(), line: preview.line, hash: preview.hash })).id); }
    catch (e) { setError((e as Error).message); setBusy(false); }
  };
  const off = stopped || !!preview?.stopped, missing = !!host && !kinds.length;
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-deploy-title" onClose={close}>
    <div className="infra-sheet">
      <h2 id="infra-deploy-title">{tr("Bereitstellen")}</h2>
      <div className="infra-sheet-body">
        {!usable.length ? <p className="muted">{tr("Noch kein System mit SSH oder Web-Schnittstelle eingetragen.")}</p> : <>
          <div className="infra-grid">
            <label>{tr("Wo")}<select value={on} onChange={e => { setOn(e.target.value); setKind(""); setValues({}); }}>
              {order.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
            {kinds.length > 0 && <label>{tr("Was")}<select value={way?.kind ?? ""} onChange={e => { setKind(e.target.value); setValues({}); }}>
              {kinds.map(row => <option key={row.kind} value={row.kind}>{row.kind}</option>)}</select></label>}
            {kinds.length > 0 && <label>{tr("Name")}<input value={name} maxLength={64} autoComplete="off" onChange={e => setName(e.target.value)}/></label>}
            {way?.values.map(key => <label key={key}>{key.charAt(0).toUpperCase() + key.slice(1)}
              <input value={values[key] ?? ""} maxLength={64} autoComplete="off" onChange={e => setValues({ ...values, [key]: e.target.value })}/></label>)}
          </div>
          {missing ? <p className="infra-limit">{tr("Lumen kann das noch nicht")}: {tr("Für {system} gibt es keine freigegebene Aufgabe „Bereitstellen“.").replace("{system}", () => host.name)}</p>
            : host?.level !== "confirm" ? <p className="infra-limit">{host?.name} {tr("steht auf „nur lesen“. Bereitstellen gibt es erst auf der Stufe „mit Erlaubnis ändern“.")}</p> : <>
            {error && <p className="error" role="alert">{tr(error)}</p>}
            {!filled && <p className="muted">{tr("Trag den Namen und die Angaben ein; darunter erscheint jede Zeile, die Lumen sendet.")}</p>}
            {filled && !preview && !error && <p role="status" className="muted">{tr("Lädt")} …</p>}
            {preview && <>
              <h3>{tr("Das legt Lumen an")}</h3>
              <StepList preview={preview} word={actionWords.create}/>
              <p className="infra-sources">{tr("Zeilen aus den Aufgaben „Bereitstellen“ und „Steuern“ von")} {preview.system}. {tr("Lumen setzt nur den Namen und deine Angaben ein. Besteht die Nachprüfung, steht der Baustein mit seinen Aktionen im Bestand.")}</p>
              <p className="infra-limit">{tr("Mit deinem Klick auf „Anlegen“ erlaubst du genau diese Zeilen.")}{off && <> <strong>{tr("Not-Aus ist an: Nichts Änderndes wird ausgeführt.")}</strong></>}</p></>}</>}
        </>}
      </div>
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        {missing ? <button type="button" className="primary" disabled={blocked} onClick={() => draft(host)}>{tr("Aufgabe entwerfen lassen")}</button>
          : <button type="button" className="primary" disabled={!preview || busy || off} onClick={() => void go()}>{tr("Anlegen")}</button>}</footer>
    </div>
  </dialog>;
}

// A rhythm for a task makes an ordinary routine; the page then only says where it is. Time, pause and removal are there.
function Rhythm({ label, disabled, make }: { label: string; disabled: boolean; make: (every: keyof typeof rhythms) => Promise<boolean> }) {
  const [made, setMade] = useState(false);
  if (made) return <a className="secondary" data-need="owner" href="?app=routines">{tr("Unter Routinen")}</a>;
  return <select data-need="owner" aria-label={label} value="" disabled={disabled} onChange={e => void make(e.target.value as keyof typeof rhythms).then(setMade)}>
    <option value="">{tr("Als Routine anlegen …")}</option>{Object.entries(rhythms).map(([id, [, text]]) => <option key={id} value={id}>{tr(text)}</option>)}</select>;
}

/** One task: a note with the systems that have it. It runs on the chosen systems whose section is approved. */
function Job({ name, rows, disabled, busy, run, view, routine, standing, openStanding }: { name: string; rows: (readonly [System, Note])[]; disabled: boolean; busy: boolean;
  run: (on: System[]) => void; view: (note: string) => void; routine: (every: keyof typeof rhythms, on: System[]) => Promise<boolean>;
  standing?: Standing; openStanding: () => void }) {
  const [off, setOff] = useState<string[]>([]);
  const ready = (row: System, note: Note) => note.state === "approved" && !row.locked;
  const chosen = rows.filter(([row, note]) => ready(row, note) && !off.includes(row.id)).map(([row]) => row);
  const pick = (id: string, on: boolean) => setOff(on ? off.filter(item => item !== id) : [...off, id]);
  const waiting = rows.filter(([, note]) => note.state !== "approved").length;
  const known = rows.some(([, note]) => note.commands), changes = rows.some(([, note]) => note.commands?.some(line => line.kind === "changes"));
  const purpose = rows.find(([, note]) => note.state === "approved" && note.purpose)?.[1].purpose;
  return <li><details className="infra-more infra-job">
    <summary><strong>{name}</strong>{known && <span className={"infra-kind" + (changes ? " changes" : "")}>{tr(changes ? "ändert" : "liest nur")}</span>}
      {changes && !["Steuern", "Bereitstellen"].includes(name) && <span className={"infra-kind" + (standing?.state === "active" ? "" : standing ? " changes" : "")}>{standing
        ? `${tr("Dauerfreigabe")}: ${tr(standing.when)}${standing.state === "active" ? "" : ` · ${tr(standingStates[standing.state][1])}`}` : tr("fragt jedes Mal")}</span>}
      <small>{rows.length === 1 ? rows[0][0].name : `${rows.length} ${tr("Systeme")}`}{waiting > 0 && ` · ${waiting} ${tr("ohne Freigabe")}`}</small></summary>
    {purpose && <p className="infra-text">{purpose}</p>}
    <ul className="infra-rows">{rows.map(([row, note]) => { const lines = note.commands ?? [], changing = lines.filter(line => line.kind === "changes").length;
      return <li key={row.id} className="infra-row">
        {ready(row, note) ? <label><input type="checkbox" checked={chosen.includes(row)} onChange={e => pick(row.id, e.target.checked)}/>{row.name}</label> : <span className="infra-name">{row.name}</span>}
        <div><small>{note.problem ? tr(note.problem) : `${lines.length - changing} ${tr("lesende")}, ${changing} ${tr("ändernde Zeilen")}`}{row.locked && ` · ${tr("Zugang gesperrt")}`}</small></div>
        <Status kind={guideStates[note.state!][0]}>{tr(guideStates[note.state!][1])}</Status>
        <button className="secondary" onClick={() => view(`${row.id}/${note.id}`)}>{tr(note.state === "approved" ? "Ansehen" : "Prüfen")}</button></li>; })}</ul>
    {name === "Steuern" ? <p className="muted">{tr("Die Zeilen dieser Aufgabe sind die Aktionen im Bestand: Du löst sie dort am Baustein aus, jede mit deinem Klick.")}</p>
      : name === "Bereitstellen" ? <p className="muted">{tr("Die Zeilen dieser Aufgabe sind die Wege im Dialog „Bereitstellen“ im Bestand: Du legst dort Neues an, jedes mit deinem Klick.")}</p>
      : rows.some(([row, note]) => ready(row, note)) ? <div className="infra-bar"><p className="muted">{tr(changes ? "Lumen liest zuerst und schlägt dann vor, was es ändern will. Geändert wird erst mit deiner Erlaubnis." : "Diese Aufgabe liest nur. Das Ergebnis steht danach rechts bei Lumen.")}</p>
      <Rhythm key={chosen.map(row => row.id).join()} label={tr("Regelmäßig ausführen")} disabled={busy || !chosen.length} make={every => routine(every, chosen)}/>
      <button data-need="change" className="primary" disabled={disabled || !chosen.length} onClick={() => run(chosen)}>{chosen.length === 1 ? tr("Auf 1 System ausführen") : `${tr("Ausführen auf")} ${chosen.length} ${tr("Systemen")}`}</button></div>
      : <p className="muted">{tr("Läuft erst, wenn du die Aufgabe für ein System freigegeben hast.")}</p>}
    {changes && !["Steuern", "Bereitstellen"].includes(name) && rows.some(([row, note]) => ready(row, note)) && <div className="infra-bar">
      <p className="muted">{standing ? `${tr("Wer erlaubt es?")} ${tr("Die Dauerfreigabe")}: ${tr(standing.when)} · ${tr(standing.how_many)}. ${tr("Sonst fragt Lumen dich.")}`
        : rows.find(([, note]) => note.barred)?.[1].barred ? tr("Für diese Aufgabe gibt es keine Dauerfreigabe. Jede Änderung braucht deine Erlaubnis.")
        : tr("Wer erlaubt es? Du, jedes Mal. Mit einer Dauerfreigabe erlaubst du einmal viele Läufe, in festen Grenzen.")}</p>
      {(standing || !rows.some(([, note]) => note.barred)) && <button data-need={standing ? undefined : "manage"} className="secondary" onClick={openStanding}>{tr("Dauerfreigabe")} …</button>}</div>}
  </details></li>;
}

/** The Dauerfreigabe of one task: given by the person here, after reading the task, within fixed limits; or, once given, its state,
 * its limits, and taking it back or up again. The server checks every limit; the page only shows them. */
function StandingView({ name, rows, held, stopped, busy, close, act }: { name: string; rows: (readonly [System, Note])[]; held?: Standing; stopped: boolean;
  busy: boolean; close: () => void; act: (fn: () => Promise<unknown>) => Promise<unknown> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const fit = rows.filter(([row, note]) => note.state === "approved" && row.level === "confirm" && !row.locked);
  const [giving, setGiving] = useState(!held), [incident, setIncident] = useState(false), [days, setDays] = useState<number[]>([0]);
  const [from, setFrom] = useState(2), [to, setTo] = useState(4), [most, setMost] = useState(5), [valid, setValid] = useState(90);
  const [chosen, setChosen] = useState<string[]>([]), [read, setRead] = useState(false), [error, setError] = useState("");
  const barred = rows.find(([, note]) => note.barred)?.[1].barred;
  const picked = fit.filter(([row]) => chosen.includes(row.id));
  // A cloud service knows no restore point; the server checks that the page said so.
  const cloud = (row: System) => row.kind === "cloud" && row.via === "api";
  // What the person reads: the lines of the task at each chosen system; systems with the same lines share one block.
  const shown = [...picked.reduce((all, [row, note]) => { const key = JSON.stringify([note.commands, note.senders]);
    return all.set(key, [...(all.get(key) ?? []), [row, note] as const]); }, new Map<string, (readonly [System, Note])[]>()).values()];
  const header = <h2 id="infra-standing-title">{tr("Dauerfreigabe")}: {name}</h2>;
  const fixed = (kennung: string) => <><h3>{tr("Das steht fest")}</h3>
    <ul className="infra-fixed">{standingFixed.map(text => <li key={text}><span aria-hidden="true">✓</span>{tr(text).replace("…", kennung)}</li>)}</ul></>;
  const send = (fn: () => Promise<unknown>) => void act(async () => { setError(""); try { await fn(); } catch (e) { setError((e as Error).message); throw e; } });
  const give = () => send(async () => {
    await api("/infrastructure/standing", { guide: name, content: Object.fromEntries(picked.map(([row, note]) => [row.id, note.hash])), read,
      incident, valid_days: valid, ...(incident ? {} : { days, from, to, most, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
      without_restore: picked.filter(([row]) => cloud(row)).map(([row]) => row.id) });
    setGiving(false);
  });
  const toggle = (list: number[], value: number) => list.includes(value) ? list.filter(item => item !== value) : [...list, value];
  if (held && !giving) {
    const [kind, word] = standingStates[held.state];
    return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-standing-title" onClose={close}>
      <div className="infra-sheet">{header}
        <div className="infra-sheet-body">
          <p>{stopped ? <Status kind="bad">{tr("Not-Aus ist an")}</Status> : <Status kind={kind}>{tr(word)}</Status>} <span className="muted">{tr("gilt bis")} {new Date(held.until).toLocaleDateString(locale(), { dateStyle: "medium" })} · {tr("erteilt von")} {held.granted_name} {when(held.granted)}</span></p>
          {held.state === "resting" && <p className="infra-text">{tr("Seit")} {when(held.resting!)}: {tr(held.resting_detail)}. {tr("Lumen ändert mit dieser Dauerfreigabe nichts mehr, bis du sie wieder aufnimmst.")}</p>}
          {held.state === "lapsed" && <p className="infra-text">{tr("Die Aufgabe wurde geändert. Die Dauerfreigabe gilt nicht mehr; erteile sie für den neuen Inhalt neu.")}</p>}
          <div className="infra-set">{[["Wann", held.when], ["Wie viel", held.how_many],
            ["Wo", held.systems.map(id => rows.find(([row]) => row.id === id)?.[0].name ?? tr("entferntes System")).join(", ")],
            ["Läufe", held.runs ? `${held.runs} · ${tr("zuletzt")} ${when(held.last!)}` : tr("noch keiner")],
            ...(held.senders?.length ? [["Nach Mails von", held.senders.join(", ")]] : []),
            ...(held.no_restore?.length ? [["Ohne Sicherungspunkt", held.no_restore.map(id => rows.find(([row]) => row.id === id)?.[0].name ?? tr("entferntes System")).join(", ")]] : [])].map(([label, text]) =>
            <div key={label} className="infra-set-row"><div><strong>{tr(label)}</strong><small>{tr(text)}</small></div></div>)}</div>
          {fixed(held.kennung)}
          {error && <p className="error" role="alert">{error}</p>}
        </div>
        <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Schließen")}</button>
          <button type="button" data-need="manage" className="secondary infra-revoke" disabled={busy} onClick={() => send(async () => { await api(`/infrastructure/standing/${held.id}`, undefined, "DELETE"); dialog.current?.close(); })}>{tr("Widerrufen")}</button>
          {held.state === "resting" && <button type="button" data-need="manage" className="primary" disabled={busy || stopped} onClick={() => send(() => api(`/infrastructure/standing/${held.id}/resume`, {}))}>{tr("Wieder aufnehmen")}</button>}
          {["lapsed", "expired"].includes(held.state) && <button type="button" data-need="manage" className="primary" disabled={busy} onClick={() => setGiving(true)}>{tr("Neu erteilen")} …</button>}</footer>
      </div>
    </dialog>;
  }
  const ready = !barred && read && picked.length > 0 && (incident || days.length > 0);
  return <dialog ref={dialog} className="infra-dialog" aria-labelledby="infra-standing-title" onClose={close}>
    <div className="infra-sheet">{header}
      <div className="infra-sheet-body">
        <p className="muted">{tr("Mit einer Dauerfreigabe erlaubst du einmal viele Läufe. Lumen führt die Aufgabe dann allein aus, aber nur in diesen Grenzen.")}</p>
        <p className="infra-limit dashed">{tr("Das ist eine bewusste Lockerung: Ohne Dauerfreigabe ändert Lumen nichts ohne deine Erlaubnis für genau diesen einen Vorschlag.")}</p>
        {barred ? <p className="error" role="alert">{tr(barred)}</p> : <>
        <div className="infra-set">
          <div className="infra-set-row"><div><strong>{tr("Wann")}</strong></div>
            <select aria-label={tr("Wann")} value={incident ? "incident" : "window"} onChange={e => setIncident(e.target.value === "incident")}>
              <option value="window">{tr("in einem Fenster")}</option><option value="incident">{tr("bei einem Störfall")}</option></select></div>
          {!incident && <div className="infra-set-row infra-window"><div><strong>{tr("Fenster")}</strong><small>{tr("Zu Beginn jedes Fensters startet Lumen die Aufgabe an den gewählten Systemen.")}</small></div>
            <div className="infra-days" role="group" aria-label={tr("Tage")}>{weekdays.map(([day, label]) =>
              <button key={day} type="button" aria-pressed={days.includes(day)} onClick={() => setDays(toggle(days, day))}>{tr(label)}</button>)}</div>
            <label>{tr("von")} <select value={from} onChange={e => { const next = Number(e.target.value); setFrom(next); if (to <= next) setTo(next + 1); }}>
              {Array.from({ length: 24 }, (_, hour) => <option key={hour} value={hour}>{hour} {tr("Uhr")}</option>)}</select></label>
            <label>{tr("bis")} <select value={to} onChange={e => setTo(Number(e.target.value))}>
              {Array.from({ length: 24 - from }, (_, index) => from + 1 + index).map(hour => <option key={hour} value={hour}>{hour} {tr("Uhr")}</option>)}</select></label></div>}
          <div className="infra-set-row"><div><strong>{tr("Wie viel")}</strong><small>{tr(incident ? "höchstens 1 Mal je Dienst in 24 Stunden" : "ein System zur Zeit")}</small></div>
            {!incident && <select aria-label={tr("Wie viel")} value={most} onChange={e => setMost(Number(e.target.value))}>
              {[1, 3, 5, 10].map(count => <option key={count} value={count}>{tr("höchstens")} {count} {tr("je Fenster")}</option>)}</select>}</div>
          <div className="infra-set-row"><div><strong>{tr("Gilt")}</strong><small>{tr("Danach fragt Lumen wieder jedes Mal, bis du sie neu erteilst.")}</small></div>
            <select aria-label={tr("Gilt")} value={valid} onChange={e => setValid(Number(e.target.value))}><option value={90}>{tr("90 Tage")}</option><option value={30}>{tr("30 Tage")}</option></select></div></div>
        <h3>{tr("Wo?")} <small className="muted">{tr("nur Systeme auf „mit Erlaubnis ändern“, für die die Aufgabe freigegeben ist")}</small></h3>
        {fit.length ? <div className="infra-pick">{fit.map(([row]) => <label key={row.id} className="infra-opt"><input type="checkbox" checked={chosen.includes(row.id)}
          onChange={e => { setRead(false); setChosen(e.target.checked ? [...chosen, row.id] : chosen.filter(id => id !== row.id)); }}/>{row.name}</label>)}</div>
          : <p className="muted">{tr("Kein System steht auf „mit Erlaubnis ändern“ und hat diese Aufgabe freigegeben.")}</p>}
        {shown.length > 0 && <><h3>{tr("Inhalt der Aufgabe")}</h3>
          {shown.map(group => <div key={group[0][0].id}><p className="muted">{group.map(([row]) => row.name).join(", ")}</p>
            {group.some(([row]) => cloud(row)) && <p className="infra-text">{group.filter(([row]) => cloud(row)).map(([row]) => row.name).join(", ")}: {tr("Cloud-Dienst ohne Sicherungspunkt: Eine Änderung nimmt nur der Rückweg zurück.")}</p>}
            {!!group[0][1].senders?.length && <p className="infra-text">{tr("Nennt als Absender")}: {group[0][1].senders.join(", ")}</p>}
            <ol className="infra-steps">{(group[0][1].commands ?? []).map((line, index) => <li key={index}><div><code className="infra-cmd">{line.command}</code></div>
              <span className={"infra-kind" + (line.kind === "changes" ? " changes" : "")}>{tr(line.kind === "changes" ? "ändert" : "liest nur")}</span></li>)}</ol></div>)}</>}
        {fixed("…")}
        <label className="infra-opt infra-read"><input type="checkbox" checked={read} disabled={!picked.length} onChange={e => setRead(e.target.checked)}/>{tr("Ich habe den Inhalt der Aufgabe gelesen.")}</label>
        </>}
        {error && <p className="error" role="alert">{error}</p>}
      </div>
      <footer><button type="button" className="secondary" onClick={() => held ? setGiving(false) : dialog.current?.close()}>{tr("Abbrechen")}</button>
        {!barred && <button type="button" data-need="manage" className="primary" disabled={busy || !ready} onClick={give}>{tr("Dauerfreigabe erteilen")}</button>}</footer>
    </div>
  </dialog>;
}

function DraftGuide({ systems, chosen, close, start }: { systems: System[]; chosen: string[]; close: () => void; start: (purpose: string, on: System[], template: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), [purpose, setPurpose] = useState(tr("Zustand prüfen")), [picked, setPicked] = useState(chosen), [from, setFrom] = useState("");
  const on = systems.filter(row => picked.includes(row.id)), template = templates.find(row => row.id === from), name = template ? template.name : purpose.trim();
  // The ready-made tasks by how often they usually run; what may change something stands apart.
  const groups = ([["Täglich", row => !row.changes && row.every === "daily"], ["Wöchentlich", row => !row.changes && row.every === "weekly"],
    ["Ändert, nur mit deiner Erlaubnis", row => row.changes], ["Selten", row => !row.changes && !["daily", "weekly"].includes(row.every)]] as [string, (row: Template) => boolean][])
    .map(([label, belongs]) => [label, templates.filter(belongs)] as const).filter(([, rows]) => rows.length);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="infra-dialog small" aria-labelledby="infra-draft-title" onClose={close}>
    <form onSubmit={e => { e.preventDefault(); if (name && on.length) start(name, on, from); }}>
      <h2 id="infra-draft-title">{tr("Neue Aufgabe")}</h2>
      <p className="muted">{tr("Lumen liest die Doku des Herstellers und legt die Aufgabe als Notiz an. Sie gilt erst, wenn du sie freigibst.")}</p>
      <label>{tr("Vorlage")}<select value={from} onChange={e => setFrom(e.target.value)}>
        <option value="">{tr("Eigene Aufgabe beschreiben")}</option>
        {groups.map(([label, rows]) => <optgroup key={label} label={tr(label)}>{rows.map(row => <option key={row.id} value={row.id}>{tr(row.name)}</option>)}</optgroup>)}</select></label>
      {template ? <p className="infra-card">{tr(template.goal)}<small>{tr(template.changes ? "Ändert etwas: Lumen schlägt vor, ausgeführt wird erst mit deiner Erlaubnis." : "Liest nur.")}
        {template.every && ` ${tr("Üblich")}: ${tr(rhythms[template.every][0])}.`}</small></p>
        : <label>{tr("Wofür soll die Aufgabe sein?")}<input value={purpose} maxLength={120} required onChange={e => setPurpose(e.target.value)}/></label>}
      {systems.length > 1 && <fieldset className="infra-choose"><legend>{tr("Für welche Systeme?")}</legend>
        {systems.map(row => <label key={row.id}><input type="checkbox" checked={picked.includes(row.id)} onChange={e => setPicked(e.target.checked ? [...picked, row.id] : picked.filter(id => id !== row.id))}/>{row.name}</label>)}</fieldset>}
      <footer><button type="button" className="secondary" onClick={() => dialog.current?.close()}>{tr("Abbrechen")}</button>
        <button className="primary" disabled={!name || !on.length}>{tr("Entwerfen lassen")}</button></footer>
    </form>
  </dialog>;
}

// `unverified`: a web interface with a certificate no authority vouches for; its fingerprint can be held fast.
type Found = { way: "ssh" | "api"; port: number; origin: string; approved: boolean; state: "open" | "closed" | "untrusted" | "unverified" | "unapproved"; detail: string; certificate?: string | null };
const usable = (row: Pick<Found, "state">) => row.state === "open" || row.state === "unverified";
type Probe = { host: string; user: string | null; name: string; ways: Found[] };
// What answered in a searched network; each device then goes through the same steps as a single address.
type Scan = { range: string; asked: number; found: { address: string; ways: Pick<Found, "way" | "port" | "state" | "detail" | "certificate">[] }[] };
// The first call of a web interface entered with a token: the page the look already read.
const startCall = { id: "start", title: "Startseite lesen", method: "GET", path: "/" };

/** Add a system in one dialog: the address, what answers there, the access, getting to know it.
 *  The server looks and decides what may be reached; a remote MCP connection is the other way in. */
function AddSystem({ state, canCreate, task, reload, adopt, close, dirty }: { state: State; canCreate: boolean; task: Task | null;
  reload: () => Promise<State | undefined>; adopt: (task: Task, asked: string) => void; close: (id?: string) => void; dirty?: (value: boolean) => void }) {
  const dialog = useRef<HTMLDialogElement>(null), unused = useRef(""), learning = useRef(""), switched = useRef(false);
  // The service access this dialog made for the system being added, without its key.
  const own = useRef<Record<string, unknown> | null>(null);
  const [step, setStep] = useState(0), [mcp, setMcp] = useState(!state.can_add_ssh), [address, setAddress] = useState(""), [found, setFound] = useState<Probe | null>(null),
    [picked, setPicked] = useState(-1), [name, setName] = useState(""), [kind, setKind] = useState("server"), [location, setLocation] = useState(""),
    [user, setUser] = useState(""), [share, setShare] = useState(true), [grouped, setGrouped] = useState(false), [source, setSource] = useState(false),
    [scanning, setScanning] = useState(false), [range, setRange] = useState(state.ranges[0] ?? ""), [fresh, setFresh] = useState(""), [seen, setSeen] = useState<Scan | null>(null),
    [chosen, setChosen] = useState<string[]>([]), [queue, setQueue] = useState<string[]>([]), [access, setAccess] = useState<Access | null>(null), [service, setService] = useState(""),
    [token, setToken] = useState(""), [connection, setConnection] = useState(state.connections[0]?.id ?? ""), [entered, setEntered] = useState(""),
    [busy, setBusy] = useState(false), [error, setError] = useState(""), [copied, setCopied] = useState(""), [asked, setAsked] = useState(false), [product, setProduct] = useState(""),
    // How a new token is sent to a web interface, and the first reading call the person approves with it.
    [sent, setSent] = useState<"bearer" | "api_key" | "token_pair" | "client_credentials">("bearer"),
    // A sign-in before each call: its address and scope, and the targets the server may reach.
    [signInUrl, setSignInUrl] = useState(""), [scope, setScope] = useState(""), [targets, setTargets] = useState<string[] | null>(null), [header, setHeader] = useState("X-API-KEY"), [tokenId, setTokenId] = useState(""), [prefix, setPrefix] = useState("Token"), [lead, setLead] = useState(""), [first, setFirst] = useState("/"),
    // The access is a Lesezugang: Lumen reads through it without tasks, and the first check runs at once.
    [readOnly, setReadOnly] = useState(false), [checked, setChecked] = useState<Account | null>(null),
    // The conversation „Lumen fragen“ started here.
    [helped, setHelped] = useState<Task | null>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  // Typed and not yet a system: a link that takes the page takes it along (the phone app shows one view).
  const typedHere = !entered && Boolean(address.trim() || product.trim() || token);
  useEffect(() => { dirty?.(typedHere); return () => dirty?.(false); }, [typedHere]);
  const answering = !!helped && !terminal(helped.state);
  useEffect(() => {
    if (!helped || !answering) return;
    const controller = new AbortController(); let fetching = false;
    const timer = setInterval(async () => {
      if (fetching || document.hidden) return;
      fetching = true;
      try { const next = await request<Task>("/tasks/" + helped.id, undefined, undefined, controller.signal); if (!controller.signal.aborted) setHelped(next); }
      catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
      finally { fetching = false; }
    }, 1500);
    return () => { controller.abort(); clearInterval(timer); };
  }, [helped?.id, answering]);
  useWoken(helped, setHelped);
  // An access that was made but not entered as a system is dropped again.
  const drop = () => { if (unused.current) void api("/infrastructure/accesses/" + unused.current, undefined, "DELETE").catch(() => undefined); unused.current = ""; setAccess(null); setChecked(null); };
  const way = found?.ways[picked], matching = way?.way === "api" ? state.services.filter(row => row.origin === way.origin) : [];
  const stored = matching.find(row => row.id === service), approve = !!way && state.admin && !way.approved;
  // The group of a location has a key as soon as one of its SSH systems was entered with it.
  const place = location.trim(), group = grouped && !!place, known = state.systems.some(row => row.ssh?.group === place);
  const system = state.systems.find(row => row.id === entered), learned = task?.id === learning.current ? task : null;
  const drafts = system && learned && terminal(learned.state) ? awaiting(system).filter(note => !note.problem) : [];
  // A copy button stands apart from the text and says what it did; `copied` names the last one used.
  const copy = (text: string, what = "text") => { void navigator.clipboard?.writeText(text); setCopied(what); };
  const copyable = (text: string, what: string, label: string, main = false) => <div className="infra-copy"><code className="infra-cmd">{text}</code>
    <button type="button" className={main ? "primary" : "secondary"} onClick={() => copy(text, what)}>{tr(copied === what ? "In der Zwischenablage" : label)}</button></div>;
  // Entering the key is the person's own act on the system, signed in as the access's user: one command with the
  // real key that makes the folder, appends the key and sets the rights. A key never contains a quote; if it did,
  // only the key is offered.
  // Where the key goes on a system without such a shell, and how a web interface takes a token, is an ordinary
  // question to Lumen about the vendor's documentation, with what the dialog knows; the system itself is not reached.
  // What the system says of itself (`way.detail`) is foreign data: it is shown beside the field and never sent as the
  // person's words. The conversation is her own, outside the Bestand (`request`), and no turn of the Lumen column.
  const help = (who: string) => act(async () => {
    const web = way?.way === "api", named = product.trim();
    const facts = [`${tr("Art")}: ${tr(kinds[kind])}`, named && `${tr("Hersteller und Produkt")}: ${named}`, !web && `${tr("Benutzer auf dem System")}: ${who}`];
    const asked = tr(web ? "Ich will ein System über seine Web-Schnittstelle erfassen. Erkläre mir aus der aktuellen Doku des Herstellers, wie ich dort einen Zugang nur zum Lesen anlege, wie er gesendet wird und welcher lesende Aufruf mit JSON-Antwort sich als erster eignet (Methode und Pfad). Im Dialog wähle ich unter „So wird der Token gesendet“ zwischen „Als Bearer-Token“ (Authorization: Bearer und der Token), „In einer eigenen Kopfzeile“ mit „Name der Kopfzeile“ (jeder Name, auch Authorization) und, falls nötig, „Text vor dem Token“ (steht unverändert direkt vor dem Token, samt Leerzeichen und Zeichen wie =), „Als Kennung mit Secret“ (Authorization: ein Wort, dann Kennung:Secret) oder „Anwendungs-ID + Geheimnis“ (OAuth 2.0 client credentials: Lumen holt vor dem Aufruf selbst ein Token bei der „Adresse der Anmeldung“, auf Wunsch mit einem „Umfang“, und sendet es als Bearer-Token). Sag am Ende kurz, was ich wähle und eintrage: den Namen der Kopfzeile, den genauen Text vor dem Token, welcher Teil allein in das Token-Feld gehört, bei einer Anmeldung deren Adresse und Umfang und den ersten Aufruf. Erkennst du das Produkt nicht sicher, sag mir, dass ich Hersteller und Produkt im Feld eintragen und noch einmal fragen kann. Das System ist noch nicht eingetragen: Rufe es nicht auf und führe nichts aus. Nenne die gelesenen Seiten."
      : "Ich will ein System über SSH erfassen und dafür Lumens öffentlichen Schlüssel dort eintragen. Der fertige Befehl für Unix-artige Systeme passt dort nicht. Erkläre mir aus der aktuellen Doku des Herstellers Schritt für Schritt, wo ich für den genannten Benutzer einen öffentlichen SSH-Schlüssel hinterlege, schreibe „<Schlüssel>“ dort, wo der Schlüssel hingehört, und sag, wie das System seinen Host-Schlüssel anzeigt. Erkennst du das Produkt nicht sicher, sag mir, dass ich Hersteller und Produkt im Feld eintragen und noch einmal fragen kann. Das System ist noch nicht eingetragen: Rufe es nicht auf und führe nichts aus. Nenne die gelesenen Seiten.");
    setHelped(await request<Task>("/tasks", { kind: "assistant", idempotency_key: crypto.randomUUID(), prompt: [asked, ...facts.filter(Boolean)].join("\n") }));
  });
  // What Lumen found in the vendor's documentation, shown where it was asked, with what waits for her there. The
  // whole conversation opens in a tab of its own so that nothing typed here is lost.
  const told = helped && <>{answering && (helped.state === "waiting_approval" || waitsForProvider(helped) ? <p role="status">{tr(stateLabel(helped))}</p>
      : <p role="status" className="infra-working"><LumenHalo active size={18}/>{tr("Lumen arbeitet")} …</p>)}
    <p className="infra-bar"><a className="secondary" href={presentationLink(`/?app=conversations&task=${helped.id}`)} target="_blank" rel="noopener noreferrer">{tr("Gespräch öffnen")}</a></p>
    {helped.error && <p className="error" role="alert">{tr(helped.error)}</p>}
    {helped.result && <Answer text={helped.result}/>}
    <Shortened task={helped}/>
    <RunCards task={helped} writable={canCreate} navigation={false}/></>;
  const ask = (who: string) => canCreate && <><div className="infra-big"><input value={product} maxLength={120} aria-label={tr("Produkt, wenn du es kennst")} placeholder={tr("Produkt, wenn du es kennst")} onChange={e => setProduct(e.target.value)}/>
    <button type="button" className="secondary" disabled={busy || answering} onClick={() => help(who)}>{tr("Lumen fragen")}</button></div>
    {way?.detail && <p className="muted infra-sources">{tr(way.detail)}</p>}</>;
  // Only the name of a header of its own, without colon or value; the server refuses those the request sets itself.
  const headed = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(header.trim()), call = first.trim();
  const signsIn = sent === "client_credentials";
  const loadTargets = async () => setTargets((await api<{ origin: string }[]>("/services/origins")).map(row => row.origin));
  useEffect(() => { if (signsIn) void loadTargets().catch((e: Error) => setError(e.message)); }, [signsIn]);
  // A sign-in on the system itself is allowed with the system, by the checkbox above.
  const shut = signsIn ? missingSignIn(signInUrl, targets && (approve && share && way ? [...targets, way.origin] : targets)) : "";
  const tokenReady = token.length >= 8 && call.startsWith("/") && (sent !== "api_key" || headed && /^[ -~]*$/.test(lead)) && (sent !== "token_pair" || !!tokenId.trim())
    && (!signsIn || !!tokenId.trim() && !!signInAddress(signInUrl) && !shut);
  // What was entered about the key, as the service access takes it.
  const keyed = () => ({ token_secret: token, auth: sent, ...(sent === "api_key" ? { header: header.trim(), lead } : {}), ...(sent === "token_pair" ? { prefix: prefix.trim(), token_id: tokenId.trim() } : {}),
    ...(signsIn ? { token_id: tokenId.trim(), token_url: signInAddress(signInUrl), scope: scope.trim() } : {}) });
  // Asked when the system is added, and again where it did not accept the key; there nothing is required, since the
  // dialog's own button approves what Lumen drafted.
  const keyFields = (first: boolean) => {
    // A refused key is not kept on the page, and the dialog's button waits for it: said where it goes.
    const again = !first && token.length < 8 && <p className="muted infra-sources">{tr(signsIn ? "Bitte das Geheimnis neu eingeben." : "Bitte den Token neu eingeben.")}</p>;
    return <>
          {!signsIn && <><label>{tr("Zugangstoken einfügen")}<input type="password" value={token} maxLength={4000} required={first} autoFocus={first && !switched.current} autoComplete="off" placeholder={tr("Token des Lesekontos")} onChange={e => setToken(e.target.value)}/></label>
          {again}
          <p className="muted infra-sources">{tr("Lumen legt den Token verschlüsselt als Dienstzugang ab und zeigt ihn danach nie wieder an. Aufträge dürfen ihn benutzen. Ein Konto, das nur lesen darf, genügt.")}</p></>}
          <div className="infra-fields">
            {/* The token field comes and goes with the choice: coming back it must not take the focus from the list. */}
            <label>{tr("So wird der Token gesendet")}<select value={sent} onChange={e => { switched.current = true; setSent(e.target.value as typeof sent); }}>
              <option value="bearer">{tr("Als Bearer-Token (üblich)")}</option><option value="api_key">{tr("In einer eigenen Kopfzeile")}</option><option value="token_pair">{tr("Als Kennung mit Secret")}</option>
              <option value="client_credentials">{tr("Anwendungs-ID + Geheimnis")}</option></select></label>
            {sent === "api_key" && <label>{tr("Name der Kopfzeile")}<input value={header} maxLength={64} required={first} autoCapitalize="none" spellCheck={false} onChange={e => setHeader(e.target.value)}/></label>}
            {sent === "token_pair" && <label>{tr("Kennung")}<input value={tokenId} maxLength={200} required={first} autoCapitalize="none" spellCheck={false} autoComplete="off" onChange={e => setTokenId(e.target.value)}/></label>}
          </div>
          {sent === "api_key" && <>
            {!headed && <p className="muted infra-sources">{tr("Nur der Name ohne Doppelpunkt, zum Beispiel Authorization oder X-API-KEY.")}</p>}
            <label>{tr("Text vor dem Token (falls nötig)")}<input value={lead} maxLength={4000} autoCapitalize="none" spellCheck={false} autoComplete="off" onChange={e => setLead(e.target.value)}/></label>
            {!/^[ -~]*$/.test(lead) && <p className="muted infra-sources">{tr("Im Text steht ein Zeichen, das sich nicht senden lässt, etwa ein typografisches Anführungszeichen oder ein geschütztes Leerzeichen. Tippe den Text neu.")}</p>}
            <p className="muted infra-sources">{tr("Steht in der Doku „Authorization: Token abc123“, ist „Authorization“ der Name und „Token “ mit dem Leerzeichen der Text davor. So wird gesendet:")}</p>
            <code className="infra-cmd">{header.trim()}: {lead}••••••</code>
          </>}
          {sent === "token_pair" && <label>{tr("Wort vor Kennung und Secret")}<input value={prefix} maxLength={30} required={first} autoCapitalize="none" spellCheck={false} onChange={e => setPrefix(e.target.value)}/></label>}
          {signsIn && <>
            <div className="infra-fields">
              <label>{tr("Anwendungs-ID")}<input value={tokenId} maxLength={4000} required={first} autoCapitalize="none" spellCheck={false} autoComplete="off" onChange={e => setTokenId(e.target.value)}/></label>
              <div><label>{tr("Geheimnis")}<input type="password" value={token} maxLength={4000} required={first} autoComplete="off" onChange={e => setToken(e.target.value)}/></label>{again}</div>
            </div>
            <SignInFields url={signInUrl} setUrl={setSignInUrl} scope={scope} setScope={setScope} required={first}>
              {/* In a box of its own, so that the dialog does not stretch the button to its whole width. */}
              {shut && <div><AllowAddresses missing={[shut]} mayAllow={state.admin} busy={busy} allow={() => void act(async () => { await api("/services/origins", { origin: shut }); await loadTargets(); })} recheck={() => void act(loadTargets)}/></div>}
            </SignInFields>
            <p className="muted infra-sources">{tr("Lumen holt vor einem Aufruf mit ID und Geheimnis ein Token bei der Adresse der Anmeldung. Beides liegt verschlüsselt im Dienstzugang; das Geheimnis wird danach nie wieder angezeigt. Aufträge dürfen den Zugang benutzen. Eine Anwendung, die nur lesen darf, genügt.")}</p>
          </>}
    </>;
  };
  const keyBlock = (key: string, who: string) => <>
    <p className="infra-text">{tr("Das machst du selbst, auf dem System: Melde dich dort an als")} <strong>{who}</strong>{tr(", füge diesen Befehl ein und bestätige ihn. Er trägt den Schlüssel in ~/.ssh/authorized_keys ein.")}</p>
    {install(key) && copyable(install(key), "install", "Befehl kopieren", true)}
    <p className="muted infra-sources">{tr("Der Befehl passt für Linux, BSD, macOS und ähnliche Systeme.")}</p>
    <details className="infra-more"><summary>{tr("Anderes System?")}</summary>
      <p className="muted infra-sources">{tr("Windows, Firewalls, Switches und andere Geräte legen den Schlüssel woanders ab, oft in ihrer Weboberfläche. Lumen liest die Doku des Herstellers und erklärt, wo er dort hingehört. Das System ruft es dabei nicht auf.")}</p>
      {copyable(key, "key", "Schlüssel kopieren")}
      {ask(who)}{told}</details></>;
  const lines = (rows: Command[]) => <ol className="infra-steps">{rows.map((line, index) => <li key={index}><code className="infra-cmd">{line.command}</code>
    <span className={"infra-kind" + (line.kind === "changes" ? " changes" : "")}>{tr(line.kind === "changes" ? "ändert · System steht auf nur lesen" : "liest nur")}</span></li>)}</ol>;
  const readerBox = <label className="infra-opt"><input type="checkbox" checked={readOnly} onChange={e => setReadOnly(e.target.checked)}/>
    <span><strong>{tr("Als Lesezugang eintragen")}</strong><small>{tr(way?.way === "api"
      ? "Lumen liest darüber, was es braucht, ohne dass du jedes Lesen freigibst, und sendet nur GET und HEAD. Dass der Token nur lesen kann, sagst du; seine Rechte prüft der Server nicht. Richte ihn so ein, dass er nichts ändern kann."
      : "Lumen liest darüber, was es braucht, ohne dass du jedes Lesen freigibst. Der Server prüft, dass das Konto nicht root ist und über sudo nichts ohne Passwort darf, und zeigt dir seine Unix-Gruppen. Was es sonst ändern kann, begrenzt nur das Konto selbst: Richte es so ein, dass es nichts ändern kann.")}</small></span></label>;
  const fields = <><label>{tr("Name")}<input value={name} maxLength={80} required onChange={e => setName(e.target.value)}/></label>
    <div className="infra-fields">
      <label>{tr("Art")}<select value={kind} onChange={e => setKind(e.target.value)}>{Object.entries(kinds).map(([id, label]) => <option key={id} value={id}>{tr(label)}</option>)}</select></label>
      <label>{tr("Standort")}<input value={location} maxLength={80} onChange={e => setLocation(e.target.value)}/></label>
    </div>
    <label>{tr("Hersteller und Produkt (falls bekannt)")}<input value={product} maxLength={120} onChange={e => setProduct(e.target.value)}/></label></>;
  async function act(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const look = (where = address) => act(async () => {
    const next = await api<Probe>("/infrastructure/probe", { address: where.trim() });
    setFound(next); setName(next.name); setUser(next.user ?? ""); setPicked(next.ways.findIndex(usable)); setCopied(""); setAsked(false); setStep(1);
  });
  // One system is done: the dialog closes, or goes on with the next device of a search.
  const leave = (id?: string) => {
    if (!queue.length) { dialog.current?.close(id); return; }
    unused.current = ""; learning.current = ""; own.current = null; setHelped(null); setProduct(""); setAccess(null); setToken(""); setService(""); setSource(false); setError("");
    setQueue(queue.slice(1)); setAddress(queue[0]); setStep(0);
    void look(queue[0]);
  };
  const search = () => act(async () => {
    let where = range;
    if (!where) {
      where = fresh.trim();
      await api("/services/origins", { origin: "scan://" + where });
      await reload(); setRange(where); setFresh("");
    }
    const next = await api<Scan>("/infrastructure/scan", { range: where });
    setSeen(next); setChosen(next.found.filter(row => row.ways.some(usable)).map(row => row.address));
  });
  const enter = (body: object) => act(async () => {
    const saved = await api<{ id: string }>("/infrastructure/systems", { name: name.trim(), kind, location: location.trim(), ...(source && !mcp ? { source: true } : {}), ...body });
    unused.current = ""; setEntered(saved.id);
    if (!canCreate || mcp) { await reload(); leave(saved.id); return; }
    // Getting to know the system is an ordinary Lumen request; its steps show here and in the Lumen column.
    const next = await api<Task>("/infrastructure/tasks", { order: "system-kennenlernen", idempotency_key: crypto.randomUUID(), systems: [saved.id], ...(product.trim() ? { prompt: product.trim() } : {}) });
    learning.current = next.id; adopt(next, `${tr(readOnly ? "Lerne das System kennen und prüfe es" : "Lerne das System kennen")}: ${name.trim()}`); setStep(3); await reload();
  });
  const connect = () => {
    if (!way) return;
    const target = async () => { if (approve && share) await api("/services/origins", { origin: way.origin }); };
    if (way.way === "ssh" && !access) return act(async () => {
      await target();
      const made = await api<Access>("/infrastructure/accesses", { hostname: found!.host, port: way.port, user: user.trim(), ...(group ? { group: place } : {}) });
      unused.current = made.id; setAccess(made); setCopied("");
    });
    // A Lesezugang: the server first reads the account and shows it; the person enters it after seeing that.
    if (access && readOnly && !checked) return act(async () => setChecked(await api<Account>(`/infrastructure/accesses/${access.id}/check`, {})));
    if (access) return enter({ ssh: { access: access.id, fingerprint: access.fingerprint, ...(group ? { group: true } : {}) }, ...(readOnly ? { reader: true } : { intro: state.intro.hash }) });
    return act(async () => {
      let id = service;
      if (!stored) {
        await target();
        id = crypto.randomUUID();
        const access = { id, title: name.trim(), origin: way.origin, always_on: true, operations: [{ ...startCall, path: call }] };
        own.current = { ...access, revision: (await api<{ revision: number }>("/services", { ...access, ...keyed() })).revision };
        setService(id); setToken("");
      }
      const intro = (await reload())?.services.find(row => row.id === id)?.intro;
      await enter({ service_id: id, ...(readOnly ? { reader: true } : intro ? { intro: intro.hash } : {}), ...(way.certificate ? { pin: way.certificate } : {}) });
    });
  };
  const finish = () => act(async () => {
    for (const note of drafts) await api("/infrastructure/guides", { system_id: entered, note_id: note.id, hash: note.hash });
    // A source is read in once its guides hold; after that only when a guide was just approved for it. Over a
    // Lesezugang the first check already read it in.
    if (source && canCreate && !readOnly && (step === 3 || drafts.length > 0)) {
      const next = await api<Task>("/infrastructure/tasks", { order: "bestand-einlesen", systems: [entered], idempotency_key: crypto.randomUUID() });
      learning.current = next.id; adopt(next, `${tr("Lies ein, was darunter liegt")}: ${name.trim()}`); setStep(4); await reload();
      return;
    }
    await reload(); leave(entered);
  });
  const back = () => { setError(""); drop(); if (step === 2) setStep(1); else { setStep(0); setMcp(!state.can_add_ssh); } };
  const head = (title: string, at = 0) => <div className="infra-bar"><h2 id="infra-add-title">{tr(title)}</h2>
    {at > 0 && <span className="infra-dots" role="img" aria-label={`${tr("Schritt")} ${at} ${tr("von")} ${source && !readOnly ? 4 : 3}`}>{(source && !readOnly ? [1, 2, 3, 4] : [1, 2, 3]).map(index => <i key={index} className={index <= at ? "on" : ""}/>)}</span>}</div>;
  const cancel = <>{queue.length > 0 && <button type="button" className="secondary infra-queue" disabled={busy} onClick={() => { drop(); leave(entered || undefined); }}>{tr("Überspringen")} · {tr("noch")} {queue.length}</button>}
    <button type="button" className="secondary" onClick={() => dialog.current?.close(entered || undefined)}>{tr("Abbrechen")}</button></>;
  const goBack = <button type="button" className="secondary" disabled={busy} onClick={back}>{tr("Zurück")}</button>;
  const failed = error && <p className="error" role="alert" ref={node => node?.scrollIntoView({ block: "nearest" })}>{error}</p>;
  const answer = (row: Found) => {
    const what = `${row.port} ${row.way === "ssh" ? "SSH" : tr("Web-Schnittstelle")}`;
    return row.state === "open" ? ["✓", `${what} ${tr("antwortet")}`, tr(row.detail)]
      : row.state === "closed" ? ["–", `${what} ${tr("antwortet nicht")}`, ""]
      : row.state === "unverified" ? ["!", `${what} ${tr("antwortet mit einem Zertifikat, das keine Stelle bestätigt")}`, tr("Du kannst es im nächsten Schritt vergleichen und festhalten.")]
      : row.state === "untrusted" ? ["!", `${what} ${tr("antwortet, aber nicht über HTTPS")}`, tr("So lässt sich die Web-Schnittstelle nicht benutzen.")]
      : ["!", `${what} ${tr("ist nicht freigegeben")}`, row.origin];
  };
  let body: ReactNode, submit: () => unknown, footer: ReactNode;
  if (mcp && step < 3) {
    submit = () => enter({ connection_id: connection });
    body = <>{head("Remote-MCP-Verbindung eintragen")}<div className="infra-sheet-body">
      {state.connections.length ? <>
        <label>{tr("Verbindung")}<select value={connection} onChange={e => setConnection(e.target.value)}>
          {state.connections.map(row => <option key={row.id} value={row.id}>{row.title} · {connectionPlace(row.origin)}</option>)}</select></label>
        {fields}
        <p className="muted infra-sources">{tr("Lumen nutzt deine Verbindung. Zugangsdaten gibst du hier nicht ein, und Lumen sieht sie nie.")}</p>
      </> : <p>{tr("Keine freie Verbindung. Lege zuerst unter Einstellungen → Dienstzugänge eine Remote-MCP-Verbindung zu dem System an.")} <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a></p>}
      {!state.can_add_ssh && <p className="muted infra-sources">{tr("Systeme über SSH oder Web-Schnittstelle trägst du im Browser ein.")}</p>}
      {failed}</div></>;
    footer = <>{state.can_add_ssh && goBack}{cancel}{state.connections.length > 0 && <button className="primary" disabled={busy || !name.trim() || !connection}>{tr("Eintragen")}</button>}</>;
  } else if (scanning && step === 0) {
    const way = (item: Scan["found"][number]["ways"][number]) => (item.way === "ssh" ? "SSH" : tr("Web-Schnittstelle"))
      + (item.state === "untrusted" ? ` (${tr("kein HTTPS")})` : item.state === "unverified" ? ` (${tr("Zertifikat zum Festhalten")})` : "") + (item.detail ? ` · ${tr(item.detail)}` : "");
    submit = seen && chosen.length ? () => { setQueue(chosen.slice(1)); setScanning(false); setSeen(null); setAddress(chosen[0]); void look(chosen[0]); } : search;
    body = <>{head("Netz durchsuchen")}<div className="infra-sheet-body">
      <label>{tr("Bereich")}<select value={range} onChange={e => { setRange(e.target.value); setSeen(null); setError(""); }}>
        {state.ranges.map(row => <option key={row} value={row}>{row}</option>)}<option value="">{tr("Anderen Bereich erlauben …")}</option></select></label>
      {!range && <><label>{tr("Neuer Bereich")}<input value={fresh} maxLength={18} required autoFocus spellCheck={false} placeholder="192.168.110.0/24" onChange={e => setFresh(e.target.value)}/></label>
        <p className="muted infra-sources">{tr("Damit erlaubst du als Verwalter, dass Lumen in diesem Netz sucht (höchstens 256 Adressen). Der Bereich steht danach bei den erlaubten Dienstzielen und lässt sich dort wieder entfernen.")}</p></>}
      <p className="muted infra-sources">{tr("Lumen fragt nur, welche Adressen antworten und auf welchem Weg: SSH auf 22, Web-Schnittstelle auf 443. Es meldet sich nirgends an.")}</p>
      {seen && (seen.found.length ? <fieldset className="infra-ways"><legend>{seen.found.length} {tr("von")} {seen.asked} {tr("Adressen antworten")}</legend>
        {seen.found.map(row => <label key={row.address} className="infra-opt">
          <input type="checkbox" checked={chosen.includes(row.address)} onChange={e => setChosen(e.target.checked ? [...chosen, row.address] : chosen.filter(item => item !== row.address))}/>
          <span>{row.address}<small>{row.ways.map(way).join(" · ")}</small></span></label>)}
        <p className="muted infra-sources">{tr("Jedes ausgewählte Gerät braucht danach noch einen Zugang; Lumen fragt je Gerät einmal danach.")}</p></fieldset>
        : <p>{tr("In diesem Bereich hat nichts geantwortet.")}</p>)}
      {failed}</div></>;
    footer = <><button type="button" className="secondary" disabled={busy} onClick={() => { setError(""); setScanning(false); setSeen(null); }}>{tr("Zurück")}</button>{cancel}
      <button className="primary" disabled={busy || (seen ? !chosen.length : !range && !fresh.trim())}>{tr(busy ? "Sucht …" : seen ? "Ausgewählte hinzufügen" : range ? "Suchen" : "Erlauben und suchen")}</button></>;
  } else if (step === 0) {
    submit = () => look();
    body = <>{head(source ? "Quelle verbinden" : "System hinzufügen")}<div className="infra-sheet-body">
      <p className="muted">{tr(source ? "Gib die Adresse der Quelle an: ein Cluster, eine Virtualisierung oder ein Cloud-Konto. Ein Lesezugang genügt; was darunter liegt, erscheint in der Liste."
        : "Gib an, was du hast. Lumen sieht lesend nach, was dort antwortet, und ändert nichts.")}</p>
      <div className="infra-big"><input value={address} maxLength={300} autoFocus autoCapitalize="none" spellCheck={false} aria-label={tr("Adresse")}
        placeholder={tr("Adresse, Name oder Link einfügen …")} onChange={e => setAddress(e.target.value)}/>
        <button className="primary" disabled={busy || !address.trim()}>{tr(busy ? "Sieht nach …" : "Nachsehen")}</button></div>
      <p className="muted infra-sources">{tr("Lumen fragt nur, ob dort SSH oder eine Web-Schnittstelle antwortet. Es meldet sich nirgends an.")}</p>
      {failed}
      {!source && <><h3>{tr("Oder viele auf einmal")}</h3>
      <button type="button" className="infra-door" onClick={() => { setError(""); setSource(true); }}><span><strong>{tr("Quelle verbinden")}</strong>
        <small>{tr("Ein Cluster, eine Virtualisierung oder ein Cloud-Konto. Ein Lesezugang, und alles darunter erscheint.")}</small></span><span aria-hidden="true">→</span></button>
      <button type="button" className="infra-door" disabled={!state.admin} onClick={() => { setError(""); setScanning(true); }}><span><strong>{tr("Netz durchsuchen")}</strong>
        <small>{tr(state.admin ? "Lumen sucht in einem Bereich, den du erlaubst, und zeigt eine Liste zum Ankreuzen." : "Nur für Verwalter: Die Serververwaltung legt fest, wo Lumen suchen darf.")}</small></span><span aria-hidden="true">→</span></button>
      <button type="button" className="infra-door" onClick={() => { setError(""); setMcp(true); }}><span><strong>{tr("Remote-MCP-Verbindung eintragen")}</strong>
        <small>{tr("Ein System, das du schon unter Einstellungen → Dienstzugänge als Remote-MCP-Verbindung angelegt hast.")}</small></span><span aria-hidden="true">→</span></button></>}
    </div></>;
    footer = <>{source && <button type="button" className="secondary" disabled={busy} onClick={() => { setError(""); setSource(false); }}>{tr("Zurück")}</button>}{cancel}</>;
  } else if (step === 1 && found) {
    const closed = found.ways.filter(row => row.state === "unapproved");
    submit = () => { setError(""); setService(found.ways[picked]?.way === "api" ? state.services.find(row => row.origin === found.ways[picked].origin)?.id ?? "" : ""); setStep(2); };
    body = <>{head("Lumen hat nachgesehen", 1)}<div className="infra-sheet-body">
      <ol className="infra-steps">{found.ways.map(row => { const [mark, text, detail] = answer(row);
        return <li key={row.origin}><span aria-hidden="true">{mark}</span><div><strong>{text}</strong>{detail && <small className="infra-text"> · {detail}</small>}</div></li>; })}</ol>
      {closed.length > 0 && <p className="muted infra-sources">{tr("Die Serververwaltung gibt Ziele unter Einstellungen → Dienstzugänge → Erlaubte Dienstziele frei. Erst danach sieht Lumen dort nach.")}
        {" "}<button type="button" className="infra-inline" onClick={() => copy(closed.map(row => row.origin).join("\n"), "origins")}>{tr(copied === "origins" ? "In der Zwischenablage" : closed.length === 1 ? "Eintrag kopieren" : "Einträge kopieren")}</button>
        {" "}<button type="button" className="infra-inline" disabled={busy || asked} onClick={() => void act(async () => { await api("/infrastructure/requests", { origins: closed.map(row => row.origin) }); setAsked(true); })}>{tr(asked ? "Angefragt" : "Freigabe anfragen")}</button>
        {asked && <> {tr("Die Serververwaltung hat eine Mitteilung bekommen. Sieh danach noch einmal nach.")}</>}</p>}
      {picked < 0 ? <p>{tr(closed.length ? "Solange kein Ziel freigegeben ist, kann Lumen dieses System nicht erfassen." : "Dort antwortet weder SSH noch eine Web-Schnittstelle, die Lumen benutzen kann. Prüfe die Adresse, oder nenne den Port mit, zum Beispiel adresse:8006.")}</p> : <>
        {fields}
        <fieldset className="infra-ways"><legend>{tr("Zugriff")}</legend>{found.ways.map((row, index) => usable(row) && <label key={row.origin} className="infra-opt">
          <input type="radio" name="way" checked={picked === index} onChange={() => setPicked(index)}/>
          <span>{tr(ways[row.way])}{row.port !== (row.way === "ssh" ? 22 : 443) && ` · Port ${row.port}`}{row.state === "unverified" && ` · ${tr("Zertifikat festhalten")}`}</span></label>)}</fieldset>
        <label className="infra-opt"><input type="checkbox" checked={source} onChange={e => setSource(e.target.checked)}/>
          <span>{tr("Das ist eine Quelle")}<small>{tr("Darunter liegen weitere Systeme, zum Beispiel Knoten, Dienste oder Speicher. Lumen liest sie mit ein.")}</small></span></label>
        <p className="muted infra-sources">{tr("Name, Art und Standort kannst du anpassen. Die Art prüft Lumen beim Kennenlernen und hält fest, was es erkennt.")}</p>
      </>}
      {failed}</div></>;
    footer = <>{goBack}{cancel}<button className="primary" disabled={busy || picked < 0 || !name.trim()}>{tr("Weiter")}</button></>;
  } else if (step === 2 && way) {
    const ssh = way.way === "ssh";
    submit = connect;
    body = <>{head("Zugang", 2)}<div className="infra-sheet-body">
      <p className="infra-card"><strong>{name.trim()}</strong> · {tr(kinds[kind])} · {tr(ways[way.way])} · {found!.host}</p>
      {approve && !access && !stored && <label className="infra-opt"><input type="checkbox" checked={share} onChange={e => setShare(e.target.checked)}/>
        <span><strong>{tr("Ziel freigeben")}:</strong> {way.origin}
          <small>{tr(ssh ? "Du bist Verwalter: Die Freigabe passiert hier mit. Dann dürfen auch andere Konten dieses Ziel erfassen; ohne Haken gilt es nur für dich."
            : "Du bist Verwalter: Die Freigabe passiert hier mit, nicht erst in den Einstellungen. Ohne sie erreicht Lumen die Web-Schnittstelle nicht.")}</small></span></label>}
      {ssh && !access && <>
        <label>{tr("Benutzer auf dem System")}<input value={user} maxLength={64} required autoFocus autoCapitalize="none" spellCheck={false} onChange={e => setUser(e.target.value)}/></label>
        <p className="muted infra-sources">{tr("Lumen benutzt einen eigenen Schlüssel und liest den Host-Schlüssel des Systems. Ein Passwort gibst du nirgends ein. Ein Konto, das nur lesen darf, genügt.")}</p>
        {readerBox}
        {place ? <fieldset className="infra-ways"><legend>{tr("Schlüssel")}</legend>
          <label className="infra-opt"><input type="radio" name="key" checked={!grouped} onChange={() => setGrouped(false)}/>
            <span>{tr("Schlüssel nur für dieses System")}<small>{tr("Am sichersten. Bei jedem weiteren System trägst du einen neuen ein.")}</small></span></label>
          <label className="infra-opt"><input type="radio" name="key" checked={grouped} onChange={() => setGrouped(true)}/>
            <span>{tr("Schlüssel für den Standort")} „{place}“<small>{tr(known ? "Der Standort hat schon einen Schlüssel. Ist er auf diesem System eingetragen, brauchst du dort nichts weiter zu tun."
              : "Einmal verteilen, dann brauchen weitere Systeme des Standorts keinen neuen Schlüssel. Wer ihn hat, erreicht alle Systeme des Standorts.")}</small></span></label></fieldset>
          : <p className="muted infra-sources">{tr("Mit einem Standort im Schritt davor kannst du einen Schlüssel für alle Systeme dort verwenden.")}</p>}
      </>}
      {access && <>
        <h3>1. {group ? `${tr("Schlüssel des Standorts")} „${place}“ ${tr("auf dem System eintragen")}` : tr("Lumens Schlüssel auf dem System eintragen")}</h3>
        {keyBlock(access.public_key, access.user)}
        <p className="muted infra-sources">{group && known && tr("Steht er dort schon, ist nichts zu tun.") + " "}{tr("Lumen trägt ihn nicht selbst ein: Es hat auf dem System noch keinen Zugang. Den privaten Schlüssel behält der Server; Lumen und du seht ihn nie.")}</p>
        <h3>2. {tr("Host-Schlüssel des Systems vergleichen")}</h3>
        <code className="infra-cmd">{access.fingerprint}</code>
        <p className="infra-text">{tr("So zeigt das System seine eigenen Schlüssel an. Eine der Zeilen muss mit der Zeichenfolge oben übereinstimmen:")}</p>
        {copyable(hostKeys, "host", "Befehl kopieren")}
        <p className="muted infra-sources">{tr("Lumen hält ihn fest und führt nichts aus, wenn das System später einen anderen zeigt.")}</p>
        {readOnly ? <><h3>3. {tr("Lesezugang")}</h3>
          {checked ? <p className="infra-card"><strong>{access.user}:</strong> {accountSaid(checked)}
            <small>{tr("Nicht root, über sudo nichts ohne Passwort. Sieh dir die Unix-Gruppen an: Was das Konto über sie ändern kann, begrenzt nur das Konto selbst. Mit „Als Lesezugang verbinden“ prüft Lumen das System gleich zum ersten Mal.")}</small></p>
            : <p className="infra-text">{tr("Mit „Eingetragen – prüfen“ liest Lumen Benutzer-ID und Unix-Gruppen des Kontos und prüft, dass es nicht root ist und über sudo nichts ohne Passwort darf. Du siehst das Ergebnis, bevor das System eingetragen wird.")}</p>}</>
          : <><h3>3. {tr("Erste Aufgabe")}: {tr(state.intro.title)}</h3>
          {lines(state.intro.commands)}
          <p className="muted infra-sources">{tr("Mit „Eingetragen – verbinden“ gibst du diese drei Lesebefehle frei. Damit erkennt Lumen Produkt und Version, liest die Doku des Herstellers und entwirft Steckbrief und eine Aufgabe „Zustand prüfen“.")}</p></>}
      </>}
      {!ssh && way.certificate && <>
        <h3>{tr("Zertifikat des Systems")}</h3>
        <code className="infra-cmd">{shownPin(way.certificate)}</code>
        <p className="muted infra-sources">{tr("Keine Stelle bestätigt dieses Zertifikat: Es ist selbst ausgestellt oder für einen anderen Namen. Vergleiche den Fingerabdruck (SHA-256) mit dem Gerät. Lumen hält ihn fest und sendet nichts, wenn das System später ein anderes zeigt.")}</p>
      </>}
      {!ssh && <>
        {matching.length > 0 && <label>{tr("Dienstzugang")}<select value={service} onChange={e => setService(e.target.value)}>
          {matching.map(row => <option key={row.id} value={row.id}>{row.title}</option>)}<option value="">{tr("Neuen Zugang mit Token anlegen")}</option></select></label>}
        {!stored && <>
          {keyFields(true)}
          <label>{tr("Erster lesender Aufruf (Pfad, der mit JSON antwortet)")}<input value={first} maxLength={200} required autoCapitalize="none" spellCheck={false} onChange={e => setFirst(e.target.value)}/></label>
          <details className="infra-more"><summary>{tr("Wie nimmt dieses System einen Token?")}</summary>
            <p className="muted infra-sources">{tr("Lumen liest die Doku des Herstellers und sagt, wie der Token gesendet wird und welcher lesende Aufruf mit JSON antwortet. Du trägst es oben ein. Das System ruft Lumen dabei nicht auf.")}</p>
            {ask("")}{told}</details>
        </>}
        {readerBox}
        {stored && !stored.usable && <p className="muted infra-sources">{tr("Aufträge erreichen das System erst, wenn beim Dienstzugang „Auch nach Serverneustart automatisch nutzen dürfen“ gewählt ist.")} <a href="/?app=settings&section=connections">{tr("Dienstzugänge öffnen")}</a></p>}
        {readOnly && <p className="muted infra-sources">{tr("Lumen liest frei, ohne Freigabe je Aufgabe, und prüft das System gleich nach dem Verbinden zum ersten Mal.")}</p>}
        {!readOnly && (!stored || stored.intro) && <>
          <h3>{tr("Erste Aufgabe")}: {tr("Kennenlernen")}</h3>
          {lines(stored?.intro ? stored.intro.commands : [{ kind: "reads", command: `${startCall.method} ${call || "/"}` }])}
          <p className="muted infra-sources">{tr("Mit „Verbinden und kennenlernen“ gibst du diese lesenden Aufrufe frei. Lumen liest dazu die Doku des Herstellers und entwirft Steckbrief und eine Aufgabe „Zustand prüfen“.")}</p>
        </>}
        {!readOnly && stored && !stored.intro && <p className="muted infra-sources">{tr("Beim Hinzufügen ruft Lumen das System nicht auf. Es liest die Doku des Herstellers und entwirft Steckbrief und eine Aufgabe „Zustand prüfen“ in Notes; erst deine Freigabe erlaubt den ersten Aufruf.")}</p>}
      </>}
      {failed}</div></>;
    footer = <>{goBack}{cancel}<button className="primary" disabled={busy || (ssh ? !access && !user.trim() : !stored && (!tokenReady || approve && !share))}>
      {tr(!ssh ? "Verbinden und kennenlernen" : access && readOnly ? checked ? "Als Lesezugang verbinden" : "Eingetragen – prüfen" : access ? "Eingetragen – verbinden" : group && known ? "Schlüssel anzeigen" : "Schlüssel erzeugen")}</button></>;
  } else {
    const done = !!learned && terminal(learned.state), profile = system?.notes.find(note => note.kind === "profile"), parts = beneath(state.objects, entered);
    const progress = learned ? <><ToolActivity task={learned}/>
      {!done && (waitsForProvider(learned) || learned.state === "waiting_approval" ? <p role="status">{tr(stateLabel(learned))}</p> : <p role="status" className="infra-working"><LumenHalo active size={18}/>{tr("Lumen arbeitet")} …</p>)}
      {learned.error && <p className="error" role="alert">{tr(learned.error)}</p>}
      {!owner && <RunCards task={learned} writable={canCreate} navigation={false}/>}</>
      : <p role="status" className="muted">{tr("Lädt")} …</p>;
    // The newest call at this system says whether it let Lumen in. The server owns the wording of a refused key.
    const last = state.log.find(row => row.system_id === entered && row.name === "lumen_infrastructure_run");
    const refused = done && !!last?.error?.includes("Schlüssel von Lumen abgelehnt") && system?.ssh;
    const wrong = done && system?.via === "api" ? unaccepted(state.log, entered) : 0;
    const learn = async () => {
      const next = await api<Task>("/infrastructure/tasks", { order: "system-kennenlernen", idempotency_key: crypto.randomUUID(), systems: [entered], ...(product.trim() ? { prompt: product.trim() } : {}) });
      learning.current = next.id; adopt(next, `${tr("Lerne das System kennen")}: ${system?.name ?? ""}`); await reload();
    };
    const again = () => act(learn);
    // An access made here is corrected here: the same access, the key entered anew.
    const fixable = own.current?.id === service;
    const correct = () => { if (tokenReady) void act(async () => {
      own.current!.revision = (await api<{ revision: number }>("/services", { ...own.current, ...keyed() })).revision;
      setToken(""); await learn();
    }); };
    const drafted = drafts.map(note => <div key={note.id} className="infra-card"><strong>{tr("Aufgabe")}: {note.name}</strong>
      <p className="infra-text">{note.purpose}</p>{lines(note.commands ?? [])}</div>);
    submit = finish;
    if (step === 3) {
      // Over a Lesezugang the first check already ran: its three states and what lies beneath, without any approval.
      const held = system && filled(system.states), count = parts.reduce((all, [, names]) => all + names.length, 0);
      body = <>{head(readOnly ? "Lumen lernt das System kennen und prüft es" : "Lumen lernt das System kennen", 3)}<div className="infra-sheet-body">
        {progress}
        {refused && <>
          <p className="error" role="alert">{tr("Das System hat Lumens Schlüssel abgelehnt: Er ist dort noch nicht eingetragen. Nichts wurde ausgeführt.")}</p>
          {keyBlock(refused.public_key, refused.user)}
          <p><button type="button" className="secondary" disabled={busy} onClick={again}>{tr("Eingetragen – erneut verbinden")}</button></p>
        </>}
        {!!wrong && <>
          <p className="error" role="alert">{typeof wrong === "string" ? tr(wrong) : <>{tr("Das System hat den Schlüssel nicht angenommen")} (HTTP {wrong}). {tr("Prüfe den Schlüssel und wie er gesendet wird: als Bearer-Token, in einer eigenen Kopfzeile samt dem Text vor dem Token, als Kennung mit Secret oder mit Anwendungs-ID und Geheimnis.")}</>}</p>
          {/* Enter in one of the fields connects again; it must not press the dialog's own button. */}
          {fixable && <div className="infra-fix" onKeyDown={e => { if (e.key === "Enter" && e.target instanceof HTMLInputElement) { e.preventDefault(); correct(); } }}>{keyFields(false)}</div>}
          {!fixable && <p className="infra-bar"><a className="secondary" href={`/?app=settings&section=connections&connection=${service}`}>{tr("Dienstzugang korrigieren")}</a>
            <button type="button" className="secondary" disabled={busy} onClick={again}>{tr("Korrigiert – erneut verbinden")}</button></p>}
        </>}
        {done && !refused && !wrong && <>
          {system && <p className="infra-card"><strong>{tr("Art")}: {tr(kinds[system.kind] ?? system.kind)}</strong>
            <small>{tr("So führt Lumen das System nach dem Kennenlernen.")}</small></p>}
          {profile && <p className="infra-card"><strong>{tr("Steckbrief")}</strong> · <a href={noteLink(profile.id)}>{tr("In Notes öffnen")}</a>
            <small>{tr("Was Lumen herausgefunden hat, schlägt es dort als Änderung vor.")}</small></p>}
          {readOnly && held && <><ul className="infra-rows">{aspects.map(([id, label]) => <li key={id} className="infra-row"><Mark grade={held[id].grade}/>
            <div><strong>{tr(label)}</strong>{held[id].summary && <small className="infra-text">{held[id].summary}</small>}</div></li>)}</ul>
            <p className="muted infra-sources">{count === 1 ? tr("1 Baustein im Bestand.") : count ? `${count} ${tr("Bausteine im Bestand.")}` : tr("Im Bestand steht nichts darunter.")} {tr("Ohne eine einzige Freigabe gelesen.")}</p></>}
          {drafted}
          {drafts.length ? <p className="muted infra-sources">{tr("Mit „Passt so“ gibst du diese Aufgabe für genau diesen Inhalt frei; ändern kannst du sie später in Notes.")}</p>
            : !readOnly && <>
              {/* No task drafted: mostly the product stayed unknown. Naming it is what the person can do now. */}
              <p className="infra-text">{tr("Lumen hat keine Aufgabe entworfen, meist weil es das Produkt nicht erkannt hat. Nenne Hersteller und Produkt, dann entwirft Lumen die Aufgaben aus dessen Doku.")}</p>
              <div className="infra-big"><input value={product} maxLength={120} aria-label={tr("Hersteller und Produkt")} placeholder={tr("Hersteller und Produkt")} onChange={e => setProduct(e.target.value)}/>
                <button type="button" className="secondary" disabled={busy || !product.trim() || !canCreate} onClick={again}>{tr("Produkt nennen")}</button></div></>}
        </>}
        {failed}</div></>;
      footer = wrong && fixable ? <><button type="button" className="secondary" onClick={() => leave(entered)}>{tr("Schließen")}</button>
          <button type="button" className="primary" disabled={busy || !tokenReady} onClick={correct}>{tr("Korrigiert – erneut verbinden")}</button></>
        : readOnly && !drafts.length ? <button type="button" className={done ? "primary" : "secondary"} onClick={() => leave(entered)}>{tr(done ? "Fertig" : "Später ansehen")}</button>
        : <><button type="button" className="secondary" onClick={() => leave(entered)}>{tr(done && !drafts.length ? "Schließen" : "Später ansehen")}</button>
        {(!done || drafts.length > 0 || source) && <button className="primary" disabled={busy || !done}>{tr(source && !readOnly ? "Passt so – einlesen" : "Passt so – hinzufügen")}</button>}</>;
    } else {
      // A source: what lies beneath it, as Lumen recorded it; or the guide it still needs for that.
      body = <>{head("Lumen liest ein", 4)}<div className="infra-sheet-body">
        {progress}
        {done && (parts.length ? <>
          <ul className="infra-rows">{parts.map(([group, names]) => <li key={group} className="infra-row"><div><strong>{names.length} {group}</strong>
            <small className="infra-text">{names.join(", ")}</small></div></li>)}</ul>
          <p className="muted infra-sources">{tr("Das steht jetzt unter der Quelle in der Liste. Bei jeder Zustandsprüfung liest Lumen es neu ein.")}</p>
        </> : drafts.length ? <>
          {drafted}
          <p className="muted infra-sources">{tr("Zum Einlesen braucht Lumen eine Aufgabe, die auflistet, was darunter liegt. Mit „Freigeben und einlesen“ gibst du sie für genau diesen Inhalt frei.")}</p>
        </> : <>
          {learned?.result && <Answer text={learned.result}/>}
          <p className="muted infra-sources">{tr("Lumen hat darunter nichts festgehalten. Im System kannst du es später neu einlesen lassen.")}</p>
        </>)}
        {failed}</div></>;
      footer = <><button type="button" className="secondary" onClick={() => leave(entered)}>{tr(done && !drafts.length ? "Schließen" : "Später ansehen")}</button>
        {(!done || drafts.length > 0 || parts.length > 0) && <button className="primary" disabled={busy || !done}>{tr(drafts.length ? "Freigeben und einlesen" : "Fertig")}</button>}</>;
    }
  }
  return <dialog ref={dialog} className="infra-dialog add" aria-labelledby="infra-add-title" onClose={() => { drop(); close(dialog.current?.returnValue || entered || undefined); }}>
    <form className="infra-sheet" onSubmit={e => { e.preventDefault(); void submit(); }}>{body}<footer>{footer}</footer></form>
  </dialog>;
}
