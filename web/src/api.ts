import { accountFetch, accountSignal, changeAccount, person } from "./account-request.ts";
import { tr } from "./i18n";
import { forgetReads, invalidateReads, readRequest } from "./read-requests";
// Questions that are asked by POST (do these addresses answer, which tags does this text hold, how would this draft or
// source look), and what changes only chat or mail, which are never kept. A page sends some of these by itself.
const quiet = /^\/(bookmarks\/check|note-drafts\/(tags|template)|context\/(preview|capability)|code-library\/content\/preview|chats\/[^/]+\/read|inbox\/targets\/discover|inbox\/accounts\/[^/]+\/(sync|check)|tasks\/[^/]+\/approvals\/tool\/[^/]+\/browser)$/;
/** An inactive administrator still means this server has already been set up. */
export async function serverConfigured() {
  const status = await api<{ready:boolean; configured?:boolean}>("/status");
  return status.ready || Boolean(status.configured);
}

export let csrf = "";
export function setCsrf(value: string, owner = "") {
  if (value !== csrf || owner !== person) {
    changeAccount(owner);
    invalidateReads(true);
  }
  csrf = value;
}
/** Shows the card of a connected service's question and says whether she answered it (`service-question.tsx`). */
let asker: ((question: { id: string }) => Promise<boolean>) | undefined;
export function onServiceQuestion(show: typeof asker) { asker = show; }
// One card for one question and one repeat: two clicks that ran into the same one share both.
const asked = new Map<string, Promise<unknown>>();

/** Why something waits that is tried again by itself, where that is known: the server's own sentence, or that no answer
 *  came in the time this page waits. "" where nothing is known: then it is the connection. */
export const whyWaiting = (error: unknown) => (error as Error).name === "TimeoutError" ? tr("Der Server hat nicht rechtzeitig geantwortet.")
  : (error as { said?: boolean }).said ? (error as Error).message : "";

/** What an answer that refuses is thrown as, whoever asked. `said`: the sentence is the server's own, not this page's
 *  stand-in for an answer without one. */
export const refusal = (status: number, data: { detail?: unknown; question?: unknown }, said: boolean) => Object.assign(
  new Error(typeof data.detail === "string" ? tr(data.detail) : tr("Bitte prüfe deine Eingaben.")),
  { status, said: said && typeof data.detail === "string", question: status === 428 ? data.question : undefined });

/** `untimed`: the request has no clock of its own here; only the server and the caller's `signal` end it.
 *  `wait`: milliseconds until this page gives up, where the usual time is not enough. */
export async function api<T = any>(
  path: string,
  body?: unknown,
  method?: string,
  signal?: AbortSignal,
  options?: { untimed?: boolean; keepalive?: boolean; wait?: number },
): Promise<T> {
  signal = accountSignal(signal);
  const verb = (method ?? (body === undefined ? "GET" : "POST")).toUpperCase();
  const untimed = options?.untimed, keepalive = options?.keepalive;
  if (verb === "GET" && body === undefined)
    return readRequest(path, shared => request<T>(path, body, verb, shared, untimed), signal);
  // Any other write may have removed something: no kept list may bring it back.
  const changed = () => { invalidateReads(); if (!quiet.test(path)) forgetReads(); };
  changed();
  try { return await request<T>(path, body, verb, signal, untimed, keepalive, options?.wait); }
  catch (error) {
    // A connected service asks in the middle of her click: with her answer the very same request goes out again.
    const question = (error as { question?: { id: string } }).question;
    if (!question || !asker) throw error;
    let rest = asked.get(question.id) as Promise<T> | undefined;
    if (!rest) {
      rest = asker(question).finally(() => asked.delete(question.id)).then(answered => {
        signal?.throwIfAborted();
        if (!answered) throw new Error(tr("Nicht ausgeführt."));
        return api<T>(path, body, method, signal, options);
      });
      asked.set(question.id, rest);
    }
    return await rest;
  }
  finally { changed(); }
}
async function request<T>(path: string, body: unknown, method: string, signal?: AbortSignal, untimed?: boolean, keepalive?: boolean, wait?: number): Promise<T> {
  signal?.throwIfAborted();
  const controller = new AbortController();
  const cancel = () => controller.abort(signal?.reason);
  signal?.addEventListener("abort", cancel, { once: true });
  const interrupted = new Promise<never>((_, reject) => {
    const rejectAbort = () => reject(controller.signal.reason);
    controller.signal.addEventListener("abort", rejectAbort, { once: true });
  });
  const timer = untimed ? undefined : setTimeout(() => controller.abort(new DOMException(
    tr("Die Anfrage dauert zu lange. Bitte prüfe den Status, bevor du sie erneut ausführst."), "TimeoutError")), wait ?? (body instanceof FormData ? 180000 : 30000));
  try {
    return await Promise.race([requestBody<T>(path, body, method, controller.signal, keepalive), interrupted]);
  } finally {
    clearTimeout(timer); signal?.removeEventListener("abort", cancel);
  }
}
// Chat loads histories and runs in the background. Only its explicit read reports are about what was displayed.
const reading = (path: string) => globalThis.document?.visibilityState === "visible" &&
  (path.startsWith("/chats/") ? path.endsWith("/read") :
    ["conversations", "tasks"].includes(new URLSearchParams(globalThis.location?.search).get("app") ?? "conversations"));
