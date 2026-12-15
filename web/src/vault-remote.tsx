import {useEffect, useRef, useState} from "react";
import {Fingerprint, Smartphone, X} from "lucide-react";
import {api} from "./api";
import {tr} from "./i18n";
import {newRemoteUnlock, remoteCode, type RemoteUnlockRequest} from "./vault-remote-crypto";
import type {CredentialBundle} from "./vault-crypto";

export function VaultRemoteUnlock({userId, versionId, accept}: {
  userId: string; versionId: string; accept: (bundle: CredentialBundle, version: string, signal: AbortSignal) => Promise<void>;
}) {
  const [pending, setPending] = useState<RemoteUnlockRequest | null>(null);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState("");
  const operation = useRef<{controller: AbortController; key: Awaited<ReturnType<typeof newRemoteUnlock>> | null; id?: string} | null>(null);
  const callback = useRef(accept); callback.current = accept;
  const cancel = () => {
    const old = operation.current; operation.current = null;
    old?.controller.abort(); old?.key?.close();
    if (old?.id) void api(`/vault/unlock-requests/${old.id}/cancel`, {}).catch(() => {});
  };
  useEffect(() => {
    const hide = () => { if (document.hidden) { cancel(); setPending(null); setBusy(false); } };
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", cancel);
    return () => { document.removeEventListener("visibilitychange", hide); window.removeEventListener("pagehide", cancel); cancel(); };
  }, [userId, versionId]);
  async function start() {
    cancel(); setMessage(""); setBusy(true);
    const active = {controller: new AbortController(), key: null, id: undefined} as NonNullable<typeof operation.current>;
    operation.current = active;
    const signal = active.controller.signal;
    try {
      const key = await newRemoteUnlock(userId, versionId);
      if (signal.aborted) { key.close(); return; }
      active.key = key; active.id = key.request.id;
      const {user_id: _user, ...body} = key.request;
      const row = await api<RemoteUnlockRequest>("/vault/unlock-requests", body, "POST", signal);
      if (row.id !== key.request.id || row.user_id !== userId || row.version_id !== versionId ||
          row.public_key !== key.request.public_key || row.verification_code !== await remoteCode(row, userId))
        throw Error(tr("Ungültige Tresoranfrage."));
      setPending(row);
      while (!signal.aborted) {
        if (!Number.isFinite(Date.parse(row.expires)) || Date.parse(row.expires) <= Date.now()) throw Error(tr("Die Erlaubnis ist abgelaufen. Bitte erneut anfragen."));
        const status = await api<RemoteUnlockRequest>(`/vault/unlock-requests/${row.id}`, undefined, undefined, signal);
        if (status.state === "approved") {
          const result = await api<{ciphertext: string}>(`/vault/unlock-requests/${row.id}/consume`, {}, "POST", signal);
          const bundle = await key.open(result.ciphertext, row);
          if (!signal.aborted) await callback.current(bundle, versionId, signal);
          return;
        }
        if (status.state !== "pending") throw Error(tr(status.state === "declined" ? "Auf dem iPhone abgelehnt." : "Die Erlaubnis ist nicht mehr gültig."));
        await new Promise<void>(resolve => {
          const done = () => { clearTimeout(timer); signal.removeEventListener("abort", done); resolve(); };
          const timer = setTimeout(done, 1500); signal.addEventListener("abort", done, {once: true});
        });
      }
    } catch (error) {
      if (!signal.aborted) setMessage(error instanceof Error ? error.message : tr("Die Anfrage ist fehlgeschlagen."));
    } finally {
      if (operation.current === active) { cancel(); setPending(null); setBusy(false); }
    }
  }
  return <div className="vault-remote-unlock">
    <button type="button" disabled={busy} onClick={() => void start()}><Smartphone size={18}/>{tr(busy ? "Warte auf dein iPhone …" : "Mit Lumen Mobile entsperren")}</button>
    {pending && <div className="vault-remote-card" role="status">
      <strong>{tr("Auf dem iPhone erlauben")}</strong>
      <p>{tr("Öffne Lumen Mobile und vergleiche die Prüfnummer. Die Erlaubnis gilt nur für diese Tresoransicht und läuft nach zwei Minuten ab.")}</p>
      <output className="vault-verification">{pending.verification_code}</output>
      <button type="button" onClick={() => { cancel(); setPending(null); setBusy(false); }}><X size={16}/>{tr("Anfrage abbrechen")}</button>
    </div>}
    {message && <p role="alert">{tr(message)}</p>}
  </div>;
}

export function VaultRemoteApprovals({userId, enrolled, busy, approve, unlocked}: {
  userId: string; enrolled: boolean; busy: boolean; unlocked: boolean;
  approve: (request: RemoteUnlockRequest) => Promise<void>;
}) {
  const [rows, setRows] = useState<RemoteUnlockRequest[]>([]), [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  useEffect(() => {
    const controller = new AbortController(); let loading = false;
    async function poll() {
      if (document.hidden || loading) return;
      loading = true;
      try {
        const incoming = await api<RemoteUnlockRequest[]>("/vault/unlock-requests", undefined, undefined, controller.signal);
        const verified = [];
        for (const row of incoming) {
          if (row.user_id === userId && row.state === "pending" && Date.parse(row.expires) > Date.now() &&
              row.verification_code === await remoteCode(row, userId)) verified.push(row);
        }
        if (!controller.signal.aborted) { setRows(verified); setError(""); }
      } catch { if (!controller.signal.aborted) { setRows([]); setError(tr("Anfragen zum Entsperren konnten nicht aktualisiert werden.")); } }
      finally { loading = false; }
    }
    void poll(); const timer = setInterval(() => void poll(), 2500);
    document.addEventListener("visibilitychange", poll);
    return () => { controller.abort(); clearInterval(timer); document.removeEventListener("visibilitychange", poll); };
  }, [userId]);
  async function act(row: RemoteUnlockRequest, allow: boolean) {
    setWorking(true); setError("");
    try {
      if (allow) await approve(row);
      else await api(`/vault/unlock-requests/${row.id}/decline`, {});
      setRows(current => current.filter(r => r.id !== row.id));
    } catch (cause) { setError(cause instanceof Error ? cause.message : tr("Die Anfrage ist fehlgeschlagen.")); }
    finally { setWorking(false); }
  }
  return <div className="vault-remote-approvals">
    {rows.map(row => <section className="vault-remote-card" key={row.id} aria-label={tr("Lumen Vault: Anfrage zum Entsperren")}>
      <span className="eyebrow">{tr("ANFRAGE ZUM ENTSPERREN")}</span>
      <h3>{row.requester_label}</h3>
      <p>{tr("Öffnet deinen persönlichen Tresor auf dem anfragenden Client. Erlaube dies nur, wenn du dort dieselbe Prüfnummer siehst und die Anfrage selbst gestartet hast.")}</p>
      <output className="vault-verification">{row.verification_code}</output>
      <div className="vault-remote-actions">
        <button type="button" disabled={working || busy} onClick={() => void act(row, false)}>{tr("Ablehnen")}</button>
        <button type="button" className="primary" disabled={working || busy || (!enrolled && !unlocked)} onClick={() => void act(row, true)}>
          <Fingerprint size={18}/>{tr(enrolled ? "Mit Face ID erlauben" : "Tresor auf diesem Client öffnen")}
        </button>
      </div>
      {!enrolled && !unlocked && <small>{tr("Entsperre deinen Tresor unten mit der Masterpassphrase. Danach kannst du diese Anfrage erlauben.")}</small>}
    </section>)}
    {error && <p role="alert">{tr(error)}</p>}
  </div>;
}
