// Mitteilungen in this browser (Web Push). Switched on only by her click, never asked at page load. The server keeps
// the subscription with her session (`rust/src/web_push.rs`), the service worker (`public/sw.js`) shows what arrives.
import { useEffect, useState, useSyncExternalStore } from "react";
import { X } from "lucide-react";
import { InstallApp, useInstalled } from "./install-app";
import { api } from "./api";
import { tr } from "./i18n";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";

// `any`: one of her browsers is switched on, this one or another.
type Kept = { key: string; enabled: boolean; any?: boolean };

// The native windows have their own Mitteilungen.
const browser = () => !isDesktopPresentation() && !isMobilePresentation();
// iPhone and iPad have Web Push only for Lumen on the Home Screen (iOS 16.4); iPads also call themselves a Mac.
const apple = () => "standalone" in navigator || /iPhone|iPad|iPod/.test(navigator.userAgent) || navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent);
// The server leaves out an iPhone that says so for what the person's Lumen app is sent (`push_background.rs`). An iPad
// cannot be told from a Mac there, so it is not left out.
const iphone = () => /iPhone/.test(navigator.userAgent);
const capable = () => window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

async function registration() { return await navigator.serviceWorker.getRegistration("/"); }
async function subscription() { return await (await registration())?.pushManager.getSubscription() ?? null; }
function parts(value: PushSubscription) {
  const { endpoint, keys } = value.toJSON();
  return { endpoint, p256dh: keys?.p256dh, auth: keys?.auth };
}
const base64url = (value: ArrayBuffer | null) =>
  btoa(String.fromCharCode(...new Uint8Array(value ?? new ArrayBuffer(0)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

/** Nothing of hers stays on the screen of this browser. */
export async function closeShown() {
  for (const shown of await (await registration())?.getNotifications() ?? []) shown.close();
}

type Seen = { read?: boolean; resolved?: boolean; archived?: boolean; origin?: { ring_left?: number } };

/** An open tab also catches a ring whose worker went to sleep. A missed call stays unread, and on the screen. */
export async function closeRead() {
  if (!browser() || !capable()) return;
  const held = await registration();
  for (const shown of await held?.getNotifications() ?? []) {
    if (!shown.data?.id) continue;
    const notice = await api<Seen>("/notifications/" + shown.data.id)
      .catch((error): Seen | undefined => (error as { status?: number }).status === 404 ? { read: true } : undefined);
    if (!notice) continue;
    if (notice.read || notice.resolved || notice.archived) shown.close();
    // It rang out: left as `sw.js` leaves it, without ringing and buttons.
    else if (shown.data.ring && notice.origin?.ring_left === 0)
      await held!.showNotification(shown.data.missed ?? shown.title, { tag: shown.tag, silent: true, icon: shown.icon, data: { url: shown.data.url, id: shown.data.id } });
  }
}

/** A browser tab: the native windows keep their own title. */
export const titled = browser;

/** The number of unread Mitteilungen in the tab's title, and on the app's icon where the browser has one. */
export function countInTitle(unread: number) {
  const name = document.title.replace(/^\(\d+\) /, "");
  if (!browser()) return;
  document.title = unread ? `(${unread}) ${name}` : name;
  // Zero takes the number away.
  void navigator.setAppBadge?.(unread).catch(() => undefined);
}

/** Signed out, or no longer hers: this browser keeps no subscription. */
export async function forgetBrowser() {
  if (!browser() || !capable()) return;
  try { await (await subscription())?.unsubscribe(); await closeShown(); }
  catch { /* The server ended it with the session. */ }
}

/** A loaded page keeps what she switched on here: the server moves it to her session of now, or says it is not hers. */
export async function renewBrowser() {
  if (!browser() || !capable() || Notification.permission !== "granted") return;
  const found = await subscription();
  if (!found) return;
  const { key } = await api<Kept>("/web-push");
  // A subscription for another server key would never get anything.
  if (base64url(found.options.applicationServerKey) === key && (await api<Kept>("/web-push", { ...parts(found), renew: true }, "PUT")).enabled) return;
  await forgetBrowser();
}

/** From her click. `false` where she or the browser did not allow it. */
async function switchOn(key: string) {
  // Asked first, inside the click: browsers show the question only then.
  if (await Notification.requestPermission() !== "granted") return false;
  let made: PushSubscription;
  try {
    await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    const ready = await navigator.serviceWorker.ready;
    const options = { userVisibleOnly: true, applicationServerKey: key };
    made = await ready.pushManager.subscribe(options).catch(async error => {
      // Left over from another server key.
      const old = await ready.pushManager.getSubscription();
      if (!old) throw error;
      await old.unsubscribe();
      return ready.pushManager.subscribe(options);
    });
  } catch { throw Error(tr("Der Browser hat kein Abo angelegt.")); }
  // The server sends one real message before it keeps the subscription.
  try { await api("/web-push", parts(made), "PUT"); }
  catch (error) { await made.unsubscribe(); throw error; }
  return true;
}

const phone = matchMedia("(max-width: 760px) and (any-pointer: coarse)");
function listen(tell: () => void) {
  phone.addEventListener("change", tell);
  return () => phone.removeEventListener("change", tell);
}
const usePhoneBrowser = () => useSyncExternalStore(listen, () => browser() && phone.matches);
const closed = "lumen:phone-setup-closed";
const later = "lumen:web-push-later";

export function PhoneSetup() {
  const here = usePhoneBrowser();
  const [hidden, setHidden] = useState(false);
  if (!here || hidden) return null;
  try { if (localStorage.getItem(closed)) return null; } catch { /* Storage may be unavailable. */ }
  return <BrowserPush dismiss={() => {
    setHidden(true);
    try { localStorage.setItem(closed, "1"); } catch { /* Closed for this visit. */ }
  }}/>;
}

function HomeScreen() {
  return <p>{tr(apple()
    ? "Wähle in Safari „Teilen“ → „Zum Home-Bildschirm“ → „Hinzufügen“. Öffne Lumen von dort, um Mitteilungen einzuschalten (ab iOS 16.4)."
    : "Öffne das Browsermenü und wähle „Zum Startbildschirm hinzufügen“, falls vorhanden. Öffne Lumen danach über das neue Symbol.")}</p>;
}

const blockedHelp = (installed = false) => tr(apple()
  ? "Erlaube sie in den Einstellungen des Geräts unter „Mitteilungen“ → Lumen und öffne Lumen neu."
  : installed ? "Erlaube Mitteilungen für Lumen in den Einstellungen deines Geräts und öffne Lumen neu."
  : "Ändere das über das Symbol links neben der Adresse bei „Benachrichtigungen“ und lade die Seite neu.");

/** The same browser state and actions in Settings and in the remaining steps on Today. */
export function BrowserPush({ dismiss }: { dismiss?: () => void }) {
  const installed = useInstalled();
  const [key, setKey] = useState(""), [on, setOn] = useState(false), [busy, setBusy] = useState(false), [failed, setFailed] = useState("");
  const [any, setAny] = useState(false), [stuck, setStuck] = useState("");
  const usable = capable(), setup = !!dismiss;
  useEffect(() => {
    if (!browser() || (setup && !usable)) return;
    let active = true;
    void api<Kept>("/web-push").then(async kept => {
      const enabled = usable && kept.enabled && Notification.permission === "granted" && Boolean(await subscription());
      if (!active) return;
      setAny(Boolean(kept.any));
      setOn(enabled);
      setKey(kept.key);
    }).catch(error => { if (active) setFailed((error as Error).message); });
    return () => { active = false; };
  }, [usable, setup]);
  if (!browser()) return null;
  async function run(change: () => Promise<boolean>) {
    setBusy(true); setFailed("");
    try {
      setOn(await change());
      void api<Kept>("/web-push").then(kept => setAny(Boolean(kept.any)), () => undefined);
    }
    catch (error) { setFailed((error as Error).message); }
    finally { setBusy(false); }
  }
  async function off(all: boolean) {
    setStuck("");
    try {
      const endpoint = capable() ? (await subscription())?.endpoint : undefined;
      await api("/web-push", { all, endpoint }, "DELETE");
    } catch (error) {
      // Nothing ended: she has to know, above all where she ends a computer that is gone.
      setStuck((error as Error).message);
      return on;
    }
    await forgetBrowser();
    return false;
  }
  const denied = usable && Notification.permission === "denied";
  const blocked = <>
    <p role="status">{tr("Der Browser blockiert Mitteilungen für diese Seite.")}</p>
    <p className="muted">{blockedHelp(installed)}</p>
  </>;
  const enable = <button type="button" className="primary" disabled={busy || !key} onClick={() => void run(() => switchOn(key))}>
    {tr(failed ? "Erneut versuchen" : dismiss ? "Mitteilungen einschalten" : "Hier einschalten")}
  </button>;
  const failure = failed && <p role="alert" className="error">{tr("Das Einschalten hat nicht geklappt: {0}").replace("{0}", () => failed)}</p>;
  if (dismiss) {
    const missing = usable && !!key && !on;
    if (installed && !missing) return null;
    return <section className="today-steps phone-setup" aria-labelledby="phone-setup">
      <div className="section-title">
        <h2 id="phone-setup">{tr("Lumen auf diesem Handy")}</h2>
        <button type="button" aria-label={tr("Hinweis dauerhaft schließen")} onClick={dismiss}><X size={18}/></button>
      </div>
      {!installed && <InstallApp><HomeScreen/></InstallApp>}
      {missing && (denied ? blocked : <>{failure}{enable}</>)}
    </section>;
  }
  const everywhere = <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => off(true))}>{tr("In allen Browsern ausschalten")}</button>;
  return <section className="browser-push" aria-labelledby="browser-push">
    <h4 id="browser-push">{tr("Dieser Browser")}</h4>
    {!usable ? window.isSecureContext && apple() && !installed ? <HomeScreen/> :
      <p>{tr(!window.isSecureContext ? "Mitteilungen brauchen eine sichere Verbindung (HTTPS)." : "Dieser Browser kann keine Mitteilungen im Hintergrund empfangen.")}</p>
      : denied ? blocked : on ? <>
        <p role="status">{tr("Eingeschaltet in diesem Browser.")}</p>
        <div className="browser-push-acts">
          <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => off(false))}>{tr("Hier ausschalten")}</button>
          {everywhere}
        </div>
        <p className="muted">{tr(iphone() ? "Was Lumen schon an die Lumen-App auf einem deiner Geräte schickt, kommt hier nicht noch einmal."
          : apple() ? "Meldet auch die Lumen-App auf diesem Gerät, kommt jede Mitteilung zweimal."
          : phone.matches ? "Lumen meldet neue Nachrichten und Anrufe auch bei geschlossenem Tab."
          : "Ein ganz beendeter Browser am Rechner meldet erst beim nächsten Start. Mit Lumen Desktop auf diesem Rechner brauchst du das hier nicht: Desktop meldet selbst, mit beidem kommt jede Mitteilung zweimal.")}</p>
      </> : <>
        {failure || <p>{tr("Lumen meldet neue Nachrichten und Anrufe auch bei geschlossenem Tab.")}</p>}
        {failed && "brave" in navigator && <p className="muted">{tr("In Brave ist der Push-Dienst ab Werk aus. Öffne brave://settings/privacy und schalte „Google-Dienste für Push-Nachrichten verwenden“ ein.")}</p>}
        <div className="browser-push-acts">
          {enable}
        </div>
        <p className="muted">{tr("In der Mitteilung stehen Chatname oder Absender, nie der Text. Sie läuft verschlüsselt über den Push-Dienst deines Browserherstellers.")}</p>
      </>}
    {/* A computer she no longer has in front of her ends here too, whatever this browser can do. */}
    {any && !on && <div className="browser-push-acts">{everywhere}</div>}
    {stuck && <p role="alert" className="error">{tr("Das Ausschalten hat nicht geklappt: {0}").replace("{0}", () => stuck)}</p>}
  </section>;
}

