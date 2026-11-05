import { useEffect, useRef, useState } from "react";
import { ExternalLink, KeyRound } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";

export type InboxProvider = { id: "google" | "microsoft"; configured: boolean; redirect_uri: string };
export type Flow = { id: string; provider: string; state: string; address: string; account_id: string | null;calendar_id?:string|null;purpose?:string };
const savedFlowPrefix = "lumen-inbox-oauth-flow";

export function InboxOAuth({ account, onConnected, admin, provider, availableProviders,contacts=false,calendar=false }: { account?: Pick<InboxAccount,"id"|"title"|"auth_provider">; onConnected: () => Promise<void>; admin: boolean; provider?: "google" | "microsoft"; availableProviders?: InboxProvider[];contacts?:boolean;calendar?:boolean }) {
  const savedFlow=savedFlowPrefix+(calendar?'-calendar':contacts?'-contacts':'');
  const connected=useRef(onConnected);connected.current=onConnected;
  const [providers, setProviders] = useState<InboxProvider[]>([]);
  const [identity, setIdentity] = useState<string | null>(() => sessionStorage.getItem(savedFlow));
  const [flow, setFlow] = useState<Flow | null>(null), [launch, setLaunch] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => { if(availableProviders){setProviders(availableProviders);return;} const abort = new AbortController(); void api<InboxProvider[]>("/inbox/oauth/providers", undefined, undefined, abort.signal).then(setProviders).catch(e => { if (!abort.signal.aborted) setError(e.message); }); return () => abort.abort(); }, [availableProviders]);
  useEffect(() => {
    if (!identity) { setFlow(null); return; }
    let stopped = false, timer: ReturnType<typeof setTimeout>|undefined, polling=false;
    const abort = new AbortController();
    async function poll() {
      if(stopped||polling)return;
      clearTimeout(timer);polling=true;
      try {
        const result = await api<Flow>("/inbox/oauth/flows/" + identity, undefined, undefined, abort.signal);
        if (stopped) return;
        setFlow(result);setError("");
        if (["pending", "launched"].includes(result.state)) timer = setTimeout(poll, 3000);
        if(result.state==="complete"){
          clear();
          try{await connected.current();}catch(e){if(!stopped)setError((e as Error).message);}
        }
      } catch (e) {
        if (stopped) return;
        setError((e as Error).message);
        if ([404, 410].includes((e as { status: number }).status||0)) clear();
        else timer = setTimeout(poll, 10000);
      } finally {polling=false;}
    }
    const visible=()=>{if(!document.hidden)void poll();};
    void poll();window.addEventListener("focus",visible);document.addEventListener("visibilitychange",visible);
    return () => { stopped = true; clearTimeout(timer); abort.abort();window.removeEventListener("focus",visible);document.removeEventListener("visibilitychange",visible); };
  }, [identity,savedFlow]);
  function clear() {
    if(sessionStorage.getItem(savedFlow)===identity)sessionStorage.removeItem(savedFlow);
    setIdentity(null);setLaunch("");setFlow(null);
  }
  async function run(fn: () => Promise<void>) { if (busy) return; setBusy(true); setError(""); try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }
  async function begin(provider: string) {
    const popup=native ? null : window.open("about:blank","_blank");
    if(popup)popup.opener=null;
    try {
      const result = await api<{ id: string; launch_url: string }>("/inbox/oauth/" + provider + "/start", calendar?{purpose:"calendar",calendar_id:account?.id||null}:{ account_id: account?.id || null,...(contacts?{purpose:"contacts"}:{}) });
      const launchURL=new URL(result.launch_url,location.origin);
      if(launchURL.origin!==location.origin||!launchURL.pathname.startsWith("/api/inbox/oauth/"))throw Error(tr("Ungültige Rücksprungadresse."));
      sessionStorage.setItem(savedFlow, result.id); setLaunch(result.launch_url); setIdentity(result.id);
      if(popup)popup.location.href=launchURL.href;
    } catch(error){popup?.close();throw error;}
  }
  const native = ["desktop", "mobile"].includes(new URLSearchParams(location.search).get("presentation") || "");
  const matching=(flow?.purpose||"mail")===(calendar?"calendar":contacts?"contacts":"mail")&&
    (!provider||flow?.provider===provider)&&(calendar?flow?.calendar_id:flow?.account_id)===(account?.id||null);
  return <div className="li-form-section">
    <h3><KeyRound size={18} /> {tr(calendar?account?"Kalenderzugang erneuern":"Kalender verbinden":contacts?"Google-Kontakte verbinden":account ? "Anbieterzugang erneuern" : "Direkt beim Anbieter anmelden")}</h3>
    <p className="muted">{tr(calendar?"Verbinde deinen Kalender direkt beim Anbieter. Du gibst Kalenderzugriff zum Lesen und Ändern von Terminen frei; E-Mail-Rechte gehören nicht zu dieser Anmeldung.":contacts?"Optional: Google-Kontakte nur lesen. Google fragt dich nach einer zusätzlichen Kontaktfreigabe. Deine Mailverbindung und eigene Kontakte bleiben erhalten.":"Melde dich beim Anbieter an und erlaube den Zugriff auf dein Postfach. Dein Passwort bleibt beim Anbieter. Anschließend bestätigst du das erkannte Konto hier in Inbox.")}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {!identity ? <div className="inline-actions">{providers.filter(p => (!account || p.id === account.auth_provider)&&(!provider||p.id===provider)).map(p => <div key={p.id}>
      <button type="button" className="primary" disabled={busy || !p.configured} onClick={() => void run(() => begin(p.id))}>{tr(p.id === "google" ? "Mit Google anmelden" : "Mit Microsoft anmelden")}</button>
      {!p.configured && <p className="muted">{tr(admin ? "Die direkte Anmeldung ist auf diesem Server noch nicht aktiviert. Richte sie einmal für alle Nutzer ein." : "Die Serververwaltung muss die direkte Anmeldung einmal für alle Nutzer aktivieren.")}</p>}
      {admin && !p.configured && <details><summary>{tr("Direkte Anmeldung einrichten")}</summary><p>{tr("Web-Anwendung beim Anbieter registrieren. Client-ID und Client-Secret in der geschützten Serverkonfiguration hinterlegen.")}</p><a className="button secondary" href={p.id==="google"?"https://console.cloud.google.com/apis/credentials":"https://entra.microsoft.com/"} target="_blank" rel="noopener noreferrer"><ExternalLink size={16}/>{tr(p.id==="google"?"Google-Einrichtung öffnen":"Microsoft-Einrichtung öffnen")}</a><p><code>LUMEN_INBOX_{p.id.toUpperCase()}_CLIENT_ID</code><br /><code>LUMEN_INBOX_{p.id.toUpperCase()}_CLIENT_SECRET</code></p><p>{tr("Rücksprungadresse")}: <code>{p.redirect_uri}</code></p></details>}
    </div>)}</div> : <div className="li-notice">
      {(!flow || ["pending", "launched"].includes(flow.state)) && <><p role="status">{tr("Warte auf die Anmeldung beim Anbieter. Danach hier fortfahren.")}</p>{launch && flow?.state !== "launched" && <a className="button secondary" href={launch} target={native ? undefined : "_blank"} rel="noopener noreferrer"><ExternalLink size={16} />{tr("Anmeldung im Browser öffnen")}</a>}{!launch && flow?.state === "pending" && <p>{tr("Der Browser-Link ist nicht mehr verfügbar. Diese Anmeldung abbrechen und erneut beginnen.")}</p>}</>}
      {flow?.state === "ready" && !matching && <p>{tr("Diese Anmeldung gehört zu einem anderen Konto. Öffne dessen Einstellungen oder brich diese Anmeldung ab.")}</p>}
      {flow?.state === "ready" && matching && <OAuthConfirmation key={flow.id} flow={flow} accountTitle={account?.title} onCancel={clear}
        onConnected={async()=>{clear();await onConnected();}}/>}
      {flow && ["failed", "cancelled"].includes(flow.state) && <p role="status">{tr("Anmeldung nicht abgeschlossen. Bitte erneut beginnen.")}</p>}
      {flow?.state !== "complete" && !(flow?.state==="ready" && matching) && <button type="button" disabled={busy} onClick={() => void run(async () => { await api("/inbox/oauth/flows/" + identity + "/cancel", {}); clear(); })}>{tr("Anmeldung abbrechen")}</button>}
    </div>}
  </div>;
}