async function requestBody<T>(path: string, body: unknown, method: string, signal: AbortSignal, keepalive?: boolean): Promise<T> {
  const form = body instanceof FormData;
  const sent = body === undefined ? undefined : form ? body : JSON.stringify(body);
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted();
    const response = await accountFetch("/api" + path, {
      signal,
      credentials: path === "/auth/restore" ? "omit" : "same-origin",
      method,
      headers: {
        ...(body !== undefined && !form
          ? { "Content-Type": "application/json" }
          : {}),
        ...(csrf ? { "X-Lumen-CSRF": csrf } : {}),
        ...(reading(path) ? { "X-Lumen-Visible": "1" } : {}),
      },
      body: sent,
      // Outlives the page. Browsers allow that only for small bodies.
      keepalive: keepalive && typeof sent === "string" && new Blob([sent]).size < 60000,
    }).catch(cause => {
      signal.throwIfAborted();
      // Still a TypeError, which callers read as "no answer": the request may have arrived.
      throw new TypeError(tr("Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung."), { cause });
    });
    let said = true;
    const data = await response.json().catch(() => {
      said = false;
      return { detail: tr("Der Server hat keine gültige Antwort gesendet.") };
    });
    signal.throwIfAborted();
    // Busy for a moment only, whatever its sentence says (`ApiError` in api.rs): a read asks again by itself.
    if (method === 'GET' && response.status === 503 && response.headers.get('retry-after') === '1' && attempt < 3) {
      await new Promise(resolve => setTimeout(resolve, 50 * (attempt + 1)));
      continue;
    }
    if ((response.status === 401 || response.status === 403) &&
        /^\/(people|storage|server-backup|server-remote|server-updates|code-build-targets)([/?]|$)/.test(path)) {
      window.dispatchEvent(new CustomEvent("lumen-management-denied", {detail: response.status}));
    }
    if (!response.ok)
      throw refusal(response.status, data, said);
    return data;
  }
}
export type Profile = {
  installation_pending?: boolean;
  time_zone?: string;
  time_zone_missing?: boolean;
  language_missing?: boolean;
  text_languages_missing?: boolean;
  /** The commit the server was built from, where its build knows it. */
  revision?: string;
  user: {
    id: string;
    name: string;
    email: string;
    admin: boolean;
    /** Display only. Management always follows the current session's admin flag. */
    account_role?: "admin" | "member" | null;
    device_id?: string;
    device_kind?: string;
    desktop_app?: string;
    capabilities?: string[];
    csrf: string;
  };
  can_create: boolean;
};
export type TokenCounts = { input: number; output: number; reasoning: number; cache_read: number; cache_write: number };
/** What the person wrote while a run worked; `read` once Lumen answered after it. */
export type Said = { key: string; text: string; read?: boolean };
export type SourceItem = { kind: string; title?: string; changed?: boolean; revision?: number; nachweis?: "start" | "auszug" | "werkzeug" | "projekt" | "aktion" };
export type TaskSources = {
  auswahl: "geerbt" | SourceItem[] | null;
  verwendet: SourceItem[];
  stand: "offen" | "belegt" | "unvollständig";
  start?: boolean;
};

