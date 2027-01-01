import { useEffect, useRef, useState } from "react";
import { readyUseRequest, VaultAssistant } from "./vault-assistant";
import {
  LockKeyhole,
  UnlockKeyhole,
  KeyRound,
  Fingerprint,
  Plus,
  Search,
  RefreshCw,
  Download,
  ShieldCheck,
  Users,
  Star,
  Trash2,
  FileKey,
  ChevronRight,
} from "lucide-react";
import { api } from "./api";
import { wordsOf } from "./chat-words";
import { counted, tr, locale } from "./i18n";
import { InChat } from "./chat-links";
import { PageTitle } from "./ui";
import {
  VaultWorker,
  vaultFetch,
  versionBytes,
  type Version,
} from "./vault-client";
import type { EntrySummary } from "./vault-crypto";
import { deviceUnlock, deviceCredential, hasDeviceUnlock } from "./vault-device-unlock";
import { enroll, unlockPasskey, wrapperKey } from "./vault-passkey";
import { VaultEntry } from "./vault-entry";
import { PurgeDialog } from "./purge";
import { VaultSharing, type SharedVault } from "./vault-sharing";
import "./vault.css";
import { VaultStorageSetup, type VaultStorageState } from "./storage";
import type {CredentialBundle} from "./vault-crypto";
import {VaultRemoteApprovals, VaultRemoteUnlock} from "./vault-remote";
import {sealRemoteUnlock, type RemoteUnlockRequest} from "./vault-remote-crypto";

type ChatJump = { kind: string; id: string; task?: string };

