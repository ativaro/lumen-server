// Mitteilungen in this browser (Web Push). Switched on only by her click, never asked at page load. The server keeps
// the subscription with her session (`rust/src/web_push.rs`), the service worker (`public/sw.js`) shows what arrives.
import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";

// `any`: one of her browsers is switched on, this one or another.
type Kept = { key: string; enabled: boolean; any?: boolean };

// The native windows have their own Mitteilungen.
const browser = () => !isDesktopPresentation() && !isMobilePresentation();
// iPhone and iPad have Web Push only for Lumen on the Home Screen (iOS 16.4); iPads also call themselves a Mac.
const apple = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || navigator.maxTouchPoints > 1 && /Macintosh/.test(navigator.userAgent);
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

/** What she has read elsewhere leaves this browser's screen while a page is open. */
export async function closeRead() {
  if (!browser() || !capable()) return;
  for (const shown of await (await registration())?.getNotifications() ?? []) {
    if (!shown.data?.id) continue;
    const read = await api<{ read: boolean; resolved: boolean; archived: boolean }>("/notifications/" + shown.data.id)
      .then(notice => notice.read || notice.resolved || notice.archived, error => (error as { status?: number }).status === 404);
    if (read) shown.close();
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

/** The block „Dieser Browser“ above „Zustellung und Ruhezeit“. */
export function BrowserPush() {
  const [key, setKey] = useState(""), [on, setOn] = useState(false), [busy, setBusy] = useState(false), [failed, setFailed] = useState("");
  const [any, setAny] = useState(false), [stuck, setStuck] = useState("");
  const usable = capable();
  useEffect(() => {
    if (!browser()) return;
    void api<Kept>("/web-push").then(async kept => {
      setAny(Boolean(kept.any));
      setOn(usable && kept.enabled && Notification.permission === "granted" && Boolean(await subscription()));
      setKey(kept.key);
    }, error => setFailed((error as Error).message));
  }, []);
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
  const everywhere = <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => off(true))}>{tr("In allen Browsern ausschalten")}</button>;
  return <section className="browser-push" aria-labelledby="browser-push">
    <h4 id="browser-push">{tr("Dieser Browser")}</h4>
    {!usable ? <p>{tr(!window.isSecureContext ? "Mitteilungen brauchen eine sichere Verbindung (HTTPS)." : apple() ? "Dafür muss Lumen auf den Home-Bildschirm: in Safari „Teilen“ → „Zum Home-Bildschirm“, dann von dort öffnen (ab iOS 16.4)." : "Dieser Browser kann keine Mitteilungen im Hintergrund empfangen.")}</p>
      : denied ? <>
        <p role="status">{tr("Der Browser blockiert Mitteilungen für diese Seite.")}</p>
        <p className="muted">{tr(apple() ? "Erlaube sie in den Einstellungen des Geräts unter „Mitteilungen“ → Lumen und öffne Lumen neu." : "Ändere das über das Symbol links neben der Adresse bei „Benachrichtigungen“ und lade die Seite neu.")}</p>
      </> : on ? <>
        <p role="status">{tr("Eingeschaltet in diesem Browser.")}</p>
        <div className="browser-push-acts">
          <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => off(false))}>{tr("Hier ausschalten")}</button>
          {everywhere}
        </div>
        <p className="muted">{tr(iphone() ? "Was Lumen schon an die Lumen-App auf einem deiner Geräte schickt, kommt hier nicht noch einmal."
          : apple() ? "Meldet auch die Lumen-App auf diesem Gerät, kommt jede Mitteilung zweimal." : "Ein ganz beendeter Browser am Rechner meldet erst beim nächsten Start. Mit Lumen Desktop auf diesem Rechner brauchst du das hier nicht: Desktop meldet selbst, mit beidem kommt jede Mitteilung zweimal.")}</p>
      </> : <>
        <p role={failed ? "alert" : undefined} className={failed ? "error" : undefined}>{failed ? tr("Das Einschalten hat nicht geklappt: {0}").replace("{0}", () => failed) : tr("Lumen meldet neue Nachrichten und Anrufe auch bei geschlossenem Tab.")}</p>
        {failed && "brave" in navigator && <p className="muted">{tr("In Brave ist der Push-Dienst ab Werk aus. Öffne brave://settings/privacy und schalte „Google-Dienste für Push-Nachrichten verwenden“ ein.")}</p>}
        <div className="browser-push-acts">
          <button type="button" className="primary" disabled={busy || !key} onClick={() => void run(() => switchOn(key))}>{tr(failed ? "Erneut versuchen" : "Hier einschalten")}</button>
        </div>
        <p className="muted">{tr("In der Mitteilung stehen Chatname oder Absender, nie der Text. Sie läuft verschlüsselt über den Push-Dienst deines Browserherstellers.")}</p>
      </>}
    {/* A computer she no longer has in front of her ends here too, whatever this browser can do. */}
    {any && !on && <div className="browser-push-acts">{everywhere}</div>}
    {stuck && <p role="alert" className="error">{tr("Das Ausschalten hat nicht geklappt: {0}").replace("{0}", () => stuck)}</p>}
  </section>;
}

const later = "lumen:web-push-later";

/** Once in Chat & Meet, while she has neither allowed nor blocked it in this browser. */
export function PushStrip() {
  const [key, setKey] = useState(""), [busy, setBusy] = useState(false), [failed, setFailed] = useState("");
  // Her answer, said in the strip before it goes; where the browser now blocks, it stays with the way out until she closes it.
  const [said, setSaid] = useState<"" | "on" | "blocked">("");
  useEffect(() => {
    if (said !== "on") return;
    const timer = setTimeout(() => setKey(""), 8000);
    return () => clearTimeout(timer);
  }, [said]);
  useEffect(() => {
    if (!browser() || !capable() || Notification.permission !== "default" || localStorage.getItem(later)) return;
    // Read before the click, so that the click asks at once.
    void api<Kept>("/web-push").then(kept => setKey(kept.enabled ? "" : kept.key), () => undefined);
  }, []);
  if (!key) return null;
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
      : said ? tr("Der Browser blockiert Mitteilungen für diese Seite.") + " " + tr(apple() ? "Erlaube sie in den Einstellungen des Geräts unter „Mitteilungen“ → Lumen und öffne Lumen neu." : "Ändere das über das Symbol links neben der Adresse bei „Benachrichtigungen“ und lade die Seite neu.")
      : failed ? tr("Das Einschalten hat nicht geklappt: {0}").replace("{0}", () => failed) : tr("Nachrichten auch bei geschlossenem Tab?")}</span>
    <span className="browser-push-acts">
      {said ? <button type="button" className="secondary" onClick={() => setKey("")}>{tr("Schließen")}</button> : <>
        <button type="button" className="primary" disabled={busy} onClick={() => void on()}>{tr(failed ? "Erneut versuchen" : "Einschalten")}</button>
        <button type="button" onClick={gone}>{tr("Nicht jetzt")}</button>
      </>}
    </span>
  </div>;
}
