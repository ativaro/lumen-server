import { useEffect, useRef } from "react";

const pages = new Set(["home", "apps", "code", "projects", "files", "reader", "translate", "inbox", "household", "vault", "note", "memory", "notifications", "photos", "settings", "conversations", "tasks", "backups", "devices", "spaces", "media", "routines", "desktop-system"]);
export type AppRoute = { page: string; jump: { id: string; kind: string } | null };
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
  if (page === "projects" || page === "code") return page;
}
export function readAppRoute(url = new URL(location.href)): AppRoute {
  const query = url.searchParams;
  const app = query.get("app") || "conversations";
  const requested = app === "spaces" ? "projects" : app === "notes" ? "note" : app === "note" && query.get("memory") === "1" ? "memory" : app;
  const page = query.has("device") ? "devices" : pages.has(requested) ? requested : "missing";
  const id = query.get("file");
  const note = page === "note" ? query.get("note") : null;
  const project = page === "projects" && app !== "spaces" ? query.get("project") || query.get("workspace") : null;
  return { page, jump: page === "code" && query.get("entry") ? {id:query.get("entry")!,kind:"code"} : note ? {id:note,kind:"note"} : project ? { id:project, kind:"project" } : id && ["reader", "files"].includes(page) ? { id, kind: page === "reader" ? "reader" : "file" } : null };
}

// Browser history holds navigation only, never conversation text or credentials.
export function useAppHistory(route: AppRoute, enabled: boolean, restore: (route: AppRoute) => void, canLeave: (route: AppRoute) => boolean) {
  const latest = useRef({ route, restore, canLeave }); latest.current = { route, restore, canLeave };
  const previous = useRef("");
  const restoring = useRef(false);
  const position = useRef(Number.isInteger(history.state?.position) ? history.state.position : 0);
  const undo = useRef(false);
  useEffect(() => {
    if (!enabled) return;
    const serialized = JSON.stringify(route);
    if (restoring.current) { restoring.current = false; previous.current = serialized; return; }
    if (previous.current === serialized) return;
    const url = new URL(location.href);
    url.searchParams.set("app", route.page);
    url.searchParams.delete("workspace");
    url.searchParams.delete("file");
    url.searchParams.delete("entry");
    url.searchParams.delete("note");
    if(route.page === "note" && route.jump?.kind === "note") url.searchParams.set("note",route.jump.id);
    if (route.page === "code" && route.jump?.kind === "code") url.searchParams.set("entry", route.jump.id);
    url.searchParams.delete("project");
    if (route.page === "projects" && route.jump?.kind === "project") url.searchParams.set("project", route.jump.id);
    if (route.page !== "devices") url.searchParams.delete("device");
    if (!["tasks", "conversations"].includes(route.page)) url.searchParams.delete("task");
    url.searchParams.delete("memory");
    if (!["note", "memory"].includes(route.page)) url.searchParams.delete("document");
    if (route.page !== "photos") url.searchParams.delete("photo");
    if (route.jump && ["reader", "file"].includes(route.jump.kind)) url.searchParams.set("file", route.jump.id);
    const state = { lumenRoute: route, position: previous.current ? ++position.current : position.current };
    if (previous.current) history.pushState(state, "", url);
    else history.replaceState(state, "", url);
    previous.current = serialized;
  }, [route.page, route.jump?.id, route.jump?.kind, enabled]);
  useEffect(() => {
    if (!enabled) return;
    const pop = (event: PopStateEvent) => {
      if (undo.current) { undo.current = false; return; }
      const next = event.state?.lumenRoute as AppRoute | undefined;
      if (!next) return;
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
}
