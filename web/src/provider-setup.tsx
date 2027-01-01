import { tr } from "./i18n";
import { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  Info,
  LoaderCircle,
  ShieldCheck,
} from "lucide-react";
import { api } from "./api";
import {BesideSetup, type ImageConnection} from "./vision-setup";
import {LiveSetup, type LiveConnection} from "./live-setup";
import { engineReady } from "./engine-program";
import {providers, choiceOf, localAddress, isAddress, originOf} from "./provider-options";
import {ProviderKeyHint, AddressApproval, PlaintextNote, notApproved} from "./provider-approval-hint";
import {LocalGuide, ModelPlace, OwnModelNotes, computerAddress, needsNotes, unpaired, type Computer, type OwnModel} from "./own-model";

type Connection = {
  provider: string;
  model: string;
  vision: ImageConnection;
  fallback: ImageConnection;
  live: LiveConnection;
  model_name: string;
  base_url: string;
  /** False once the administration withdrew the saved address: the connection no longer works. */
  address_approved?: boolean;
  has_key: boolean;
  configured: boolean;
  verified_at: string | null;
  own_model?: OwnModel;
};
/** `new`: her provider names it, Lumen's own lists do not yet. */
type Model = { id: string; name: string; new?: boolean };
const option = (m: Model) => <option key={m.id} value={m.id}>{m.name}</option>;
/** Saved, answered once and still usable: the address is one the administration has not withdrawn. */
export const works = (connection: Pick<Connection, "configured" | "verified_at" | "address_approved">) => Boolean(connection.configured && connection.verified_at && connection.address_approved !== false);
export function ProviderSetup({
  admin = false,
  onVerified,
}: {
  admin?: boolean;
  onVerified?: (verified: boolean) => void;
}) {
  const [origins, setOrigins] = useState<
    { origin: string; host_managed: boolean }[]
  >([]);
  useEffect(() => {
    if (admin)
      api("/services/origins?purpose=provider")
        .then(setOrigins)
        .catch((e) => setError(e.message));
  }, [admin]);
  // Kept beside the saved connection: a computer that falls asleep must not reset the forms.
  const [computers, setComputers] = useState<Computer[]>([]);
  async function current() {
    const { computers: found = [], ...connection } = await api<Connection & { computers?: Computer[] }>("/provider");
    setComputers(found);
    return connection as Connection;
  }
  const [saved, setSaved] = useState<Connection | null>(null),
    [choice, setChoice] = useState(""),
    [custom, setCustom] = useState("custom"),
    [base, setBase] = useState(""),
    [key, setKey] = useState(""),
    [model, setModel] = useState(""),
    [models, setModels] = useState<Model[]>([]),
    [modelsLoading, setModelsLoading] = useState(false),
    // While Lumen still loads OpenCode: the check and a provider's model list wait for it.
    [engine, setEngine] = useState(""),
    [modelError, setModelError] = useState(""),
    [manualModel, setManualModel] = useState(false),
    [busy, setBusy] = useState(false),
    [checking, setChecking] = useState(false),
    [cancelled, setCancelled] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState(""),
    // The check answered, but something stands in the way of the model; what was typed is no address.
    [limited, setLimited] = useState(false),
    [badAddress, setBadAddress] = useState(false),
    // The address was just allowed: the choice of a model is next.
    [toModel, setToModel] = useState(false),
    // Under "Erweitert": the address the administration allows for others, what failed there, and the unencrypted one
    // it is asked to confirm.
    [other, setOther] = useState(""),
    [otherError, setOtherError] = useState(""),
    [plain, setPlain] = useState<string | null>(null);
  // The address approved on this page and the message that said so: the message goes when that address is withdrawn.
  const granted = useRef<{ origin: string; text: string } | null>(null);
  const modelRequest = useRef<AbortController | null>(null);
  // The check on saving has no clock in the browser: the server ends it, or the person with "Abbrechen".
  const setupRequest = useRef<AbortController | null>(null);
  const submit = useRef<HTMLButtonElement>(null);
  const focusSubmit = useRef(false);
  useEffect(() => {
    if (busy || !focusSubmit.current) return;
    focusSubmit.current = false;
    submit.current?.focus();
  }, [busy]);
  const modelSelect = useRef<HTMLSelectElement>(null);
  useEffect(() => {
    if (busy || !toModel) return;
    setToModel(false);
    modelSelect.current?.focus();
  }, [busy, toModel]);
  useEffect(() => {
    let active = true;
    clearModels();
    setSaved(null);
    setKey("");
    current()
      .then((cfg) => {
        if (!active) return;
        setSaved(cfg);
        onVerified?.(works(cfg));
        setChoice(choiceOf(cfg));
        setCustom(cfg.provider || "custom");
        setBase(cfg.base_url);
        setModel(cfg.model);
        if (cfg.configured) void loadModels({ provider: cfg.provider, base_url: cfg.base_url, api_key: "", clear_key: false });
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
      modelRequest.current?.abort();
      const request = setupRequest.current;
      setupRequest.current = null;
      request?.abort();
    };
  }, []);
  // What the administration withdraws or approves elsewhere shows when she comes back to this page and within half a minute, not only after a reload.
  // Not while the page itself is saving or checking: that answer is the newer one.
  const again = useRef(() => {});
  again.current = () => {
    if (!busy && !checking) void reread().catch(() => {});
  };
  // The administration may have allowed her address meanwhile: asked again when she comes back to the page.
  const returned = useRef(() => {});
  returned.current = () => {
    if (!admin && !busy && !checking && [modelError, error].includes(notApproved())) void loadModels();
  };
  useEffect(() => {
    const back = () => {
      if (!document.hidden) again.current();
    };
    const came = () => {
      if (!document.hidden) returned.current();
      back();
    };
    window.addEventListener("focus", came);
    document.addEventListener("visibilitychange", came);
    // A withdrawal sends the page nothing, and a window that never loses the focus gets no event: look again now and then.
    const timer = setInterval(back, 30_000);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", came);
      document.removeEventListener("visibilitychange", came);
    };
  }, []);
  const provider = choice === "custom" ? custom : choice;
  const local = choice === "local";
  const address = base;
  // Her model on one of her computers: no address to write, no key, no approval of the administration.
  const computer = local && computerAddress(address);
  // The address of a local model whose models were last asked for.
  const listed = useRef("");
  const approved = saved?.address_approved !== false;
  const verified = Boolean(saved && works(saved));
  // A model whose server takes no tools answers the check and fails every question.
  const refuses = saved?.own_model?.tools === "refused";
  const usable = verified && !refuses;
  const retained =
    saved?.has_key &&
    provider === saved.provider &&
    address.replace(/\/$/, "") === saved.base_url.replace(/\/$/, "");
  function clearModels() {
    listed.current = "";
    modelRequest.current?.abort();
    setModels([]);
    setModelsLoading(false);
    setModelError("");
    setManualModel(false);
  }
  async function loadModels(body = {
    provider, base_url: address, api_key: key, clear_key: false,
  }) {
    if (!body.provider) return;
    listed.current = body.base_url;
    modelRequest.current?.abort();
    const request = new AbortController();
    modelRequest.current = request;
    setModelsLoading(true);
    setModelError("");
    try {
      // An address of its own lists its models without the engine.
      if (!body.base_url) await engineReady(setEngine, request.signal);
      const rows = await api<Model[]>("/provider/models", body, "POST", request.signal);
      if (!request.signal.aborted) {
        setModels(rows);
        if (!rows.length)
          setModelError(body.provider === "local"
            ? tr("Dein Programm hat noch kein Modell. Lade dort eines und klick dann auf „Modelle laden“.")
            : tr("Keine Modelle gefunden. Du kannst eine Modell-ID manuell eingeben."));
      }
    } catch (e) {
      if (!request.signal.aborted) setModelError((e as Error).message);
    } finally {
      if (!request.signal.aborted) {
        setModelsLoading(false);
        // Whether the address is still refused is now this answer's to say. Not before it: leaving the address field
        // asks too, and the approval she is about to press must stay under her pointer.
        setError((now) => (now === notApproved() ? "" : now));
      }
    }
  }
  /** A local address as she wrote it, in full and shown so; other addresses stay as written. `null`: what she wrote
   *  is no address, which is said under the field and not sent. */
  function fullAddress() {
    if (computer) return address;
    const full = local ? localAddress(address) : address;
    if (full !== address) setBase(full);
    const bad = local && Boolean(full) && !isAddress(full);
    setBadAddress(bad);
    return bad ? null : full;
  }
  // Leaving the field of a local address asks for its models, once per address; who waits for the administration
  // asks again.
  function enterAddress() {
    const full = fullAddress();
    if (full && (listed.current !== full || (!admin && modelError === notApproved())))
      void loadModels({ provider, base_url: full, api_key: key, clear_key: false });
  }
  /** What the check says when it has answered: not "ready" where something stands in the way of the model. */
  function answered(connection: Connection, name: string) {
    const held = needsNotes(connection.own_model);
    setLimited(held);
    setMessage((held ? tr("Verbunden, aber noch nicht für alles brauchbar. ") : tr("Bereit. ")) + name + tr(" hat geantwortet."));
  }
  // The person ended the check. The server may have saved just before it saw that: show what is there, not what was meant.
  async function afterCancel(before: string | null) {
    setChecking(false);
    try {
      const connection = await current();
      if (connection.verified_at === before) return setCancelled(true);
      setSaved(connection);
      setKey("");
      setModel(connection.model);
      onVerified?.(works(connection));
      answered(connection, connection.model_name || connection.model);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  // The administration approved or withdrew an address on this page: the saved connection shows it at once.
  async function reread() {
    const connection = await current();
    // The same as what the page shows: nothing to say, and the forms below keep what she is typing (a new object resets them).
    if (JSON.stringify(connection) === JSON.stringify(saved)) return;
    setSaved(connection);
    onVerified?.(works(connection));
    // What was said of a working or just approved address is out of date once it is withdrawn.
    if (connection.address_approved === false) setMessage("");
  }
  // What the server refuses to allow is the caller's to say, where she asked.
  async function approve(origin: string, allowPlaintext: boolean) {
    setBusy(true);
    try {
      await api("/services/origins", {
        origin,
        purpose: "provider",
        ...(allowPlaintext && { allow_plaintext: true }),
      });
      setOrigins(await api("/services/origins?purpose=provider"));
      await reread();
      // What was said of the form's address is out of date only where that one was allowed; another one is named.
      const here = originOf(local ? localAddress(address) : address) === origin;
      if (here) {
        setModelError("");
        setError("");
      }
      setPlain(null);
      const text = here
        ? tr("Anbieteradresse erlaubt. Du kannst die Verbindung jetzt prüfen.")
        : tr("Anbieteradresse erlaubt:") + " " + origin;
      granted.current = { origin, text };
      setLimited(false);
      setMessage(text);
      return "";
    } catch (e) {
      return (e as Error).message;
    } finally {
      setBusy(false);
    }
  }
  // What fails under "Erweitert" is said there: the refusal of the form's address above stays as it is.
  function allow(origin: string, allowPlaintext: boolean) {
    setOtherError("");
    void approve(origin, allowPlaintext).then(setOtherError);
  }
  // Approved where the form's address was refused: its models load by themselves.
  async function approveHere(origin: string, allowPlaintext: boolean) {
    const refused = await approve(origin, allowPlaintext);
    if (!refused) {
      setToModel(true);
      await loadModels();
    }
    return refused;
  }
  // Her saved computer is no longer paired: there is nothing to allow, only to say.
  const lost = Boolean(saved?.configured && !approved && computerAddress(saved.base_url));
  const unapproved = local && !computer && Boolean(address) && [modelError, error].includes(notApproved());
  // A refused address is allowed in one place of this card, directly where it is said: under the local address, the
  // model list or the check, else under the saved connection. The two forms below leave that address to it.
  const at = unapproved ? "address" : !local && modelError === notApproved() ? "models" : !local && error === notApproved() ? "check"
    : saved?.configured && !approved && !lost ? "saved" : "";
  const offered = at === "saved" ? saved!.base_url : at ? address : "";
  // What the replacement model's form offers meanwhile: the image model's form leaves that to it as well.
  const [spare, setSpare] = useState("");
  function changeAddress(value: string) {
    clearModels();
    setBadAddress(false);
    setBase(value);
    setKey("");
    setModel("");
    setMessage("");
    setError("");
  }
  function choose(next: string) {
    clearModels();
    setBadAddress(false);
    setChoice(next);
    setCustom("custom");
    setBase(providers.find((p) => p.id === next)?.url ?? "");
    setKey("");
    setModel("");
    setModels([]);
    setMessage("");
    setError("");
    // A computer of hers that offers its model is the first choice.
    const offering = computers.find((one) => one.reachable);
    if (next === "local" && offering) place(`desktop://${offering.device}`, next);
  }
  // Her model's place: one of her computers, whose models are asked for at once, or an address she writes.
  function place(value: string, name = provider) {
    changeAddress(value);
    if (value) void loadModels({ provider: name, base_url: value, api_key: "", clear_key: false });
  }
  return (
    <section className="panel connection-setup">
      <div className="connection-heading">
        <div>
          <span className="eyebrow">{tr("DEINE KI FÜR LUMEN")}</span>
          <h2>{tr("Einmal verbinden. Einfach loslegen.")}</h2>
          <p>{tr("Lumen kümmert sich um OpenCode und die Modellauswahl.")}</p>
        </div>
        <span
          className={
            usable
              ? "connection-badge verified"
              : "connection-badge"
          }
        >
          <ShieldCheck size={16} />
          {verified
            ? refuses ? tr("Nimmt keine Werkzeuge an") : tr("Antwort geprüft")
            : saved?.configured && !approved
              ? lost ? tr("Rechner nicht verbunden") : tr("Adresse nicht freigegeben")
            : saved?.configured
              ? tr("Gespeichert")
              : saved?.provider ? tr("Nicht verbunden") : tr("Noch nicht eingerichtet")}
        </span>
      </div>
      {saved?.provider && (
        <div className="current-connection">
          <span className={usable ? "dot" : "dot offline"} />
          <span>
            {tr(saved.configured ? "Aktuell:" : "Gespeichert")}{!saved.configured && ":"}{" "}
            <strong>
              {tr(providers.find((p) => p.id === saved.provider)?.name) ||
                saved.provider}
            </strong>
            {saved.model && (
              <>
                {" "}
                ·{" "}
                {saved.model_name || saved.model.split("/").slice(1).join("/")}
              </>
            )}
          </span>
        </div>
      )}
      {saved?.provider && !saved.configured && <p role="status">{tr("Verbinde deinen Anbieter, um dieses Modell zu verwenden.")}</p>}
      {/* A saved address the administration withdrew: said in words, not only by the colour of the dot. When the model
          list or a check already says it below, that is the one place. */}
      {at === "saved" && <>
        <p role="status">{notApproved()}</p>
        <AddressApproval address={offered} admin={admin} busy={busy} approve={approve} noLoad />
      </>}
      {lost && ![modelError, error].includes(unpaired()) && <p role="status">{unpaired()}</p>}
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          const full = fullAddress();
          if (full === null) return;
          const request = new AbortController();
          const before = saved?.verified_at ?? null;
          setupRequest.current = request;
          setBusy(true);
          setChecking(true);
          setCancelled(false);
          modelRequest.current?.abort();
          setModelsLoading(false);
          setError("");
          setMessage("");
          try {
            await engineReady(setEngine, request.signal);
            const result = await api<{ model: Model; models: Model[] }>(
              "/provider/setup",
              {
                provider,
                api_key: key,
                base_url: full,
                model,
                clear_key: false,
              },
              "POST",
              request.signal,
              { untimed: true },
            );
            setChecking(false);
            setKey("");
            setModel(result.model.id);
            const connection = await current();
            setSaved(connection);
            onVerified?.(works(connection));
            answered(connection, result.model.name);
          } catch (e) {
            if (!request.signal.aborted) {
              setError((e as Error).message);
              // The check asked last: a refusal of the model list is not said a second time.
              setModelError((now) => (now === notApproved() ? "" : now));
            } else if (setupRequest.current === request) await afterCancel(before);
          } finally {
            setBusy(false);
            setChecking(false);
          }
        }}
      >
        <fieldset disabled={busy || !saved} className="connection-fields">
          <legend className="sr-only">{tr("KI-Zugang auswählen")}</legend>
          <div className="provider-fields">
            <label>
              {tr("Anbieter")}
              <select
                aria-label={tr("Anbieter")}
                value={choice}
                required
                onChange={(e) => choose(e.target.value)}
              >
                <option value="" disabled>{tr("Anbieter wählen")}</option>
                {providers.map((p) => (
                  <option key={p.id} value={p.id}>
                    {tr(p.name)}
                  </option>
                ))}
                <option value="custom">{tr("Anderer Anbieter")}</option>
              </select>
            </label>
            {local && <ModelPlace computers={computers} address={address} choose={place} error={computer ? modelError : ""} />}
            {local && !computer && (
              <div className="full">
                <label>
                  {tr("Adresse des Rechners mit dem Modell")}
                  <input
                    type="text"
                    inputMode="url"
                    autoCapitalize="none"
                    spellCheck={false}
                    required
                    value={base}
                    onChange={(e) => changeAddress(e.target.value)}
                    onBlur={enterAddress}
                    placeholder={tr("zum Beispiel 192.168.1.20")}
                    aria-describedby="local-address-state"
                    aria-invalid={badAddress || undefined}
                  />
                </label>
                {/* There from the start, so that what appears in it is read out. */}
                <div id="local-address-state" className="local-address-state" aria-live="polite">
                  {badAddress && <p>{tr("Das sieht nicht wie eine Adresse aus. Beispiel: 192.168.1.20 oder 192.168.1.20:1234.")}</p>}
                  {modelError && !(unapproved && modelError === notApproved()) && <p>{modelError}</p>}
                  {unapproved && <AddressApproval address={address} admin={admin} busy={busy} approve={approveHere} />}
                </div>
                <LocalGuide />
              </div>
            )}
            {!computer && <label>
              {local ? tr("API-Schlüssel · optional") : tr("API-Schlüssel")}
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={key}
                onChange={(e) => { setKey(e.target.value); clearModels(); }}
                required={!local && !retained && !address}
                placeholder={
                  retained
                    ? tr("Bereits gespeichert – nur zum Ändern einfügen")
                    : local
                      ? tr("Nur falls dein Programm einen verlangt")
                      : tr("Schlüssel hier einfügen")
                }
              />
            </label>}
            <ProviderKeyHint choice={choice} address={address} />
            {choice === "custom" && (
              <label className="full">
                {tr("API-Adresse · optional")}
                <input
                  type="url"
                  value={base}
                  onChange={(e) => changeAddress(e.target.value)}
                  placeholder={tr("https://dein-anbieter.example/v1")}
                />
              </label>
            )}
          </div>
          <div className="provider-fields">
            <label className="full">
              {tr("Modell")}
              <select
                ref={modelSelect}
                aria-label={tr("Modell")}
                value={manualModel ? "__manual__" : model}
                onChange={(e) => {
                  setMessage("");
                  setError("");
                  setManualModel(e.target.value === "__manual__");
                  if (e.target.value !== "__manual__") setModel(e.target.value);
                }}
              >
                <option value="">{tr("Automatisch auswählen")}</option>
                {model && !manualModel && !models.some((m) => m.id === model) && (
                  <option value={model}>{model}</option>
                )}
                {models.some((m) => m.new) && (
                  <optgroup label={tr("Neu bei deinem Anbieter")}>{models.filter((m) => m.new).map(option)}</optgroup>
                )}
                {models.filter((m) => !m.new).map(option)}
                <option value="__manual__">{tr("Modell-ID manuell eingeben")}</option>
              </select>
              {manualModel && (
                <input aria-label={tr("Modell-ID")} value={model} onChange={(e) => setModel(e.target.value)} />
              )}
              <small>
                {tr(
                  "Modell auswählen und darunter mit „Auswahl übernehmen und testen“ aktivieren.",
                )}
              </small>
            </label>
            <div className="full connection-load">
              <button type="button" className="secondary" disabled={modelsLoading || !provider}
                onClick={() => {
                  const full = fullAddress();
                  if (full !== null) void loadModels({ provider, base_url: full, api_key: key, clear_key: false });
                  if (!approved) void reread().catch(() => {});
                }}>
                {modelsLoading ? tr("Modelle werden geladen …") : tr("Modelle laden")}
              </button>
              {engine && !checking && <p role="status">{engine}</p>}
              {!local && modelError && <p role="status">{modelError}</p>}
              {at === "models" && <AddressApproval address={address} admin={admin} busy={busy} approve={approveHere} />}
            </div>
          </div>
          <div className="connection-submit">
            <button ref={submit} className="primary" type="submit" disabled={!provider}>
              {busy ? (
                <LoaderCircle className="spin" size={18} />
              ) : (
                <Check size={18} />
              )}{" "}
              {busy
                ? tr("Lumen richtet die Verbindung ein …")
                : tr("Auswahl übernehmen und testen")}
            </button>
            <p>
              {tr("Lumen kann mehrere kurze Testanfragen ohne deine Inhalte senden.")}{" "}
              {!local && tr("Es gelten die Kosten deines Anbieters.")}
            </p>
          </div>
          <details className="connection-advanced">
            <summary>
              <ChevronDown size={15} />
              {tr("Erweitert")}
              <span>{tr("Eigene Anbindung")}</span>
            </summary>
            <div className="provider-fields">
              {choice === "custom" && (
                <label>
                  {tr("Anbieter-Kennung")}
                  <input
                    value={custom}
                    onChange={(e) => {
                      setCustom(e.target.value);
                      clearModels();
                      setModel("");
                      setKey("");
                    }}
                    required
                    pattern="(?:[a-zA-Z0-9_]|-){1,80}"
                  />
                </label>
              )}
              {choice !== "custom" && !local && (
                <label className="full">
                  {tr("Eigene API-Adresse · optional")}
                  <input
                    type="url"
                    value={base}
                    onChange={(e) => changeAddress(e.target.value)}
                    placeholder={tr("Standard des Anbieters")}
                  />
                </label>
              )}
            </div>
            {admin && (
              <div className="connection-origin">
                <p>
                  {tr(
                    "Eigene Anbieteradresse für diesen Server erlauben, mit https:// oder, im eigenen Netz, mit http://. Schlüssel werden dabei nicht übertragen.",
                  )}
                </p>
                <div className="provider-fields">
                  <label className="full">
                    {tr("Adresse, die erlaubt wird")}
                    <input
                      type="text"
                      inputMode="url"
                      value={other}
                      onChange={(e) => {
                        setOther(e.target.value);
                        setOtherError("");
                        setPlain(null);
                      }}
                      placeholder={tr("https://dein-anbieter.example/v1")}
                    />
                  </label>
                </div>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy || !other}
                  onClick={() => {
                    setOtherError("");
                    let parsed: URL | null = null;
                    try {
                      parsed = new URL(other);
                    } catch {
                      // Said below, like every other address that cannot be approved.
                    }
                    if (
                      !parsed ||
                      parsed.username ||
                      parsed.password ||
                      !["https:", "http:"].includes(parsed.protocol)
                    )
                      return setOtherError(
                        tr("Bitte eine Adresse mit https:// oder http:// ohne Zugangsdaten eingeben."),
                      );
                    // An unencrypted address needs a second, deliberate step.
                    if (parsed.protocol === "http:") return setPlain(parsed.origin);
                    setPlain(null);
                    allow(parsed.origin, false);
                  }}
                >
                  {tr("Diese Anbieteradresse erlauben")}
                </button>
                {plain && <PlaintextNote origin={plain} busy={busy} allow={() => allow(plain, true)} cancel={() => setPlain(null)} />}
                {otherError && <p role="alert" className="error">{otherError}</p>}
                {origins.map((item) => (
                  <div className="list-row" key={item.origin}>
                    <code>{item.origin}</code>
                    {item.origin.startsWith("http://") && <small>{tr("unverschlüsselt")}</small>}
                    {!item.host_managed && (
                      <button
                        className="text-button"
                        type="button"
                        disabled={busy}
                        onClick={async () => {
                          if (
                            !confirm(
                              tr(
                                "Diese Anbieteradresse sperren? Zugehörige Modellanfragen werden beendet.",
                              ),
                            )
                          )
                            return;
                          setBusy(true);
                          setOtherError("");
                          try {
                            await api(
                              "/services/origins",
                              { origin: item.origin, purpose: "provider" },
                              "DELETE",
                            );
                            setOrigins(
                              origins.filter((o) => o.origin !== item.origin),
                            );
                            await reread();
                            // An address that was never saved leaves its message behind: it goes with the address.
                            if (granted.current?.origin === item.origin) {
                              const { text } = granted.current;
                              granted.current = null;
                              setMessage((now) => (now === text ? "" : now));
                            }
                          } catch (e) {
                            setOtherError((e as Error).message);
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        {tr("Adresse sperren")}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </details>
        </fieldset>
        {checking && (
          <div className="connection-submit">
            <p role="status">
              {engine || (local
                ? tr("Das Modell wird gerade geladen; beim ersten Mal kann das einige Minuten dauern. Mit „Abbrechen“ brichst du ab.")
                : tr("Modell auswählen und Antwort prüfen. Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab."))}
            </p>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                focusSubmit.current = true;
                setupRequest.current?.abort();
              }}
            >
              {tr("Abbrechen")}
            </button>
          </div>
        )}
        {cancelled && <p role="status">{tr("Abgebrochen.")}</p>}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {at === "check" && <div className="connection-load"><AddressApproval address={address} admin={admin} busy={busy} approve={approveHere} /></div>}
        {message && (
          <p role="status" className={limited ? "connection-feedback" : "connection-feedback healthy"}>
            {limited ? <Info size={17} /> : <Check size={17} />}
            {message}
          </p>
        )}
        {/* What stands in the way of the saved model, where the result of its check appears. */}
        {saved?.configured && <OwnModelNotes own={saved.own_model} retest={tr("Klick danach auf „Auswahl übernehmen und testen“.")} />}
        <small>
          {tr(
            "Dein Schlüssel wird verschlüsselt gespeichert. Eine bestehende Verbindung bleibt bis zur erfolgreichen Prüfung erhalten.",
          )}
        </small>
      </form>
      {saved&&<>
        <BesideSetup part="fallback" computers={computers} connection={saved} suggestions={models} admin={admin} approve={approve} offered={[offered]} offers={setSpare} origins={origins} changed={fallback=>setSaved(value=>value?{...value,fallback}:value)}/>
        <BesideSetup part="vision" computers={computers} connection={saved} admin={admin} approve={approve} offered={[offered, spare]} origins={origins} changed={vision=>setSaved(value=>value?{...value,vision}:value)}/>
        <LiveSetup connection={saved} admin={admin} approve={approve} changed={live=>setSaved(value=>value?{...value,live}:value)}/>
      </>}
    </section>
  );
}
