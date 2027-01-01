import { useEffect, useRef } from "react";
import about from "../../server/lumen_about.json" with { type: "json" };

// Every page is an app or place of the shared description of Lumen (`lumen_about`).
const pages = new Set(about.apps.map(app => app.id));
export type AppRoute = { page: string; jump: { id: string; kind: string; task?:string;meeting?:string;accept?:true;revision?:number;occurrence?:string;page?:number;offset?:number } | null };
const referenceApps: Record<string, string> = { notes: "note", projects: "projects", code: "code", audio: "media", inbox:"inbox", photos:"photos", chat:"chat" };
// A chat message is named by its UUID, or by its running number in the chat (a notice's `origin.item_ref`, a hit of the
// search, a source of Lumen). A line said in a meeting has such a number too; the chat opens the transcript there.
const chatMessage = /^(?:[1-9]\d{0,17}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;
export function desktopReferenceRoute(value: unknown, app: string | undefined): AppRoute | null {
  if (!app || !Object.hasOwn(referenceApps, app) || !value || typeof value !== "object" || Array.isArray(value)) return null;
  const ref = value as Record<string, unknown>;
  const hasTask = Object.hasOwn(ref, "item_id"), hasMeeting = app === "chat" && Object.hasOwn(ref, "meeting"), keys = Object.keys(ref).sort().join(",");
  const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
  if (keys !== (hasMeeting ? "app,id,meeting" : hasTask && ["projects","inbox","chat"].includes(app) ? "app,id,item_id" : "app,id") ||
      hasMeeting && (typeof ref.meeting !== "string" || !uuid.test(ref.meeting)) ||
      ref.app !== referenceApps[app] || typeof ref.id !== "string" || !uuid.test(ref.id) ||
      hasTask && (typeof ref.item_id !== "string" || !(app === "chat" ? chatMessage : uuid).test(ref.item_id))) return null;
  return { page: ref.app as string, jump: { id: ref.id, kind: app==="inbox"?(hasTask?"calendar_event":"inbox_message"):app === "projects" ? "project" : app === "chat" ? "chat" : app === "notes" ? "note" : app === "audio" ? "record" : app === "photos" ? "photo" : "code", ...(hasTask ? {task:ref.item_id as string} : {}), ...(hasMeeting ? {meeting:ref.meeting as string} : {}) } };
}

declare global { interface Window { __lumenOpenReference?: (value: unknown) => boolean | null; __lumenNativeAppLinks?: unknown; __lumenShare?: (text: string, files: boolean) => boolean } }
export function useDesktopReferenceNavigation(app: string | undefined, enabled: boolean, choose: (route: AppRoute) => boolean | null) {
  const current = useRef(choose); current.current = choose;
  useEffect(() => {
    if (!enabled) return;
    const open = (value: unknown) => { const route = desktopReferenceRoute(value, app); return route ? current.current(route) : false; };
    window.__lumenOpenReference = open;
    return () => { if (window.__lumenOpenReference === open) delete window.__lumenOpenReference; };
  }, [app, enabled]);
}
/** "In Chat teilen" of Lumen Desktop: its chat window calls this and then sends one F24. A file chooser only opens for
 *  a key or a click, and the window answers this one, unseen, with exactly the files she picked on the computer. */
export function useDesktopShare(enabled: boolean, take: (share: { text: string; files: File[] }) => void) {
  const current = useRef(take); current.current = take;
  useEffect(() => {
    if (!enabled) return;
    let armed: ((event: KeyboardEvent) => void) | undefined;
    const disarm = () => { if (armed) removeEventListener("keydown", armed, true); armed = undefined; };
    window.__lumenShare = (text, files) => {
      disarm();
      if (!files) { current.current({ text, files: [] }); return true; }
      const input = document.createElement("input");
      input.type = "file"; input.multiple = true;
      input.onchange = () => { if (input.files?.length) current.current({ text, files: [...input.files] }); };
      armed = event => { if (event.key !== "F24") return; event.preventDefault(); disarm(); input.click(); };
      addEventListener("keydown", armed, true);
      return true;
    };
    return () => { disarm(); delete window.__lumenShare; };
  }, [enabled]);
}
// Presentation only: the server session still authorizes every API request.
export function isDesktopPresentation(url = new URL(location.href)) {
  return url.searchParams.get("presentation") === "desktop";
}
export function isDesktopApp(page: string) {
  return desktopSessionApp(page) !== undefined;
}
export function desktopSessionApp(page: string): string | undefined {
  if (page === "note") return "notes";
  if (page === "translate") return "compose";
  if (page === "media") return "audio";
  if (["projects", "code", "vault", "inbox", "photos", "chat"].includes(page)) return page;
}
export function readAppRoute(url = new URL(location.href)): AppRoute {
  const query = url.searchParams;
  const settingsHash = url.hash.match(/^#settings\/([a-z-]+)$/)?.[1];
  const app = query.get("app") || (settingsHash ? "settings" : "conversations");
  const requested = app === "notes" ? "note" : app === "note" && query.get("memory") === "1" ? "memory" : app;
  const page = query.has("device") ? "devices" : pages.has(requested) ? requested : "missing";
  if (page === "settings") {
    const section = settingsHash ?? query.get("section");
    return {page, jump: section ? {kind: "settings", id: section} : null};
  }
  if (page === "chat") {
    const chat = query.get("chat")?.toLowerCase(), message = query.get("message")?.toLowerCase(), meeting = query.get("meeting")?.toLowerCase();
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
    // `meeting` opens the entrance of a meeting of that chat.
    if (chat && uuid.test(chat))
      return {page, jump:{kind:"chat", id:chat, ...(message && (message === "lumen" || message === "new" || chatMessage.test(message)) ? {task:message} : {}), ...(meeting && uuid.test(meeting) ? {meeting, ...query.get("accept") === "1" && {accept: true as const}} : {})}};
  }
  const id = query.get("file");
  const position: {page?:number;offset?:number}={};
  for(const key of ["page","offset"] as const){const value=query.get(key);if(page==="reader"&&value&&/^\d+$/.test(value)&&Number.isSafeInteger(Number(value)))position[key]=Math.max(key==="page"?1:0,Math.min(key==="page"?2000:100000000,Number(value)));}
  const folder = page === "files" ? query.get("folder") : null;
  const task = query.get("task");
  if (page === "conversations" && task && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(task))
    return {page, jump:{kind:"conversation", id:task.toLowerCase()}};
  const record = page === "media" ? query.get("record") : null;
  const validRecord = record && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(record) ? record : null;
  const mark = page === "media" ? query.get("t") : null, place = mark && /^\d{1,6}$/.test(mark) ? {offset: Number(mark)} : {};
  const note = page === "note" ? query.get("note") || query.get("document") : null;
  if (page === "note" && query.get("notes_view") === "trash") return {page, jump:{kind:"note_trash", id:note || ""}};
  if (note && query.get("notes_view") === "versions") {
    const revision = Number(query.get("note_revision"));
    return {page, jump:{kind:"note_versions", id:note, ...(Number.isSafeInteger(revision) && revision > 0 ? {revision} : {})}};
  }
  // The quiet time, one tap from where it matters (routine editor).
  if (page === "home" && query.get("section") === "quiet") return {page, jump:{kind:"act", id:"quiet"}};
  // A system of the Infrastructure app; `note` opens that task of it.
  const system = page === "infrastructure" ? query.get("system") : null;
  if (system) return {page, jump:{kind:"system", id:system, ...(query.get("note") ? {task:query.get("note")!} : {})}};
  const memory = page === "memory" ? query.get("document") : null;
  const project = page === "projects" ? query.get("project") : null;
  const inboxId=(key:string)=>{const value=query.get(key);return page==="inbox"&&value&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)?value.toLowerCase():null;};
  const signIn=inboxId("account"),inboxTask=inboxId("inbox_task"),contact=inboxId("contact"),draft=inboxId("draft"),mail=inboxId("mail"),calendar=inboxId("calendar"),event=inboxId("event");
  const occurrence=query.get('occurrence'),selectedOccurrence=occurrence&&occurrence.length<=100&&/^\d{4}-\d\d-\d\d(?:T.*)?$/.test(occurrence)&&!Number.isNaN(Date.parse(occurrence))?occurrence:null;
  return { page, jump: signIn?{id:signIn,kind:"inbox_account",task:query.get("sign_in")||"mail"}:inboxTask?{id:inboxTask,kind:"inbox_task"}:memory?{id:memory,kind:"memory"}:contact?{id:contact,kind:"inbox_contact"}:draft?{id:draft,kind:"inbox_draft"}:mail?{id:mail,kind:"inbox_message"}:calendar?{id:calendar,kind:event?"calendar_event":"calendar",...(event?{task:event,...(selectedOccurrence?{occurrence:selectedOccurrence}:{})}:{})}:folder ? {id:folder,kind:"folder"} : page === "media" && validRecord ? {id:validRecord,kind:"record",...place} : page === "code" && query.get("entry") ? {id:query.get("entry")!,kind:"code"} : note ? {id:note,kind:"note"} : project ? { id:project, kind:"project",...(query.get('project_task')?{task:query.get('project_task')!}:{}) } : id && ["reader", "files"].includes(page) ? { id, kind: page === "reader" ? "reader" : "file", ...position } : null };}

let replaceUntil = 0;
/** The next change of the route takes the place of the entry she is on instead of a new one: a turn that continues the one she
 *  reads, so that "back" leaves the conversation and does not return to the turn before its answer. */
export const replaceRoute = () => { replaceUntil = Date.now() + 1000; };
let here = false;
/** What the page is told of just now, a message of the chat she is on already, is no step of its own: it takes the place
 *  of the one she is on. */
export const sameRoute = () => { here = true; queueMicrotask(() => { here = false; }); };

// Browser history holds navigation only, never conversation text or credentials.
// A meeting she is in stands on a step of its own (`meeting-keys`: `chMeeting`, the marks of the chat's own steps off):
// leaving that one for another page, the page takes its place, so that „Zurück“ leads to the chat at once.
// A step of the chat itself during a meeting keeps the mark, so that going back over it asks nothing.
function add(state: object, url: string | URL, leaves: boolean) {
  const { chMeeting, chThread, chRead } = history.state ?? {};
  if (leaves && chMeeting && chThread === false && chRead === false) history.replaceState(state, "", url);
  else history.pushState(chMeeting && !leaves ? { ...state, chMeeting } : state, "", url);
}

/** `canLeave`: `link` for a click on a link, which „Zurück“ is not. */
export function useAppHistory(route: AppRoute, enabled: boolean, restore: (route: AppRoute) => void, canLeave: (route: AppRoute, link?: boolean) => boolean, sourceLinks = true) {
  const latest = useRef({ route, restore, canLeave }); latest.current = { route, restore, canLeave };
  const previous = useRef("");
  const restoring = useRef(false);
  const position = useRef(Number.isInteger(history.state?.position) ? history.state.position : 0);
  const undo = useRef(false);
  // A modal dialog stays modal inside a hidden page and blocks the whole window. It closes with its page;
  // its component learns that from the dialog's `close` event.
  useEffect(() => {
    for (const dialog of document.querySelectorAll<HTMLDialogElement>("[hidden] dialog[open]")) dialog.close();
  }, [route.page]);
  useEffect(() => {
    if (!enabled) return;
    const serialized = JSON.stringify(route);
    if (restoring.current) { restoring.current = false; previous.current = serialized; return; }
    if (previous.current === serialized) return;
    const replace = here || Date.now() < replaceUntil;
    replaceUntil = 0;
    const url = new URL(location.href);
    const fromConversation = url.searchParams.get("app") === "conversations";
    url.searchParams.set("app", route.page);
    for(const key of ["page","offset"] as const){url.searchParams.delete(key);if(route.page==="reader"&&route.jump?.[key]!==undefined)url.searchParams.set(key,String(route.jump[key]));}
    if (route.page === "settings" && route.jump?.kind === "settings") {
      url.searchParams.set("section", route.jump.id);
    } else {
      url.searchParams.delete("section");
    }
    if (url.hash.startsWith("#settings/") ||
        (url.hash === "#tokenverbrauch" && route.jump?.id !== "provider") ||
        (url.hash === "#service-requests" && route.jump?.id !== "connections") ||
        (url.hash === "#recovery-code" && route.jump?.id !== "security")) url.hash = "";
    if(route.page!=="settings")url.searchParams.delete("connection");
    url.searchParams.delete("file");
    url.searchParams.delete("folder");
    if (route.page === "files" && route.jump?.kind === "folder") url.searchParams.set("folder",route.jump.id);
    url.searchParams.delete("entry");
    url.searchParams.delete("note");
    url.searchParams.delete("notes_view");
    url.searchParams.delete("note_revision");
    if (route.page === "note" && route.jump) {
      const {kind, id, revision} = route.jump;
      if (id && ["note", "note_trash", "note_versions"].includes(kind)) url.searchParams.set("note",id);
      if (kind === "note_trash") url.searchParams.set("notes_view","trash");
      if (kind === "note_versions") {
        url.searchParams.set("notes_view","versions");
        if (revision) url.searchParams.set("note_revision",String(revision));
      }
    }
    url.searchParams.delete("system");
    if (route.page === "infrastructure" && route.jump?.kind === "system") {
      url.searchParams.set("system", route.jump.id);
      if (route.jump.task) url.searchParams.set("note", route.jump.task);
    }
    if (route.page === "code" && route.jump?.kind === "code") url.searchParams.set("entry", route.jump.id);
    url.searchParams.delete("record"); url.searchParams.delete("t");
    if (route.page === "media" && route.jump?.kind === "record") url.searchParams.set("record", route.jump.id);
    for(const key of ["draft","mail","contact","calendar","event","occurrence","account","sign_in"])url.searchParams.delete(key);
    if(route.page==="inbox"&&route.jump?.kind==="inbox_account"){url.searchParams.set("account",route.jump.id);url.searchParams.set("sign_in",route.jump.task||"mail");}
    if(route.page==="inbox"&&route.jump?.kind==="inbox_draft")url.searchParams.set("draft",route.jump.id);
    if(route.page==="inbox"&&route.jump?.kind==="inbox_task")url.searchParams.set("inbox_task",route.jump.id);
    if(route.page==="inbox"&&route.jump?.kind==="inbox_contact")url.searchParams.set("contact",route.jump.id);
    if(route.page==="inbox"&&route.jump?.kind==="inbox_message")url.searchParams.set("mail",route.jump.id);
    if(route.page==="inbox"&&["calendar","calendar_event"].includes(route.jump?.kind||"")&&route.jump){url.searchParams.set("calendar",route.jump.id);if(route.jump.task)url.searchParams.set("event",route.jump.task);if(route.jump.occurrence)url.searchParams.set("occurrence",route.jump.occurrence);}
    if (route.page !== "chat") { url.searchParams.delete("chat"); url.searchParams.delete("message"); url.searchParams.delete("meeting"); url.searchParams.delete("accept"); }
    url.searchParams.delete("project");
    url.searchParams.delete('project_task');
    if (route.page === "projects" && route.jump?.kind === "project") url.searchParams.set("project", route.jump.id);
    if (route.page === 'projects' && route.jump?.task) url.searchParams.set('project_task',route.jump.task);
    if (route.page !== "devices") url.searchParams.delete("device");
    if (route.page === "conversations" && route.jump?.kind === "conversation") url.searchParams.set("task", route.jump.id);
    else if (route.page === "tasks" && route.jump?.kind === "task") url.searchParams.set("task", route.jump.id);
    else if (route.page !== "tasks" || fromConversation) url.searchParams.delete("task");
    url.searchParams.delete("memory");
    if (route.page !== "memory") url.searchParams.delete("document");
    if(route.page==='memory'&&route.jump?.kind==='memory')url.searchParams.set('document',route.jump.id);
    if (route.page !== "photos") url.searchParams.delete("photo");
    // A Bestand someone shares belongs to the Infrastruktur app only.
    if (route.page !== "infrastructure") url.searchParams.delete("owner");
    if (route.jump && ["reader", "file"].includes(route.jump.kind)) url.searchParams.set("file", route.jump.id);
    const push = !!previous.current && !replace;
    const state = { lumenRoute: route, position: push ? ++position.current : position.current };
    if (push) add(state, url, route.page !== "chat");
    // A step that is replaced keeps its marks (thread, sheet, meeting, an open chat), also the first one after a reload.
    else history.replaceState({ ...history.state, ...state }, "", url);
    previous.current = serialized;
  }, [route.page, route.jump?.id, route.jump?.kind,route.jump?.task,route.jump?.revision,route.jump?.page,route.jump?.offset, enabled]);
  useEffect(() => {
    if (!enabled) return;
    const pop = (event: PopStateEvent) => {
      if (undo.current) { undo.current = false; return; }
      const next = event.state?.lumenRoute as AppRoute | undefined;
      // A legacy section link can also change the fragment of an already open page.
      if (!next && latest.current.route.page === "settings" && location.hash.startsWith("#settings/")) {
        const target = readAppRoute();
        history.replaceState({lumenRoute: target, position: ++position.current}, "", location.href);
        previous.current = JSON.stringify(target);
        latest.current.restore(target);
        return;
      }
      // Back from a fragment ("Zum Inhalt") lands on the entry already shown: nothing is left, nothing to ask.
      // Asking there made "cancel" call history.go(0), which reloads the page and drops the draft.
      if (!next || event.state.position === position.current) return;
      if (!latest.current.canLeave(next)) {
        undo.current = true;
        history.go(position.current - event.state.position);
        return;
      }
      position.current = event.state.position;
      restoring.current = true;
      latest.current.restore(next);
    };
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, [enabled]);
  useEffect(() => {
    if (!enabled) return;
    const openLink = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const link = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>('a[href]') : null;
      // The phone app shows one view: every link to a page of this server opens in it, also one for a new window.
      const phone = isMobilePresentation();
      if (!link || link.hasAttribute('download') || !phone && link.target && link.target !== '_self') return;
      const url = new URL(link.href);
      const destination = url.searchParams.get('app');
      const sourceId=destination==='reader'?url.searchParams.get('file'):destination==='note'?url.searchParams.get('note'):destination==='memory'?url.searchParams.get('document'):null;
      const source = sourceLinks && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(sourceId || '');
      if (url.origin !== location.origin || url.pathname !== '/' ||
          !(phone ? destination : !url.hash && (source || destination === 'settings' && latest.current.route.page !== 'settings'))) return;
      const next = readAppRoute(url);
      if (next.page === 'missing') return;
      event.preventDefault();
      if (!latest.current.canLeave(next, true)) return;
      // Internal source and setup links preserve the mounted conversation and its draft.
      add({lumenRoute: next, position: ++position.current}, presentationLink(url.href), next.page !== "chat");
      restoring.current = true;
      latest.current.restore(next);
    };
    document.addEventListener('click', openLink);
    return () => document.removeEventListener('click', openLink);
  }, [enabled, sourceLinks]);
}

// Presentation changes no account or device authorization.
export function isMobilePresentation(url = new URL(location.href)) {
  return url.searchParams.get("presentation") === "mobile";
}

// Keep the native host's presentation boundary on authenticated in-app links.
export function presentationLink(path:string){
  const url=new URL(path,location.origin);
  if(url.origin===location.origin&&url.pathname==="/"&&isMobilePresentation())url.searchParams.set("presentation","mobile");
  return url.origin===location.origin?url.pathname+url.search+url.hash:path;
}
