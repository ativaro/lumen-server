import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, setCsrf, type Profile } from "./api";
import { VaultPage } from "./vault";
import { VaultRequestContent } from "./vault-request-prompt";
import type { VaultUseRequest } from "./vault-assistant";
import type { SharedVault } from "./vault-sharing";
import { tr, useLanguage, textsReady } from "./i18n";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/600.css";
import "./style.css";
import "./mobile-vault.css";
import "./appearance.css";

const requestUuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
function requestId() {
  const url=new URL(location.href), keys=[...url.searchParams.keys()];
  if(!keys.length&&!url.hash) return null;
  const id=url.searchParams.get("vault_request");
  if(url.hash||keys.length!==1||keys[0]!=="vault_request"||!id||!requestUuid.test(id)) throw Error(tr("Diese Anfrage ist nicht gültig."));
  return id;
}
export function MobileVaultRequest({userId,id}:{userId:string;id:string}) {
  const [request,setRequest]=useState<VaultUseRequest|null>(null),[shared,setShared]=useState<SharedVault|undefined>(),[error,setError]=useState("");
  const [reload,setReload]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();let loading=false;
    setRequest(null);setShared(undefined);setError("");
    const load=async()=>{
      if(loading||document.hidden)return;loading=true;
      try {
        const row=await api<VaultUseRequest>(`/vault/assistant/requests/${id}`,undefined,undefined,controller.signal);
        if(row.id!==id||row.expired)throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
        const members=row.scope==="personal"?[]:await api<SharedVault[]>("/vault/shared",undefined,undefined,controller.signal);
        const member=members.find(v=>row.scope==="shared/"+v.id);
        if(row.scope!=="personal"&&!member)throw Error(tr("Diese Anfrage ist nicht mehr verfügbar."));
        if(!controller.signal.aborted){setShared(member);setRequest(row);setError("");}
      } catch(cause) {
        if(!controller.signal.aborted){setRequest(null);setError(cause instanceof Error?cause.message:tr("Diese Anfrage ist nicht mehr verfügbar."));}
      } finally {loading=false;}
    };
    void load();const timer=setInterval(()=>void load(),2000);
    document.addEventListener("visibilitychange",load);
    return()=>{controller.abort();clearInterval(timer);document.removeEventListener("visibilitychange",load);};
  },[userId,id,reload]);
  return <section className="mobile-vault-request"><h1>{tr("Lumen Zugriff prüfen")}</h1>
    <p>{tr("Prüfe das Dienstziel und den angefragten Ablauf. Zugangsdaten bleiben im Tresor, bis du den Zugriff konkret erlaubst.")}</p>
    {error?<p role="alert">{tr(error)}</p>:request?<VaultRequestContent userId={userId} request={request} shared={shared} persistentUnlock={false} refresh={async()=>setReload(v=>v+1)}/>:<p role="status">{tr("Anfrage wird geprüft …")}</p>}
    <div className="mobile-vault-request-actions">{request?.state==="pending"&&request.target_approval_required&&<button type="button" className="secondary" onClick={()=>{
      void api(`/vault/assistant/requests/${request.id}/decline`,{}).then(()=>setReload(v=>v+1)).catch(e=>setError(e.message));
    }}>{tr("Ablehnen")}</button>}
    <button type="button" className="secondary" onClick={()=>setReload(v=>v+1)}>{tr("Erneut prüfen")}</button></div>
  </section>;
}

// Session cookie stays HttpOnly; opt-in device unlock uses the narrowly scoped native Keychain bridge.
function MobileVault() {
  useLanguage();
  const [selection]=useState(()=>{try{return {id:requestId(),error:""};}catch(e){return {id:null,error:e instanceof Error?e.message:tr("Diese Anfrage ist nicht gültig.")};}});
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const [dirty, setDirty] = useState(false);
  const action = (fn: () => Promise<void>) => {
    setError("");
    void fn().catch((cause: unknown) => {
      if ((cause as { status?: number })?.status === 401) { setExpired(true); setProfile(null); }
      setError(cause instanceof Error ? cause.message : tr("Die Anfrage ist fehlgeschlagen."));
    });
  };
  useEffect(() => {
    const controller = new AbortController();
    void api<Profile>("/me", undefined, undefined, controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      setCsrf(value.user.csrf, value.user.id); setProfile(value);
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) { setExpired(true); setError(cause instanceof Error ? cause.message : tr("Anmeldung erforderlich.")); }
    });
    return () => { controller.abort(); setCsrf(""); };
  }, []);
  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [dirty]);
  return <main className="mobile-vault" aria-label="Lumen Vault">
    {error && <div role="alert" className="mobile-vault-error">{tr(error)}</div>}
    {expired ? <p>{tr("Schließe den Tresor und verbinde dich in Lumen Mobile erneut mit dem Server.")}</p>
      : selection.error ? <p role="alert">{tr(selection.error)}</p>
      : profile ? selection.id ? <MobileVaultRequest key={profile.user.id} userId={profile.user.id} id={selection.id}/>
        : <VaultPage userId={profile.user.id} action={action} dirty={setDirty} persistentUnlock={false}/>
      : <p role="status">{tr("Lumen Vault wird geladen …")}</p>}
  </main>;
}
void textsReady.then(() => createRoot(document.getElementById("root")!).render(<MobileVault/>));
