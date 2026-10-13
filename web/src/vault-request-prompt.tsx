import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { VaultBrowser } from "./vault";
import type { VaultUseRequest } from "./vault-assistant";
import type { SharedVault } from "./vault-sharing";

export function VaultRequestPrompt({userId, unlockedScope}: {userId: string; unlockedScope: string | null}) {
  const seen = useRef(new Set<string>());
  const current = useRef<VaultUseRequest | null>(null);
  const [request, setRequest] = useState<VaultUseRequest | null>(null);
  const [shared, setShared] = useState<SharedVault[]>([]);
  const [error, setError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => { current.current = null; setRequest(null); };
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
      } catch { /* Existing connection UI reports offline/auth failures. Never prompt on stale data. */ }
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
    <header><h2 id="vault-request-title">{tr("Lumen Vault entsperren")}</h2>
      <button type="button" aria-label={tr("Entsperranfrage schließen")} onClick={close}>×</button></header>
    <p>{tr("Lumen benötigt diesen Tresoreintrag. Entsperre den Tresor hier. Die konkrete Aktion bestätigst du danach separat.")}</p>
    {error && <p role="alert">{error}</p>}
    <VaultBrowser key={request.id} userId={userId} scope={request.scope}
      shared={shared.find(v => request.scope === "shared/" + v.id)} storageReady={false}
      onDirty={() => {}} persistentUnlock requestId={request.id} />
    <footer><button type="button" onClick={close}>{tr("Später")}</button>
      <button type="button" onClick={() => {
        void api(`/vault/assistant/requests/${request.id}/decline`, {}).then(close).catch(e => setError(e.message));
      }}>{tr("Ablehnen")}</button></footer>
  </dialog>;
}
