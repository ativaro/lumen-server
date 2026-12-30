// The browser may offer installation before either Today or Settings has loaded.
import { useSyncExternalStore, type ReactNode } from "react";
import { tr } from "./i18n";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";

type Offer = Event & { prompt(): Promise<unknown> };
let offer: Offer | null = null, installed = false;
const standalone = matchMedia("(display-mode: standalone), (display-mode: minimal-ui), (display-mode: window-controls-overlay)");
const listeners = new Set<() => void>();
const set = (next: Offer | null) => { offer = next; for (const tell of listeners) tell(); };
const listen = (tell: () => void) => { listeners.add(tell); return () => { listeners.delete(tell); }; };
standalone.addEventListener("change", () => set(offer));
addEventListener("beforeinstallprompt", event => {
  event.preventDefault();
  installed = false;
  set(event as Offer);
});
// Dismissing the prompt is not an installation. A new tab may have no way to see a shortcut.
addEventListener("appinstalled", () => { installed = true; set(null); });

export function useInstalled() {
  return useSyncExternalStore(listen, () => installed || standalone.matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true);
}

/** Only while the browser offers it. Today can also explain the manual route. */
export function InstallApp({ children }: { children?: ReactNode }) {
  const ready = useSyncExternalStore(listen, () => offer);
  const done = useInstalled();
  if (done || isDesktopPresentation() || isMobilePresentation()) return null;
  if (!ready) return children ?? null;
  const install = <button type="button" className="secondary" onClick={() => { set(null); void ready.prompt(); }}>{tr("Als App installieren")}</button>;
  if (children) return install;
  return <div className="settings-row">
    <span><strong>{tr("Lumen als App")}</strong><small>{tr("Eigenes Symbol und eigenes Fenster auf diesem Gerät.")}</small></span>
    {install}
  </div>;
}