export function OAuthConfirmation({flow,accountTitle,onConnected,onCancel}:{flow:Flow;accountTitle?:string;onConnected:()=>Promise<void>;onCancel:()=>void}) {
  const [title,setTitle]=useState(accountTitle||flow.address.slice(0,100));
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  const calendar=flow.purpose==="calendar",contacts=flow.purpose==="contacts",existing=Boolean(flow.account_id||flow.calendar_id);
  async function confirm() {
    if(busy)return;
    setBusy(true);setError("");
    try {
      const result=await api<{id:string}>("/inbox/oauth/flows/"+flow.id+"/confirm",
        {title:accountTitle||title,store_credentials:true});
      if(calendar)await api("/calendar/accounts/"+result.id+"/sync",{});
      await onConnected();
    } catch(e){setError((e as Error).message);} finally{setBusy(false);}
  }
  async function cancel(){
    if(busy)return;
    setBusy(true);setError("");
    try{await api("/inbox/oauth/flows/"+flow.id+"/cancel",{});onCancel();}
    catch(e){if([404,410].includes((e as {status?:number}).status||0))onCancel();else setError((e as Error).message);}
    finally{setBusy(false);}
  }
  return <form className="li-oauth-review" onSubmit={e=>{e.preventDefault();void confirm();}}>
    <h4>{flow.address}</h4>
    <p>{tr(calendar?"Dieses Konto ausschließlich als Kalenderverbindung einrichten? Änderungen benötigen weiterhin deine Freigabe in Lumen.":contacts?"Dieses Google-Adressbuch nur lesend mit Lumen verbinden? Eigene Kontakte werden dabei nicht überschrieben.":existing?"Die Verbindung wird für dieses Konto erneuert. Signatur, Regeln und Nachrichtenbezüge bleiben erhalten.":"Dieses Konto mit Inbox verbinden?")}</p>
    {!existing&&<details><summary>{tr("Kontoname ändern")}</summary><label>{tr("Kontoname")}<input required maxLength={100} value={title} onChange={e=>setTitle(e.target.value)}/></label></details>}
    <p className="muted">{tr("Mit der Bestätigung erlaubst du Lumen, den Anbieterzugang verschlüsselt auf diesem Server zu speichern. Der Serverbetreiber kann ihn entschlüsseln.")}</p>
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="inline-actions"><button className="primary" disabled={busy||!title.trim()||(calendar&&!!flow.calendar_id&&!accountTitle)}>{tr(contacts?"Kontakte verbinden":existing?"Verbindung erneuern":calendar?"Kalender verbinden":"Konto verbinden")}</button>
    <button type="button" disabled={busy} onClick={()=>void cancel()}>{tr("Anmeldung abbrechen")}</button></div>
  </form>;
}