export function VaultPage({
  chatJump,
  userId,
  action,
  dirty,
  persistentUnlock = true,
  onUnlockChange,
}: {
  chatJump?: ChatJump;
  userId: string;
  dirty: (value: boolean) => void;
  action: (fn: () => Promise<void>) => void;
  persistentUnlock?: boolean;
  onUnlockChange?: (scope: string | null) => void;
}) {
  const [storage, setStorage] = useState<VaultStorageState | null>(null);
  const refreshStorage = async () =>
    setStorage(await api<VaultStorageState>("/vault/storage"));
  useEffect(() => {
    action(refreshStorage);
  }, []);
  const [draft, setDraft] = useState(false);
  const changeDraft = (value: boolean) => {
    setDraft(value);
    dirty(value);
  };
  const mayLeave = () =>
    !draft || confirm(tr("Ungespeicherte Änderungen verwerfen?"));
  useEffect(() => () => dirty(false), []);
  const [shared, setShared] = useState<SharedVault[]>([]),
    [scope, setScope] = useState("personal"),
    [adding, setAdding] = useState(false);
  useEffect(() => {
    action(async () => setShared(await api("/vault/shared")));
  }, []);
  const chosen = shared.find((v) => scope === "shared/" + v.id);
  return (
    <>
      <PageTitle
        eyebrow={tr("DEINE DATEN. IN DEINER HAND.")}
        title="Lumen Vault"
      />
      {storage && (!storage.ready || storage.legacy > 0) && (
        <VaultStorageSetup state={storage} refresh={refreshStorage} />
      )}
      <>
          <div className="vault-switch">
            <label>
              {tr("Tresor")}
              <select
                value={scope}
                onChange={(e) => {
                  if (mayLeave()) setScope(e.target.value);
                }}
              >
                <option value="personal">{tr("Mein Tresor")}</option>
                {shared.map((v) => (
                  <option key={v.id} value={"shared/" + v.id}>
                    {v.title}
                  </option>
                ))}
              </select>
            </label>
            <button
              disabled={!storage?.ready}
              onClick={() => setAdding(!adding)}
            >
              <Users size={18} />
              {tr("Gemeinsamer Tresor")}
            </button>
          </div>
          {adding && (
            <form
              className="panel vault-inline"
              onSubmit={(e) => {
                e.preventDefault();
                if (!mayLeave()) return;
                const form = e.currentTarget;
                const title = String(new FormData(form).get("title"));
                action(async () => {
                  const v = await api<SharedVault>("/vault/shared", { title });
                  setShared([...shared, v]);
                  setScope("shared/" + v.id);
                  setAdding(false);
                });
              }}
            >
              <label>
                {tr("Name des gemeinsamen Tresors")}
                <input name="title" required maxLength={100} autoFocus />
              </label>
              <button className="primary">{tr("Anlegen")}</button>
            </form>
          )}
          <VaultBrowser
            chatJump={scope === "personal" ? chatJump : undefined}
            onUnlockChange={onUnlockChange}
            persistentUnlock={persistentUnlock}
            storageReady={!!storage?.ready}
            oneStorage={storage?.one_storage}
            storageFull={storage?.state === "full"}
            onDirty={changeDraft}
            key={scope}
            userId={userId}
            scope={scope}
            shared={chosen}
          />
      </>
    </>
  );
}
export function VaultBrowser({
  chatJump,
  userId,
  scope,
  shared,
  storageReady,
  oneStorage,
  storageFull,
  onDirty,
  persistentUnlock,
  requestId,
  onUnlockChange,
}: {
  chatJump?: ChatJump;
  userId: string;
  scope: string;
  shared?: SharedVault;
  storageReady: boolean;
  oneStorage?: boolean;
  storageFull?: boolean;
  onDirty: (value: boolean) => void;
  persistentUnlock: boolean;
  requestId?: string;
  onUnlockChange?: (scope: string | null) => void;
}) {
  const destination = useRef(chatJump);
  const [chatNote, setChatNote] = useState<{ message: string; text: string } | null>(null);
  const linking = useRef<{ message: string; entry: string } | null>(null);
  const operationId = useRef(0);
  const worker = useRef<VaultWorker | null>(null),
    gate = useRef(false),
    mounted = useRef(true),
    abort = useRef(new AbortController());
  const [versions, setVersions] = useState<Version[]>([]),
    head = useRef<Version | null>(null),
    epoch = useRef(shared?.epoch || 1);
  const pending = useRef<{
    id: string;
    bytes: ArrayBuffer;
    expected: string | null;
    epoch: number;
  } | null>(null);
  const [ready, setReady] = useState(false),
    [open, setOpen] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [status, setStatus] = useState("");
  useEffect(() => {
    onUnlockChange?.(open ? scope : null);
    return () => onUnlockChange?.(null);
  }, [open, scope]);
  const [entries, setEntries] = useState<EntrySummary[]>([]),
    [selected, setSelected] = useState<string | null>(null),
    [filter, setFilter] = useState("all"),
    [query, setQuery] = useState(""),
    [history, setHistory] = useState(false),
    [sharing, setSharing] = useState(false);
  const [unsaved, setUnsaved] = useState(false),
    [retry, setRetry] = useState(false),
    [viewKey, setViewKey] = useState(0),
    [purging, setPurging] = useState<{ key: string; name: string }[] | null>(null);
  useEffect(() => {
    onDirty(unsaved || retry);
  }, [unsaved, retry]);
  useEffect(() => () => onDirty(false), []);
  const context = wrapperKey(userId, scope),
    [hasPasskey, setHasPasskey] = useState(
      () => !!localStorage.getItem(context),
    );
  const nativeUnlock = !persistentUnlock && hasDeviceUnlock(scope);
  const [device, setDevice] = useState({ available: false, enrolled: false });
  const refreshDevice = async () => {
    if (!nativeUnlock) return;
    const value = await deviceUnlock(userId, scope, "status", abort.current.signal) as typeof device;
    setDevice({ available: value.available === true, enrolled: value.enrolled === true });
  };
  const writable = shared?.role !== "reader" && storageReady;
  const lock = () => {
    operationId.current++;
    abort.current.abort();
    abort.current = new AbortController();
    worker.current?.close();
    worker.current = null;
    head.current = null;
    pending.current = null;
    linking.current = null;
    setChatNote(null);
    setOpen(false);
    setEntries([]);
    setSelected(null);
    // The dialog shows names: it goes with the lock.
    setPurging(null);
    setQuery("");
    setUnsaved(false);
    setRetry(false);
    setBusy(false);
    gate.current = false;
    setStatus(tr("Tresor gesperrt."));
  };
  const run = async (fn: () => Promise<void>) => {
    if (gate.current) return;
    const operation = ++operationId.current;
    gate.current = true;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      if (mounted.current && operation === operationId.current)
        setError(e instanceof Error ? e.message : tr("Aktion fehlgeschlagen."));
    } finally {
      if (mounted.current && operation === operationId.current) {
        gate.current = false;
        setBusy(false);
      }
    }
  };
  const listVersions = async () => {
    const rows: Version[] = await (
      await vaultFetch(scope + "/versions")
    ).json();
    if (mounted.current) {
      setVersions(rows);
      setReady(true);
    }
    return rows;
  };
  useEffect(() => {
    mounted.current = true;
    abort.current = new AbortController();
    void run(async () => {
      await listVersions();
      await refreshDevice();
    });
    return () => {
      mounted.current = false;
      operationId.current++;
      gate.current = false;
      abort.current.abort();
      worker.current?.close();
      worker.current = null;
    };
  }, []);
  useEffect(() => {
    if (!open) return;
    let timer: ReturnType<typeof setTimeout>;
    const reset = () => {
      clearTimeout(timer);
      timer = setTimeout(lock, 300000);
    };
    const hide = () => {
      if (document.hidden) lock();
    };
    reset();
    window.addEventListener("pointerdown", reset);
    window.addEventListener("keydown", reset);
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", lock);
    hide();
    return () => {
      clearTimeout(timer);
      window.removeEventListener("pointerdown", reset);
      window.removeEventListener("keydown", reset);
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", lock);
    };
  }, [open]);
  useEffect(() => {
    const stop = (e: BeforeUnloadEvent) => {
      if (unsaved || retry) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", stop);
    return () => window.removeEventListener("beforeunload", stop);
  }, [unsaved, retry]);
  const current = () => {
    if (!worker.current) throw Error(tr("Tresor gesperrt."));
    return worker.current;
  };
  const update = async (w: VaultWorker) => {
    const list = await w.call<EntrySummary[]>("list");
    if (worker.current === w) {
      setEntries(list);
      setViewKey((k) => k + 1);
    }
  };
  async function publish() {
    const w = current();
    for (let attempt = 0; attempt < 3; attempt++) {
      if (!pending.current) {
        const rows = await listVersions(),
          latest = rows.find((v) => v.current) || null;
        if (latest && latest.id !== head.current?.id) {
          const conflicts = await w.call<number>(
            "merge",
            await versionBytes(scope, latest),
          );
          if (conflicts)
            setStatus(
              tr(
                "Gleichzeitige Änderungen wurden als Konfliktkopien erhalten.",
              ),
            );
          head.current = latest;
        }
        pending.current = {
          id: crypto.randomUUID(),
          bytes: await w.call<ArrayBuffer>("save"),
          expected: head.current?.id || null,
          epoch: epoch.current,
        };
      }
      const p = pending.current,
        expected = p.expected ? "&expected=" + p.expected : "";
      const source = linking.current;
      const link = source ? `&from_message=${source.message}&entry=${source.entry}` : "";
      try {
        const result = await (
          await vaultFetch(
            `${scope}/versions/${p.id}?epoch=${p.epoch}${expected}${link}`,
            p.bytes,
          )
        ).json();
        if (worker.current !== w) return;
        pending.current = null;
        setRetry(false);
        if (result.applied) {
          linking.current = null;
          head.current = result.version;
          await w.call("accept");
          await update(w);
          await listVersions();
          setUnsaved(false);
          setStatus(tr("Verschlüsselt gespeichert."));
          return;
        }
      } catch (e) {
        if (worker.current === w) setRetry(true);
        throw e;
      }
    }
    setRetry(true);
    throw Error(
      tr("Der Tresor wird gleichzeitig geändert. Bitte erneut abgleichen."),
    );
  }
  async function unlock(
    form?: HTMLFormElement,
    passkey: boolean | "device" = false,
    submitted?: FormData,
    remote?: {bundle: CredentialBundle; version: string; signal: AbortSignal},
  ) {
    const signal = abort.current.signal;
    const rows = await listVersions(),
      latest = rows.find((v) => v.current) || null;
    if (!mounted.current || signal.aborted) return;
    if (requestId) {
      const request = await readyUseRequest(requestId, signal);
      if (request.scope !== scope || request.version_id !== latest?.id)
        throw Error(tr("Der Tresor wurde inzwischen geändert. Bitte erneut anfragen."));
    }
    if (latest && "epoch" in latest) epoch.current = Number(latest.epoch);
    const w = new VaultWorker();
    const stopRemote = () => w.close();
    remote?.signal.addEventListener("abort", stopRemote, {once: true});
    worker.current?.close();
    worker.current = w;
    let initialized = false;
    try {
      if (remote) {
        if (remote.signal.aborted || document.hidden) throw Error(tr("Abgebrochen."));
        if (!latest || latest.id !== remote.version) throw Error(tr("Der Tresor wurde inzwischen geändert. Bitte erneut anfragen."));
        await w.call("openCredential", await versionBytes(scope, latest), remote.bundle);
      } else if (passkey) {
        if (!latest) throw Error(tr("Noch kein Tresor vorhanden."));
        await w.call(
          "openCredential",
          await versionBytes(scope, latest),
          passkey === "device"
            ? deviceCredential(await deviceUnlock(userId, scope, "load", signal))
            : await unlockPasskey(context, signal),
        );
      } else if (form) {
        const data = submitted!,
          password = String(data.get("password") || "");
        if (!latest && password !== data.get("confirmation"))
          throw Error(tr("Die Passphrasen stimmen nicht überein."));
        const file = data.get("keyfile") as File | null;
        if (file && file.size > 1024 ** 2)
          throw Error(tr("Schlüsseldatei ist zu groß."));
        form.reset();
        if (latest)
          await w.call(
            "open",
            await versionBytes(scope, latest),
            password,
            file?.size ? await file.arrayBuffer() : undefined,
          );
        else await w.call("create", password, shared?.title || "Lumen Vault");
      }
      if (worker.current !== w || (remote && (remote.signal.aborted || document.hidden))) {
        w.close(); if (worker.current === w) worker.current = null;
        return;
      }
      remote?.signal.removeEventListener("abort", stopRemote);
      head.current = latest;
      initialized = true;
      setOpen(true);
      setStatus("");
      await update(w);
      if (!latest) await publish();
      const jump = destination.current;
      if (jump?.kind === "vault_from_chat" && jump.task) {
        const room = await api<{ messages: { id: string; text: string; said?: { text?: string } | null; withdrawn?: boolean }[] }>(
          `/chats/${jump.id}?around=${jump.task}`, undefined, undefined, signal);
        if (worker.current !== w) return;
        const msg = room.messages.find(row => row.id === jump.task && !row.withdrawn);
        if (!msg) throw Error(tr("Nachricht nicht gefunden."));
        setChatNote({ message: msg.id, text: wordsOf(msg) });
        setSelected("chat-new");
      } else if (jump?.kind === "vault_entry") {
        const found = (await w.call<EntrySummary[]>("list")).find(row => row.chatLink === jump.id && !row.conflict);
        if (worker.current !== w) return;
        if (!found) throw Error(tr("Eintrag nicht gefunden."));
        setSelected(found.id);
        if (found.trash) setFilter("trash");
      }
      destination.current = undefined;
    } catch (e) {
      if (worker.current === w && !initialized) {
        w.close();
        worker.current = null;
        setOpen(false);
      }
      throw e;
    } finally {
      remote?.signal.removeEventListener("abort", stopRemote);
    }
  }
  async function approveRemote(request: RemoteUnlockRequest) {
    if (gate.current || scope !== "personal" || !nativeUnlock) throw Error(tr("Tresor gerade nicht verfügbar."));
    const parent = abort.current.signal, controller = new AbortController(), signal = controller.signal;
    gate.current = true; setBusy(true);
    const verifier = new VaultWorker();
    const stop = () => { controller.abort(); verifier.close(); };
    const hide = () => { if (document.hidden) stop(); };
    parent.addEventListener("abort", stop, {once: true});
    document.addEventListener("visibilitychange", hide); window.addEventListener("pagehide", stop);
    try {
      const latest = (await listVersions()).find(v => v.current);
      if (!latest || latest.id !== request.version_id) throw Error(tr("Der Tresor wurde inzwischen geändert. Bitte erneut anfragen."));
      // An already-open phone must not bypass a fresh biometric confirmation.
      const status = await deviceUnlock(userId, scope, "status", signal) as typeof device;
      if (typeof status?.available !== "boolean" || typeof status?.enrolled !== "boolean")
        throw Error(tr("Geräteentsperrung konnte nicht geprüft werden."));
      setDevice(status);
      const bundle = status.enrolled
        ? deviceCredential(await deviceUnlock(userId, scope, "load", signal))
        : await current().call<CredentialBundle>("credentials");
      await verifier.call("openCredential", await versionBytes(scope, latest), bundle);
      const ciphertext = await sealRemoteUnlock(request, userId, await verifier.call("credentials"));
      if (signal.aborted || !mounted.current || document.hidden) throw Error(tr("Abgebrochen."));
      await api(`/vault/unlock-requests/${request.id}/approve`, {ciphertext}, "POST", signal);
    } finally {
      verifier.close();
      parent.removeEventListener("abort", stop);
      document.removeEventListener("visibilitychange", hide); window.removeEventListener("pagehide", stop);
      if (!parent.aborted && mounted.current) { gate.current = false; setBusy(false); }
    }
  }
  const download = async () => {
    const bytes = await current().call<ArrayBuffer>("save"),
      url = URL.createObjectURL(
        new Blob([bytes], { type: "application/octet-stream" }),
      );
    const a = document.createElement("a");
    a.href = url;
    a.download = "Lumen-Vault.kdbx";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  async function revokeMember(person: string, password: string) {
    const w = current(),
      rows = await listVersions(),
      latest = rows.find((v) => v.current);
    if (!latest || latest.id !== head.current?.id)
      throw Error(tr("Bitte vor dem Entzug erneut abgleichen."));
    const rotation = new VaultWorker();
    try {
      await rotation.call(
        "openCredential",
        await w.call("save"),
        await w.call("credentials"),
      );
      await rotation.call("rekey", password);
      const bytes = await rotation.call<ArrayBuffer>("save"),
        id = crypto.randomUUID();
      if (worker.current !== w) return;
      const path = `${scope}/versions/${id}?epoch=${epoch.current}&expected=${latest.id}&revoke=${person}`;
      let result;
      try {
        result = await (await vaultFetch(path, bytes)).json();
      } catch (error) {
        // Repeating the identical id and ciphertext is safe even if the first response was lost.
        if (error instanceof TypeError) {
          try {
            result = await (await vaultFetch(path, bytes)).json();
          } catch {
            lock();
            throw Error(
              tr(
                "Schlüsselwechsel nicht bestätigt. Bitte neu entsperren und die Freigaben prüfen.",
              ),
            );
          }
        } else throw error;
      }
      if (worker.current !== w) return;
      await w.call("open", bytes, password);
      head.current = result.version;
      epoch.current = result.version.epoch;
      localStorage.removeItem(context);
      setHasPasskey(false);
      await listVersions();
      setStatus(
        tr(
          "Zugriff entzogen. Die neue Passphrase nur den verbleibenden Mitgliedern mitteilen.",
        ),
      );
    } finally {
      rotation.close();
    }
  }
  const askPurge = (rows: EntrySummary[]) =>
    setPurging(rows.map((e) => ({ key: e.id, name: e.title || tr("Ohne Titel") })));
  const binned = entries.filter((e) => e.trash);
  const chatLink = scope === "personal" ? entries.find(entry => entry.id === selected)?.chatLink : undefined;
  const shown = entries.filter(
    (e) =>
      (filter === "trash" ? e.trash : !e.trash) &&
      (filter === "favorite"
        ? e.favorite
        : filter === "conflicts"
          ? e.conflict
          : ["login", "token", "note"].includes(filter)
            ? e.kind === filter
            : true) &&
      `${e.title} ${e.collection}`
        .toLocaleLowerCase()
        .includes(query.toLocaleLowerCase()),
  );
  return (
    <section className="vault-shell" aria-busy={busy}>
      <div className="vault-toolbar">
        <span>
          <ShieldCheck size={20} />
          {tr(open ? "Im Browser entsperrt" : "Ende-zu-Ende verschlüsselt")}
        </span>
        <div>
          {open && (
            <>
              <button
                disabled={busy || !storageReady || (unsaved && !retry)}
                onClick={() =>
                  void run(async () => {
                    if (retry) {
                      await publish();
                      return;
                    }
                    const rows = await listVersions();
                    const latest = rows.find((v) => v.current);
                    if (latest && latest.id !== head.current?.id) {
                      if (writable) await publish();
                      else {
                        const w = current();
                        await w.call(
                          "openCredential",
                          await versionBytes(scope, latest),
                          await w.call("credentials"),
                        );
                        if (worker.current !== w) return;
                        head.current = latest;
                        await update(w);
                        setStatus(tr("Dein Tresor ist aktuell."));
                      }
                    } else setStatus(tr("Dein Tresor ist aktuell."));
                  })
                }
              >
                <RefreshCw size={17} />
                {tr(retry ? "Speichern erneut prüfen" : "Abgleichen")}
              </button>
              <button onClick={lock}>
                <LockKeyhole size={17} />
                {tr("Sperren")}
              </button>
            </>
          )}
        </div>
      </div>
      {error && (
        <p className="vault-notice error" role="alert">
          {tr(error)}
        </p>
      )}
      {status && (
        <p className="vault-notice" role="status">
          {status}
        </p>
      )}
      {nativeUnlock && <VaultRemoteApprovals userId={userId} enrolled={device.enrolled} busy={busy}
        unlocked={open} approve={approveRemote}/>}
      <VaultAssistant requestId={requestId} scope={scope} worker={open ? worker.current : null}
        version={head.current?.id || null} revision={viewKey} busy={busy || unsaved || retry}
        signal={abort.current.signal} isCurrent={(w,v)=>worker.current===w && head.current?.id===v && !gate.current} />
      {!open ? (
        <div className="vault-locked">
          <div className="vault-emblem">
            <LockKeyhole size={38} />
          </div>
          <h2>
            {tr(
              versions.some((v) => v.current)
                ? "Dein Tresor. Nur für dich."
                : "Deinen Tresor einrichten",
            )}
          </h2>
          <p>
            {tr(
              "Passwörter und Tokens werden ausschließlich auf diesem Gerät entschlüsselt.",
            )}
          </p>
          {!versions.length && !storageReady && ready ? (
            <p>{tr(storageFull ? "Speicher voll – Schreiben pausiert" : "Richte zuerst den Speicher für Tresore ein.")}</p>
          ) : !ready ? (
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await listVersions();
                })
              }
            >
              {tr(busy ? "Tresor wird geladen …" : "Erneut versuchen")}
            </button>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget,
                  data = new FormData(form);
                void run(() => unlock(form, false, data));
              }}
            >
              <label>
                {tr("Masterpassphrase")}
                <input
                  name="password"
                  type="password"
                  autoComplete="off"
                  required
                  minLength={versions.some((v) => v.current) ? 1 : 16}
                  maxLength={512}
                  disabled={busy}
                />
              </label>
              {!versions.some((v) => v.current) && (
                <label>
                  {tr("Passphrase wiederholen")}
                  <input
                    name="confirmation"
                    type="password"
                    autoComplete="off"
                    required
                    minLength={16}
                    maxLength={512}
                    disabled={busy}
                  />
                </label>
              )}
              {versions.some((v) => v.current) && (
                <details>
                  <summary>{tr("Mit zusätzlicher Schlüsseldatei")}</summary>
                  <label>
                    {tr("Schlüsseldatei")}
                    <input name="keyfile" type="file" disabled={busy} />
                  </label>
                </details>
              )}
              <button
                className="primary"
                disabled={
                  busy || (!versions.some((v) => v.current) && !writable)
                }
              >
                <UnlockKeyhole size={18} />
                {tr(
                  busy
                    ? "Wird entschlüsselt …"
                    : versions.some((v) => v.current)
                      ? "Entsperren"
                      : "Tresor erstellen",
                )}
              </button>
              {persistentUnlock && hasPasskey && versions.some((v) => v.current) && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void run(() => unlock(undefined, true))}
                >
                  <Fingerprint size={20} />
                  {tr("Mit Passkey entsperren")}
                </button>
              )}
              {nativeUnlock && device.enrolled && versions.some((v) => v.current) && <button type="button" disabled={busy}
                onClick={() => void run(() => unlock(undefined, "device"))}>
                <Fingerprint size={20}/>{tr("Mit Face ID oder Touch ID entsperren")}
              </button>}
            </form>
          )}
          {persistentUnlock && scope === "personal" && versions.find(v => v.current) &&
            <VaultRemoteUnlock key={versions.find(v => v.current)!.id} userId={userId} versionId={versions.find(v => v.current)!.id}
              accept={(bundle, version, signal) => run(() => unlock(undefined, false, undefined, {bundle, version, signal}))}/>}
          {nativeUnlock && <small>{tr("Geräteentsperrung kannst du nach dem ersten Entsperren aktivieren. Deine Passphrase bleibt zur Wiederherstellung nötig.")}</small>}
          {persistentUnlock && <small>
            {tr(
              "Face ID, Fingerabdruck oder Geräte-PIN kannst du nach dem ersten Entsperren einrichten.",
            )}
          </small>}
          {!versions.some((v) => v.current) && <>
            {oneStorage && <small>{tr("Dein Tresor liegt auf demselben Speicher wie deine Dateien. Ohne Sicherung gibt es keine zweite Kopie.")}</small>}
            <small>{tr("Hast du schon einen Tresor in Lumen Desktop? Dann aktiviere dort den Serverabgleich, bevor du hier einen neuen anlegst.")}</small>
          </>}
        </div>
      ) : !requestId ? (
        <>
          <div className="vault-columns">
            <aside className="vault-sidebar">
              <span className="eyebrow">{tr("MEIN TRESOR")}</span>
              {[
                ["all", "Alle Einträge", FileKey],
                ["favorite", "Favoriten", Star],
                ["login", "Passwörter", KeyRound],
                ["token", "API-Tokens", KeyRound],
                ["note", "Sichere Notizen", FileKey],
                ["conflicts", "Konflikte", RefreshCw],
                ["trash", "Papierkorb", Trash2],
              ].map(([id, label, Icon]) => (
                <button
                  key={String(id)}
                  aria-pressed={filter === id}
                  onClick={() => setFilter(String(id))}
                >
                  {typeof Icon !== "string" && <Icon size={19} />}
                  <span>{tr(String(label))}</span>
                  {id === "conflicts" && entries.some((e) => e.conflict) && (
                    <small>{entries.filter((e) => e.conflict).length}</small>
                  )}
                </button>
              ))}
              <div className="vault-sidebar-bottom">
                <button disabled={busy} onClick={() => void run(download)}>
                  <Download size={18} />
                  {tr("Verschlüsselt exportieren")}
                </button>
                <button onClick={() => setHistory(!history)}>
                  <RefreshCw size={18} />
                  {tr("Frühere Fassungen")}
                </button>
                {shared && (
                  <button onClick={() => setSharing(!sharing)}>
                    <Users size={18} />
                    {tr("Freigaben")}
                  </button>
                )}
                {nativeUnlock && <>
                  <button disabled={busy || !device.available} onClick={() => void run(async () => {
                    const w = current();
                    await deviceUnlock(userId, scope, "save", abort.current.signal, await w.call("credentials"));
                    if (worker.current !== w) return;
                    await refreshDevice();
                    setStatus(tr("Geräteentsperrung auf diesem iPhone eingerichtet. Bewahre deine Tresor-Passphrase zur Wiederherstellung auf."));
                  })}><Fingerprint size={18}/>{tr(device.enrolled ? "Geräteentsperrung erneuern" : "Face ID oder Touch ID aktivieren")}</button>
                  {device.enrolled && <button disabled={busy} onClick={() => void run(async () => {
                    await deviceUnlock(userId, scope, "remove", abort.current.signal);
                    await refreshDevice();
                    setStatus(tr("Geräteentsperrung von diesem iPhone entfernt."));
                  })}>{tr("Geräteentsperrung entfernen")}</button>}
                  {!device.available && <small>{tr("Aktiviere Face ID oder Touch ID in den iPhone-Einstellungen, um die Geräteentsperrung zu verwenden.")}</small>}
                </>}
                {persistentUnlock && <button
                  disabled={busy || !window.PublicKeyCredential}
                  onClick={() =>
                    void run(async () => {
                      const w = current();
                      await enroll(
                        context,
                        userId,
                        await w.call("credentials"),
                        abort.current.signal,
                      );
                      if (worker.current === w) {
                        setHasPasskey(true);
                        setStatus(
                          tr(
                            "Passkey für diesen Browser eingerichtet. Das Masterpasswort bleibt dein Wiederherstellungsweg.",
                          ),
                        );
                      }
                    })
                  }
                >
                  <Fingerprint size={18} />
                  {tr("Geräteentsperrung einrichten")}
                </button>}
                {persistentUnlock && hasPasskey && (
                  <button
                    onClick={() => {
                      localStorage.removeItem(context);
                      setHasPasskey(false);
                      setStatus(
                        tr("Geräteentsperrung aus diesem Browser entfernt."),
                      );
                    }}
                  >
                    {tr("Passkey-Verknüpfung entfernen")}
                  </button>
                )}
              </div>
            </aside>
            <div className="vault-list">
              <div className="vault-search">
                <Search size={18} />
                <input
                  aria-label={tr("Im Tresor suchen")}
                  placeholder={tr("Im Tresor suchen …")}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </div>
              <button
                className="vault-add"
                disabled={!writable || busy || retry}
                onClick={() => {
                  if (
                    !unsaved ||
                    confirm(tr("Ungespeicherte Änderungen verwerfen?"))
                  ) {
                    setSelected("new");
                    setUnsaved(false);
                  }
                }}
              >
                <Plus size={18} />
                {tr("Neuer Eintrag")}
              </button>
              {filter === "trash" && writable && binned.length > 0 && (
                <button
                  className="vault-add"
                  disabled={busy || retry || unsaved}
                  onClick={() => askPurge(binned)}
                >
                  <Trash2 size={18} />
                  {tr("Papierkorb leeren")}
                </button>
              )}
              <div className="vault-entries">
                {shown.map((e) => (
                  <button
                    className="vault-entry-row"
                    key={e.id}
                    aria-pressed={selected === e.id}
                    onClick={() => {
                      if (
                        !unsaved ||
                        confirm(tr("Ungespeicherte Änderungen verwerfen?"))
                      ) {
                        setSelected(e.id);
                        setUnsaved(false);
                      }
                    }}
                  >
                    <span className="vault-entry-icon">
                      <KeyRound size={24} />
                    </span>
                    <span>
                      <strong>{e.title || tr("Ohne Titel")}</strong>
                      <small>
                        {e.collection ||
                          tr(
                            e.kind === "token"
                              ? "API-Token"
                              : e.kind === "note"
                                ? "Sichere Notiz"
                                : "Anmeldung",
                          )}
                        {e.conflict ? " · " + tr("Konflikt") : ""}
                      </small>
                    </span>
                    <ChevronRight size={16} />
                  </button>
                ))}
                {!shown.length && (
                  <p className="vault-empty">
                    {tr(
                      query
                        ? "Keine passenden Einträge."
                        : "Hier ist noch Platz für deine Einträge.",
                    )}
                  </p>
                )}
              </div>
            </div>
            <div className="vault-detail">
              {chatLink &&
                <InChat closed kind="vault_entry" id={chatLink} title={tr("Tresor-Eintrag")} share={false}/>}
              {selected ? (
                <VaultEntry
                  key={selected + ":" + viewKey}
                  id={selected === "chat-new" ? "new" : selected}
                  chatText={selected === "chat-new" ? chatNote?.text : undefined}
                  worker={current()}
                  busy={busy}
                  writable={writable && !busy && !retry}
                  dirty={setUnsaved}
                  save={(id, fields) =>
                    run(async () => {
                      const source = selected === "chat-new" && chatNote ? { message: chatNote.message, entry: crypto.randomUUID() } : null;
                      const key = await current().call<string>(
                        "put",
                        id,
                        source ? { ...fields, LumenChatLink: source.entry } : fields,
                      );
                      linking.current = source;
                      setChatNote(null);
                      setSelected(key);
                      await publish();
                    })
                  }
                  flag={(id, key, value) =>
                    run(async () => {
                      await current().call("flag", id, key, value);
                      await publish();
                    })
                  }
                  purge={
                    binned.some((e) => e.id === selected)
                      ? () => askPurge(binned.filter((e) => e.id === selected))
                      : undefined
                  }
                />
              ) : (
                <div className="vault-empty-detail">
                  <ShieldCheck size={48} />
                  <h2>{tr("Alles Wichtige. Sicher bei dir.")}</h2>
                  <p>{tr("Wähle einen Eintrag oder lege deinen ersten an.")}</p>
                </div>
              )}
            </div>
          </div>
          {history && (
            <div className="vault-history">
              <h3>{tr("Frühere Fassungen")}</h3>
              <p>
                {tr(
                  "Beim Zusammenführen bleiben widersprüchliche Einträge als Konfliktkopien erhalten.",
                )}
              </p>
              {versions.map((v) => (
                <div className="list-row" key={v.id}>
                  <span>
                    {new Date(v.created).toLocaleString(locale())}
                    <small>
                      {v.current ? tr("Aktuell") : v.id.slice(0, 8)} ·{" "}
                      {Math.ceil(v.size / 1024)} KiB
                    </small>
                  </span>
                  {!v.current && (
                    <>
                      <button
                        disabled={!writable || busy || unsaved || retry}
                        onClick={() =>
                          void run(async () => {
                            await current().call(
                              "merge",
                              await versionBytes(scope, v),
                            );
                            await publish();
                          })
                        }
                      >
                        {tr("Zusammenführen")}
                      </button>
                      <button
                        aria-label={tr("Frühere Fassung löschen")}
                        disabled={busy || (shared && shared.role !== "owner")}
                        onClick={() => {
                          if (
                            confirm(
                              tr(
                                "Diese frühere verschlüsselte Fassung löschen?",
                              ),
                            )
                          )
                            void run(async () => {
                              await vaultFetch(
                                `${scope}/versions/${v.id}`,
                                undefined,
                                "DELETE",
                              );
                              await listVersions();
                            });
                        }}
                      >
                        <Trash2 size={17} />
                      </button>
                    </>
                  )}
                </div>
              ))}
            </div>
          )}
          {sharing && shared && (
            <VaultSharing
              vault={shared}
              busy={busy || unsaved || retry}
              run={run}
              revoke={revokeMember}
            />
          )}
          <footer className="vault-footer">
            <span>
              <LockKeyhole size={16} />
              {tr(shared ? "Gemeinsamer Tresor" : "Persönlicher Tresor")} ·{" "}
              {counted(entries.filter((e) => !e.trash).length, "1 Eintrag", "{0} Einträge")}
            </span>
            <small>
              {tr("Sperrt beim Verlassen und nach 5 Minuten Inaktivität.")}
            </small>
          </footer>
        </>
      ) : null}
      {purging && (
        <PurgeDialog
          rows={purging}
          busy={busy}
          about={<p>{tr("Frühere Tresorfassungen enthalten den Eintrag noch.")}</p>}
          cancel={() => setPurging(null)}
          confirm={() =>
            void run(async () => {
              setPurging(null);
              await current().call("purge", purging.map((row) => row.key));
              setSelected(null);
              setUnsaved(false);
              // Should saving fail, "Speichern erneut prüfen" sends this state again.
              await update(current());
              await publish();
            })
          }
        />
      )}
    </section>
  );
}