export type Task = {
  said?: Said[];
  /** A chat reads along in this conversation: no talking live here (the full row only). */
  read_by_chat?: boolean;
  engine_trace?: {
    /** How often the server took the run back after its worker was gone, to go on with it. */
    resume?: { count?: number };
    /** A script the Audio Studio asked for. */
    audio?: "meeting" | "radio";
    /** The provider's limit on the run: the engine waits until `until`, or the refusal stands. */
    provider?: { state: "waiting" | "refused" | "setup"; until?: string; quote?: string | null; lumen?: string };
    /** Her replacement model stood in for `from` (`active`), or it could not take the task over (`failed`). */
    fallback?: { active: boolean; failed?: boolean; why: "limit" | "down" | "quota"; model: string; from: string };
    /** Her replacement model really answered in this run: it did stand in, whatever `fallback` says now. */
    stood_in?: { why: "limit" | "down" | "quota"; model: string; from: string };
    /** The engine summarized this run's history (compaction): details may have been missed. */
    shortened?: boolean;
    /** Lumen started this turn itself (a wake); the server says it here for a conversation, and as `woken` on a Code turn. */
    woken?: boolean } | null;
  inbox_context?: {title:string;url:string};
  project_context?: {id:string;title:string;revision:number;purpose?:"conversation"|"analysis"|"research";format?:string|null;length?:"short"|"standard"|"detailed"}|null;
  actor_id?: string;
  can_write?: boolean;
  can_control?: boolean;
  can_delete?: boolean;
  updated?: string;
  dismissed?: boolean;
  rerun_of?: string | null;
  /** Earlier runs this one goes on from that still hold something for her yes (the single task, not the lists). */
  asks_before?: { id: string; state: string }[];
  /** The run that handed this task work: it is a subtask of that run. */
  delegated_by?: string | null;
  /** Lumen wrote the text of this task (a woken turn or a subtask): it is not repeated, and a subtask is not continued. */
  lumens_text?: boolean;
  woken?: boolean;
  /** The subtasks this run handed work to, in order (the full row only). */
  parts?: Pick<Task, "id" | "title" | "state" | "engine_trace" | "quellen">[];
  quellen?: TaskSources;
  /** The run waits for a subtask it handed work to, not for the person's Yes (every row). */
  waits_for_service?: boolean;
  infrastructure_plans?: string[];
  outcomes?: { id: number; title: string; body: string; final: boolean }[];
  waits_for_part?: boolean;
  routine_id?: string | null;
  routine_name?: string | null;
  routine_enabled?: boolean | null;
  routine_ended?: boolean;
  current_routine_revision?: number | null;
  manual_run?: boolean;

  persona_choice?: string;
  target?: string;
  revision: number;
  generation?: number;
  attachments?: { title: string; mode: string; revision: number; evidence?: { pages_unreadable?: number[] } }[];
  kind?: string;
  media_file?: string | null;
  conversation_id?: string;
  conversation_title?: string;
  parent_id?: string | null;
  id: string;
  title: string;
  prompt: string;
  state: string;
  result: string | null;
  artifact_id?: string | null;
  error: string | null;
  created: string;
};
/** What a turn of hers asks, typed or spoken (`POST /tasks`, without its idempotency key). */
export const turnBody = (prompt: string, attachments: { id: string; kind: string; revision: number; mode: string }[], parent_id?: string, persona_choice?: string, kind = "assistant") => ({
  prompt,
  kind,
  attachments: attachments.map(({ id, kind, revision, mode }) => ({ id, kind, revision, mode })),
  ...(parent_id ? { parent_id } : {}),
  ...(persona_choice !== undefined ? { persona_choice } : {}),
});
/** The two ways what she asks reaches Lumen, typed or spoken: a new turn (`POST /tasks`) and a message to the run that
 *  works (`POST /tasks/{id}/say`). The same `key` again is the same turn or message. */
