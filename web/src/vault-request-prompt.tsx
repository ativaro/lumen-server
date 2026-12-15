import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { VaultBrowser } from "./vault";
import { mcpRequestProblem, VaultRequestPlan, VaultRequestStatus, VaultTargetApproval, type VaultUseRequest } from "./vault-assistant";
import type { SharedVault } from "./vault-sharing";

export function VaultRequestContent({userId,request,shared,persistentUnlock,refresh}: {
  userId:string;request:VaultUseRequest;shared?:SharedVault;persistentUnlock:boolean;refresh:()=>Promise<void>;
}) {
  if(request.expired||request.state!=="pending")
    return <article className="vault-use-request"><VaultRequestPlan row={request}/>{request.state==="completed"&&request.action.kind==="mcp"?<VaultRequestStatus row={request} metadataFresh/>:<p role="status">{tr("Diese Anfrage ist nicht mehr offen.")}</p>}</article>;
  if(mcpRequestProblem(request)||request.target_approval_required!==false)
    return <article className="vault-use-request"><VaultRequestPlan row={request}/><VaultTargetApproval row={request} refresh={refresh}/></article>;
  return <VaultBrowser key={request.id} userId={userId} scope={request.scope} shared={shared}
    storageReady={false} onDirty={()=>{}} persistentUnlock={persistentUnlock} requestId={request.id}/>;
}

export function VaultRequestPrompt({userId, unlockedScope}: {userId: string; unlockedScope: string | null}) {
  const seen = useRef(new Set<string>());
  const current = useRef<VaultUseRequest | null>(null);
  const [request, setRequest] = useState<VaultUseRequest | null>(null);
  const [shared, setShared] = useState<SharedVault[]>([]);
  const [error, setError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => { current.current = null; setRequest(null); };
  useEffect(() => { seen.current.clear(); close(); setShared([]); setError(""); }, [userId]);
  useEffect(() => {
    let active = true, loading = false;
    const controller = new AbortController();
    const poll = async () => {
      if (loading || document.hidden) return;
      loading = true;
      try {
        const rows = await api<VaultUseRequest[]>("/vault/assistant/requests", undefined, undefined, controller.signal);
        if (!active) return;
        const pending = rows.filter(r => r.state === "pending" && !r.expired);
        if (current.current) {
          const row = rows.find(r => r.id === current.current?.id);
          if (!row || row.expired) close();
          else { current.current = row; setRequest(row); }
          return;
        }
        // Respect another active modal; do not steal focus or stack password prompts.
        if (document.querySelector("dialog[open]")) return;
        const next = pending.find(r => !seen.current.has(r.id));
        if (!next) return;
        if (next.scope === unlockedScope) { seen.current.add(next.id); return; }
        const members = next.scope === "personal" ? [] : await api<SharedVault[]>("/vault/shared", undefined, undefined, controller.signal);
        if (!active) return;
        if (next.scope !== "personal" && !members.some(v => next.scope === "shared/" + v.id)) return;
        seen.current = new Set([...seen.current].filter(id => rows.some(r => r.id === id)));
        seen.current.add(next.id);
        setShared(members); setError(""); current.current = next; setRequest(next);
      } catch { if(active) close(); /* Never prompt from stale authorization data. */ }
      finally { loading = false; }
    };
    void poll(); const timer = setInterval(() => void poll(), 2000);
    document.addEventListener("visibilitychange", poll);
    return () => { active = false; controller.abort(); clearInterval(timer); document.removeEventListener("visibilitychange", poll); };
  }, [userId, unlockedScope]);
  useEffect(() => {
    if (!request) return;
    const previous = document.activeElement;
    dialog.current?.showModal();
    return () => { if (previous instanceof HTMLElement && previous.isConnected) previous.focus(); };
  }, [request?.id]);
  if (!request) return null;
  return <dialog ref={dialog} className="vault-request-dialog" aria-labelledby="vault-request-title"
    onCancel={e => { e.preventDefault(); close(); }}>
    <header><h2 id="vault-request-title">{tr("Lumen Zugriff prüfen")}</h2>
      <button type="button" aria-label={tr("Zugriffsanfrage schließen")} onClick={close}>×</button></header>
    <p>{tr("Prüfe das Dienstziel und den angefragten Ablauf. Zugangsdaten bleiben im Tresor, bis du den Zugriff konkret erlaubst.")}</p>
    {error && <p role="alert">{error}</p>}
    <VaultRequestContent userId={userId} request={request}
      shared={shared.find(v => request.scope === "shared/" + v.id)} persistentUnlock
      refresh={async()=>{
        const row=await api<VaultUseRequest>(`/vault/assistant/requests/${request.id}`);
        if(current.current?.id===row.id) { current.current=row;setRequest(row); }
      }}/>
    <footer><button type="button" onClick={close}>{tr("Später")}</button>
      <button type="button" onClick={() => {
        void api(`/vault/assistant/requests/${request.id}/decline`, {}).then(close).catch(e => setError(e.message));
      }}>{tr("Ablehnen")}</button></footer>
  </dialog>;
}
