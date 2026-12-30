import { useEffect, useRef, useState } from "react";
import { ExternalLink, KeyRound } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { CopyValue, MainAddress, RedirectAddress } from "./mcp-login";
import "./service-setup.css";
import {AccountRead, type ReadCheck} from "./account-read";
import type { InboxAccount } from "./inbox-accounts";

// `server_setting` and `client_id` (what was entered in Settings) are told the server administration only.
export type InboxProvider = { id: "microsoft"; configured: boolean; redirect_uri: string; server_setting?: boolean; client_id?: string | null };
export type Flow = { id: string; provider: string; state: string; address: string; account_id: string | null;calendar_id?:string|null;purpose?:string };
const savedFlowPrefix = "lumen-inbox-oauth-flow";

export function InboxOAuth({ account, onConnected, admin, provider, availableProviders,calendar=false }: { account?: Pick<InboxAccount,"id"|"title"|"auth_provider">; onConnected: () => Promise<void>; admin: boolean; provider?: "microsoft"; availableProviders?: InboxProvider[];calendar?:boolean }) {
  const savedFlow=savedFlowPrefix+(calendar?'-calendar':'');
  const connected=useRef(onConnected);connected.current=onConnected;
  const [providers, setProviders] = useState<InboxProvider[]>([]);
  const [identity, setIdentity] = useState<string | null>(() => sessionStorage.getItem(savedFlow));
  const [main, setMain] = useState('');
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
      const result = await api<{ id: string; launch_url: string } | { main_address: string }>("/inbox/oauth/" + provider + "/start", calendar?{purpose:"calendar",calendar_id:account?.id||null}:{ account_id: account?.id || null });
      if ("main_address" in result) {popup?.close();setMain(result.main_address);return;}
      const launchURL=new URL(result.launch_url,location.origin);
      if(launchURL.origin!==location.origin||!launchURL.pathname.startsWith("/api/inbox/oauth/"))throw Error(tr("Ungültige Rücksprungadresse."));
      sessionStorage.setItem(savedFlow, result.id); setLaunch(result.launch_url); setIdentity(result.id);
      if(popup)popup.location.href=launchURL.href;
    } catch(error){popup?.close();throw error;}
  }
  const native = ["desktop", "mobile"].includes(new URLSearchParams(location.search).get("presentation") || "");
  const matching=(flow?.purpose||"mail")===(calendar?"calendar":"mail")&&
    (!provider||flow?.provider===provider)&&(calendar?flow?.calendar_id:flow?.account_id)===(account?.id||null);
  return <div className="li-form-section">
    <h3><KeyRound size={18} /> {tr(calendar?account?"Kalenderzugang erneuern":"Kalender verbinden":account ? "Anbieterzugang erneuern" : "Direkt beim Anbieter anmelden")}</h3>
    <p className="muted">{tr(calendar?"Verbinde deinen Kalender direkt beim Anbieter. Du gibst Kalenderzugriff zum Lesen und Ändern von Terminen frei; E-Mail-Rechte gehören nicht zu dieser Anmeldung.":"Melde dich beim Anbieter an und erlaube den Zugriff auf dein Postfach. Dein Passwort bleibt beim Anbieter. Anschließend bestätigst du das erkannte Konto hier in Inbox.")}</p>
    {error && <p className="error" role="alert">{error}</p>}
    {main ? <MainAddress address={main}/> : !identity ? <div className="inline-actions">{providers.filter(p => (!account || p.id === account.auth_provider)&&(!provider||p.id===provider)).map(p => <div key={p.id}>
      <button type="button" className="primary" disabled={busy || !p.configured} onClick={() => void run(() => begin(p.id))}>{tr("Mit Microsoft anmelden")}</button>
      {!p.configured && <p className="muted">{tr(admin ? "Die direkte Anmeldung ist auf diesem Server noch nicht aktiviert. Richte sie einmal für alle Nutzer ein." : "Die Serververwaltung muss die direkte Anmeldung einmal für alle Nutzer aktivieren.")}</p>}
      {admin && !p.configured && <a className="button secondary" href="/?app=settings&section=microsoft">{tr("In den Einstellungen einrichten")}</a>}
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
  const calendar=flow.purpose==="calendar",existing=Boolean(flow.account_id||flow.calendar_id);
  async function confirm() {
    if(busy)return;
    setBusy(true);setError("");
    try {
      await api("/inbox/oauth/flows/"+flow.id+"/confirm",
        {title:accountTitle||title,store_credentials:true});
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
    <p>{tr(calendar?"Dieses Konto ausschließlich als Kalenderverbindung einrichten? Änderungen benötigen weiterhin deine Freigabe in Lumen.":existing?"Die Verbindung wird für dieses Konto erneuert. Signatur, Regeln und Nachrichtenbezüge bleiben erhalten.":"Dieses Konto mit Inbox verbinden?")}</p>
    {!existing&&<details><summary>{tr("Kontoname ändern")}</summary><label>{tr("Kontoname")}<input required maxLength={100} value={title} onChange={e=>setTitle(e.target.value)}/></label></details>}
    <p className="muted">{tr("Mit der Bestätigung erlaubst du Lumen, den Anbieterzugang verschlüsselt auf diesem Server zu speichern. Der Serverbetreiber kann ihn entschlüsseln.")}</p>
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="inline-actions"><button className="primary" disabled={busy||!title.trim()||(calendar&&!!flow.calendar_id&&!accountTitle)}>{tr(existing?"Verbindung erneuern":calendar?"Kalender verbinden":"Konto verbinden")}</button>
    <button type="button" disabled={busy} onClick={()=>void cancel()}>{tr("Anmeldung abbrechen")}</button></div>
  </form>;
}

/** Settings → „Outlook und Microsoft 365“: the one application of this server at Microsoft, for its administration. */
export function MicrosoftSetup() {
  const [app,setApp]=useState<InboxProvider>(),[busy,setBusy]=useState(false),[error,setError]=useState(""),[saved,setSaved]=useState("");
  const [missing,setMissing]=useState("");
  const [linked,setLinked]=useState<{store:"mail"|"calendar";id:string;title:string;read_check?:ReadCheck;sign_in_ended?:boolean}[]|null>(null);
  async function load(){
    const provider=(await api<InboxProvider[]>("/inbox/oauth/providers"))[0];
    setApp(provider);setMissing("");setLinked(null);
    if(!provider?.configured)return;
    const [mail,calendar]=await Promise.all([
      api<InboxAccount[]>("/inbox/accounts"),
      api<{id:string;title:string;provider?:string;read_check?:ReadCheck;sign_in_ended?:boolean}[]>("/calendar/accounts")
    ]).catch(()=>[null,null] as const);
    if(Array.isArray(mail)&&Array.isArray(calendar))setLinked([
      ...mail.filter(a=>a.auth_provider===provider.id).map(a=>({...a,store:"mail" as const})),
      ...calendar.filter(a=>a.provider===provider.id).map(a=>({...a,store:"calendar" as const}))
    ]);
  }
  function progress(form:HTMLFormElement) {
    const data=new FormData(form);
    const id=String(data.get("client_id")||"").trim(),secret=data.get("client_secret");
    setMissing(!id&&!secret?tr("Es fehlen noch die Anwendungs-ID und der geheime Clientschlüssel.")
      :!id?tr("Die Kennung fehlt noch."):!secret?tr("Der geheime Clientschlüssel fehlt noch.")
      :tr("Speichere die Angaben, um dein Konto zu verbinden."));
  }
  useEffect(()=>{void load().catch(e=>setError(e.message));},[]);
  async function change(method:"PUT"|"DELETE",body:object,done:string) {
    setBusy(true);setError("");setSaved("");
    try{await api("/inbox/oauth/providers/microsoft",body,method);await load();setSaved(done);return true;}
    catch(e){setError((e as Error).message);return false;}
    finally{setBusy(false);}
  }
  if(!app)return error?<p className="error" role="alert">{error}</p>:null;
  return <section className="panel form-panel service-setup">
    <p>{tr(app.server_setting?"Die Angaben stehen in der Servereinstellung. Ändern kannst du sie nur dort."
      :app.configured?"Angaben gespeichert. Ob sie stimmen, siehst du, wenn du selbst in Inbox dein Postfach oder deinen Kalender verbindest."
      :"Noch nicht eingerichtet. Du machst das einmal, danach kann jede Person ihr Postfach und ihren Kalender verbinden.")}</p>
    <ol>
      <li><p>{tr("Öffne die Microsoft-Verwaltung, dort „App-Registrierungen“ → „Neue Registrierung“. Den Namen wählst du frei, zum Beispiel „Lumen“.")}</p>
        <CopyValue label={tr("Name")} value="Lumen"/>
        <a className="button secondary" href="https://entra.microsoft.com/" target="_blank" rel="noopener noreferrer">{tr("Microsoft-Einrichtung öffnen")} ↗</a></li>
      <li><p>{tr("Bei „Unterstützte Kontotypen“ wählst du Konten in beliebigen Organisationsverzeichnissen und persönliche Microsoft-Konten.")}</p></li>
      <li><p>{tr("Bei „Umleitungs-URI“ wählst du die Plattform „Web“ und trägst diese Adresse ein:")}</p>
        <RedirectAddress address={app.redirect_uri}/></li>
      <li><p>{tr("Unter „API-Berechtigungen“ → „Berechtigung hinzufügen“ → „Microsoft Graph“ → „Delegierte Berechtigungen“ fügst du diese hinzu:")}</p>
        <CopyValue label={tr("Schnittstelle")} value="Microsoft Graph"/>
        {["openid","email","profile","offline_access","IMAP.AccessAsUser.All","SMTP.Send","Calendars.ReadWrite"].map(right=><CopyValue key={right} label={tr("Berechtigung")} value={right}/>)}</li>
      <li><p>{tr("Unter „Zertifikate & Geheimnisse“ → „Neuer geheimer Clientschlüssel“ kopierst du den „Wert“, nicht die „Geheime ID“. Microsoft zeigt ihn nur einmal, und er läuft ab.")}{" "}
        {tr(app.server_setting?"Dann gehört ein neuer in die Servereinstellung.":"Dann trägst du hier einen neuen ein.")}</p></li>
      <li><p>{tr(app.server_setting?"Die „Anwendungs-ID (Client)“ und der Wert stehen bei dir in der Servereinstellung."
        :"Trag hier die „Anwendungs-ID (Client)“ von der Übersichtsseite und den Wert ein.")}</p></li>
    </ol>
    {!app.server_setting&&<form className="service-client" onInput={e=>progress(e.currentTarget)} key={app.client_id??""} onSubmit={e=>{e.preventDefault();const form=e.currentTarget;
      void change("PUT",Object.fromEntries(new FormData(form)),tr("Gespeichert.")).then(ok=>{if(ok)form.reset();});}}>
      <label>{tr("Anwendungs-ID (Client)")}<input name="client_id" required maxLength={200} autoComplete="off" spellCheck={false} defaultValue={app.client_id??""}/></label>
      <label>{tr("Geheimer Clientschlüssel (Wert)")}<input name="client_secret" type="password" required maxLength={1000} autoComplete="new-password" placeholder={app.client_id?tr("Gespeichert. Zum Ändern neu eintragen."):""}/></label>
      <div className="service-steps">
        <button className="primary" disabled={busy}>{tr("Speichern")}</button>
        {app.client_id&&<button type="button" className="secondary" disabled={busy} onClick={()=>{if(window.confirm(tr("Angaben entfernen? Lumen kann Microsoft-Konten erst wieder abrufen, wenn dieselbe Anwendungs-ID eingetragen ist.")))void change("DELETE",{},tr("Entfernt."));}}>{tr("Entfernen")}</button>}
      </div>
    </form>}
    <p className="muted">{tr("Postfächer in Microsoft 365 brauchen dort außerdem IMAP und authentifiziertes SMTP. Eine andere Anwendungs-ID beendet bestehende Anmeldungen. Danach muss jede Person ihr Konto neu verbinden.")}</p>
    <p role="status">{missing||tr(!app.configured?"Es fehlen noch die Anwendungs-ID und der geheime Clientschlüssel."
      :linked?.length===0?"Die Anwendung ist eingerichtet. Verbinde dein Konto in Inbox, um den Zugriff zu prüfen."
      :"Die Anwendung ist eingerichtet. Den Abruf siehst du in Inbox unter Konten.")}</p>
    {!missing&&linked?.map(account=><div key={account.store+account.id}>
      <strong>{account.title}</strong>
      {account.sign_in_ended?<p>{tr("Neue Anmeldung nötig")}</p>:<AccountRead store={account.store} id={account.id} name={account.title} initial={account.read_check}/>}
    </div>)}
    {app.configured&&<a href="/?app=inbox&area=accounts">{tr("Konten")}</a>}
    {saved&&<p role="status">{saved}</p>}
    {error&&<p className="error" role="alert">{error}</p>}
  </section>;
}