/** Once in Chat & Meet, while she has neither allowed nor blocked it in this browser. */
export function PushStrip() {
  const inToday = usePhoneBrowser();
  const [key, setKey] = useState(""), [busy, setBusy] = useState(false), [failed, setFailed] = useState("");
  // Her answer, said in the strip before it goes; where the browser now blocks, it stays with the way out until she closes it.
  const [said, setSaid] = useState<"" | "on" | "blocked">("");
  useEffect(() => {
    if (said !== "on") return;
    const timer = setTimeout(() => setKey(""), 8000);
    return () => clearTimeout(timer);
  }, [said]);
  useEffect(() => {
    if (inToday || !browser() || !capable() || Notification.permission !== "default" || localStorage.getItem(later)) return;
    // Read before the click, so that the click asks at once.
    void api<Kept>("/web-push").then(kept => setKey(kept.enabled ? "" : kept.key), () => undefined);
  }, [inToday]);
  if (!key || (inToday && !said)) return null;
  const gone = () => { localStorage.setItem(later, "1"); setKey(""); };
  async function on() {
    setBusy(true); setFailed("");
    try {
      if (await switchOn(key)) setSaid("on");
      else if (Notification.permission === "denied") setSaid("blocked");
    }
    catch (error) { setFailed((error as Error).message); }
    finally { setBusy(false); }
  }
  return <div className="push-strip" role="group" aria-labelledby="push-strip">
    <span id="push-strip" role={failed ? "alert" : "status"}>{said === "on" ? tr("Eingeschaltet in diesem Browser.")
      : said ? tr("Der Browser blockiert Mitteilungen für diese Seite.") + " " + blockedHelp()
      : failed ? tr("Das Einschalten hat nicht geklappt: {0}").replace("{0}", () => failed) : tr("Nachrichten auch bei geschlossenem Tab?")}</span>
    <span className="browser-push-acts">
      {said ? <button type="button" className="secondary" onClick={() => setKey("")}>{tr("Schließen")}</button> : <>
        <button type="button" className="primary" disabled={busy} onClick={() => void on()}>{tr(failed ? "Erneut versuchen" : "Einschalten")}</button>
        <button type="button" onClick={gone}>{tr("Nicht jetzt")}</button>
      </>}
    </span>
  </div>;
}
