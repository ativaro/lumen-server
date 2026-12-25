// "Als App installieren". The browser makes the offer once per page, mostly before the settings are loaded: the main
// bundle imports this file, so it is caught here.
import { useSyncExternalStore } from "react";
import { tr } from "./i18n";

type Offer = Event & { prompt(): Promise<unknown> };
let offer: Offer | null = null;
const listeners = new Set<() => void>();
const set = (next: Offer | null) => { offer = next; for (const tell of listeners) tell(); };
const listen = (tell: () => void) => { listeners.add(tell); return () => { listeners.delete(tell); }; };
// `preventDefault`: no banner of the browser pushes itself in.
addEventListener("beforeinstallprompt", event => { event.preventDefault(); set(event as Offer); });
addEventListener("appinstalled", () => set(null));

/** Only while the browser offers it. */
export function InstallApp() {
  const ready = useSyncExternalStore(listen, () => offer);
  if (!ready) return null;
  return <div className="settings-row">
    <span><strong>{tr("Lumen als App")}</strong><small>{tr("Eigenes Symbol und eigenes Fenster auf diesem Gerät.")}</small></span>
    <button type="button" className="secondary" onClick={() => { set(null); void ready.prompt(); }}>{tr("Als App installieren")}</button>
  </div>;
}