export const startTurn = (body: ReturnType<typeof turnBody> | { prompt: string; parent_id: string }, key: string) =>
  api<Task>("/tasks", { ...body, idempotency_key: key });
export const sayToRun = (id: string, text: string, key: string) => api<Task>("/tasks/" + id + "/say", { text, key });
/** A turn Lumen started itself: its text is Lumen's, never shown as the person's words. */
export const isWoken = (task: Pick<Task, "woken" | "engine_trace">) => !!(task.woken || task.engine_trace?.woken);
export const states: Record<string, string> = {
  paused: "Angehalten",
  pause_requested: "Wird angehalten",
  device_running: "Desktop arbeitet",
  queued: "Wartet",
  running: "Lumen arbeitet",
  completed: "Erledigt",
  failed: "Fehlgeschlagen",
  cancelled: "Abgebrochen",
  interrupted: "Unterbrochen",
  waiting_device: "Wartet auf Desktop",
  waiting_approval: "Wartet auf Erlaubnis",
};
/** A run that waits for work it started (a subtask, a transcription): it waits for no Yes (the server says it in every row). */
export const waitsForPart = (task: Pick<Task, "waits_for_part">) => !!task.waits_for_part;
/** The turn of a running automation step that waits for her answer: what it holds stands in that conversation. */
export const waitingTurn = (run: { state: string; cursor?: number; value?: { steps?: { state: string; waiting?: string | null }[] } }) => {
  const step = run.value?.steps?.[run.cursor ?? 0];
  return run.state === "running" && step?.state === "waiting_approval" ? step.waiting || undefined : undefined;
};
/** Whether she gave this run its order: others of a project read it too. */
export const isHers = (task: Pick<Task, "actor_id">) => task.actor_id === person;
/** Dazwischenreden: whether this run takes the person's messages while it works (`POST /tasks/{id}/say`). */
export const takesWords = (task: Task) =>
  task.kind === "assistant" && task.target === "server" && task.actor_id === person && !task.delegated_by &&
  ["queued", "running", "waiting_approval"].includes(task.state);
/** Whether she may run this once more (`POST /tasks/{id}/rerun`; the server decides again, `task_rerun`). */
export const mayRerun = (task: Task) =>
  task.kind !== "compose_pdf" && task.can_control !== false && task.actor_id === person &&
  (!task.lumens_text || (isWoken(task) && !!task.routine_id && !task.delegated_by && ["failed", "interrupted"].includes(task.state))) &&
  (["completed", "failed", "cancelled", "interrupted"].includes(task.state) || task.state === "paused" && !task.routine_id);
/** The server's label of an automation step: its own words come first, behind the „·“ stands the person's. */
export const stepLabel = (label = "") => label.replace(/^(In Ordner verschieben|Label hinzufügen|Wichtig markieren|Als gelesen markieren|Als ungelesen markieren|Später vorlegen|Antwortentwurf vorbereiten|Anhänge in Drive ablegen|Im Projekt verknüpfen|Persönliche Dateien|Persönliche Lumen-Benachrichtigungen|Persönliche Mitteilungen)(?= ·|$)/, part => tr(part));
/** A run that found no AI to ask (the server's mark, `taskexec_engine::exchange`): the pages offer the way to set one up. */
export const needsAI = (task: Pick<Task, "state" | "engine_trace">) =>
  task.state === "failed" && task.engine_trace?.provider?.state === "setup";
/** A run that is queued again because the model provider takes no request for now (`ProviderNote` says until when). */
export const waitsForProvider = (task: Pick<Task, "state" | "engine_trace">) =>
  task.state === "queued" && task.engine_trace?.provider?.state === "waiting";
/** The state of a run in words (the key of `states`, or of what it waits for). */
export const stateLabel = (task: Pick<Task, "state" | "waits_for_part" | "engine_trace">) =>
  waitsForPart(task) ? "Wartet, bis die Arbeit fertig ist" : waitsForProvider(task) ? "Wartet auf das Modell" : states[task.state] ?? task.state;
