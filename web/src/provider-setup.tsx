import { tr } from "./i18n";
import { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  KeyRound,
  LoaderCircle,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api } from "./api";
import {VisionSetup} from "./vision-setup";

type Connection = {
  provider: string;
  model: string;
  vision_model?: string;
  model_name: string;
  base_url: string;
  has_key: boolean;
  configured: boolean;
  verified_at: string | null;
};
type Model = { id: string; name: string };
const providers = [
  { id: "ollama", name: "Ollama Cloud", url: "https://ollama.com/v1" },
  { id: "anthropic", name: "Anthropic · Claude", url: "" },
  { id: "openai", name: "OpenAI", url: "" },
  { id: "google", name: "Google · Gemini", url: "" },
  { id: "openrouter", name: "OpenRouter", url: "" },
  { id: "opencode", name: "OpenCode Zen", url: "" },
];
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
  const [saved, setSaved] = useState<Connection | null>(null),
    [mode, setMode] = useState("free"),
    [choice, setChoice] = useState("ollama"),
    [custom, setCustom] = useState("custom"),
    [base, setBase] = useState("https://ollama.com/v1"),
    [key, setKey] = useState(""),
    [model, setModel] = useState(""),
    [models, setModels] = useState<Model[]>([]),
    [modelsLoading, setModelsLoading] = useState(false),
    [modelError, setModelError] = useState(""),
    [manualModel, setManualModel] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const modelRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    let active = true;
    clearModels();
    setSaved(null);
    setKey("");
    api<Connection>("/provider")
      .then((cfg) => {
        if (!active) return;
        setSaved(cfg);
        onVerified?.(Boolean(cfg.verified_at));
        setMode(
          cfg.provider === "opencode" && !cfg.has_key && !cfg.base_url
            ? "free"
            : "own",
        );
        const known = providers.find(
          (p) => p.id === cfg.provider && p.url === cfg.base_url,
        );
        setChoice(known?.id ?? "custom");
        setCustom(cfg.provider);
        setBase(cfg.base_url);
        setModel(cfg.model);
        void loadModels({ provider: cfg.provider, base_url: cfg.base_url, api_key: "", clear_key: false });
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
      modelRequest.current?.abort();
    };
  }, []);
  const provider =
    mode === "free" ? "opencode" : choice === "custom" ? custom : choice;
  const address = mode === "free" ? "" : base;
  const retained =
    mode !== "free" &&
    saved?.has_key &&
    provider === saved.provider &&
    address.replace(/\/$/, "") === saved.base_url.replace(/\/$/, "");
  function clearModels() {
    modelRequest.current?.abort();
    setModels([]);
    setModelsLoading(false);
    setModelError("");
    setManualModel(false);
  }
  async function loadModels(body = {
    provider, base_url: address, api_key: mode === "free" ? "" : key, clear_key: mode === "free",
  }) {
    modelRequest.current?.abort();
    const request = new AbortController();
    modelRequest.current = request;
    setModelsLoading(true);
    setModelError("");
    try {
      const rows = await api<Model[]>("/provider/models", body, "POST", request.signal);
      if (!request.signal.aborted) {
        setModels(rows);
        if (!rows.length) setModelError(tr("Keine Modelle gefunden. Du kannst eine Modell-ID manuell eingeben."));
      }
    } catch (e) {
      if (!request.signal.aborted) setModelError((e as Error).message);
    } finally {
      if (!request.signal.aborted) setModelsLoading(false);
    }
  }
  function changeAddress(value: string) {
    clearModels();
    setBase(value);
    setKey("");
    setModel("");
    setMessage("");
  }
  function choose(next: string) {
    clearModels();
    setChoice(next);
    setCustom("custom");
    setBase(providers.find((p) => p.id === next)?.url ?? "");
    setKey("");
    setModel("");
    setModels([]);
    setMessage("");
    setError("");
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
            saved?.verified_at
              ? "connection-badge verified"
              : "connection-badge"
          }
        >
          <ShieldCheck size={16} />
          {saved?.verified_at
            ? tr("Antwort geprüft")
            : saved?.configured
              ? tr("Gespeichert")
              : tr("Noch nicht eingerichtet")}
        </span>
      </div>
      {saved?.configured && (
        <div className="current-connection">
          <span className={saved.verified_at ? "dot" : "dot offline"} />
          <span>
            {tr("Aktuell:")}{" "}
            <strong>
              {providers.find((p) => p.id === saved.provider)?.name ??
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
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          modelRequest.current?.abort();
          setModelsLoading(false);
          setError("");
          setMessage("");
          try {
            const result = await api<{ model: Model; models: Model[] }>(
              "/provider/setup",
              {
                provider,
                api_key: mode === "free" ? "" : key,
                base_url: address,
                model,
                clear_key: mode === "free",
              },
            );
            setKey("");
            setModel(result.model.id);
            const connection = await api<Connection>("/provider");
            setSaved(connection);
            onVerified?.(Boolean(connection.verified_at));
            setMessage(
              tr("Bereit. ") + result.model.name + tr(" hat geantwortet."),
            );
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <fieldset disabled={busy || !saved} className="connection-fields">
          <legend className="sr-only">{tr("KI-Zugang auswählen")}</legend>
          <div className="connection-choices">
            <label
              className={
                mode === "free"
                  ? "connection-choice selected"
                  : "connection-choice"
              }
            >
              <input
                type="radio"
                name="connection-mode"
                value="free"
                checked={mode === "free"}
                onChange={() => {
                  setMode("free");
                  clearModels();
                  setModel("");
                  setKey("");
                  setMessage("");
                  setError("");
                }}
              />
              <Sparkles size={25} />
              <span>
                <strong>
                  {tr("Kostenlos starten")}
                  <small>{tr("Empfohlen")}</small>
                </strong>
                <span>
                  {tr(
                    "Ohne Schlüssel. Lumen wählt ein kostenloses OpenCode-Modell.",
                  )}
                </span>
              </span>
            </label>
            <label
              className={
                mode === "own"
                  ? "connection-choice selected"
                  : "connection-choice"
              }
            >
              <input
                type="radio"
                name="connection-mode"
                value="own"
                checked={mode === "own"}
                onChange={() => {
                  setMode("own");
                  clearModels();
                  if (choice === "opencode" && !saved?.has_key)
                    choose("ollama");
                  setKey("");
                  setModel("");
                  setMessage("");
                  setError("");
                }}
              />
              <KeyRound size={25} />
              <span>
                <strong>{tr("Eigenen Anbieter verbinden")}</strong>
                <span>
                  {tr(
                    "Du hast bereits einen API-Schlüssel? Verwende deinen Zugang.",
                  )}
                </span>
              </span>
            </label>
          </div>
          {mode === "own" && (
            <div className="provider-fields">
              <label>
                {tr("Anbieter")}
                <select
                  aria-label={tr("Anbieter")}
                  value={choice}
                  onChange={(e) => choose(e.target.value)}
                >
                  {providers.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                  <option value="custom">{tr("Anderer Anbieter")}</option>
                </select>
              </label>
              <label>
                {tr("API-Schlüssel")}
                <input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={key}
                  onChange={(e) => { setKey(e.target.value); clearModels(); }}
                  required={!retained && choice !== "custom"}
                  placeholder={
                    retained
                      ? tr("Bereits gespeichert – nur zum Ändern einfügen")
                      : tr("Schlüssel hier einfügen")
                  }
                />
              </label>
              {choice === "custom" && (
                <label className="full">
                  {tr("API-Adresse · optional")}
                  <input
                    type="url"
                    value={base}
                    onChange={(e) => changeAddress(e.target.value)}
                    placeholder="https://dein-anbieter.example/v1"
                  />
                </label>
              )}
            </div>
          )}
          <div className="provider-fields">
            <label className="full">
              {tr("Modell")}
              <select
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
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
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
            <div className="full">
              <button type="button" className="secondary" disabled={modelsLoading}
                onClick={() => void loadModels()}>
                {modelsLoading ? tr("Modelle werden geladen …") : tr("Modelle laden")}
              </button>
              {modelError && <p role="status">{modelError}</p>}
            </div>
          </div>
          <div className="connection-submit">
            <button className="primary" type="submit">
              {busy ? (
                <LoaderCircle className="spin" size={18} />
              ) : (
                <Check size={18} />
              )}{" "}
              {busy
                ? tr("Lumen richtet die Verbindung ein …")
                : mode === "free"
                  ? tr("Kostenlos starten")
                  : tr("Auswahl übernehmen und testen")}
            </button>
            <p>
              {tr("Eine kurze Testanfrage ohne deine Inhalte.")}{" "}
              {mode === "free"
                ? tr("Die Verfügbarkeit hängt vom Anbieter ab.")
                : tr("Es gelten die Kosten deines Anbieters.")}
            </p>
          </div>
          <details className="connection-advanced">
            <summary>
              <ChevronDown size={15} />
              {tr("Erweitert")}
              <span>{tr("Eigene Anbindung")}</span>
            </summary>
            <div className="provider-fields">
              {mode === "own" && choice === "custom" && (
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
              {mode === "own" && choice !== "custom" && (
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
                    "Eigene HTTPS-Anbieteradresse für diesen Server erlauben. Schlüssel werden dabei nicht übertragen.",
                  )}
                </p>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy || !address}
                  onClick={async () => {
                    setError("");
                    setBusy(true);
                    try {
                      const parsed = new URL(address);
                      if (
                        parsed.username ||
                        parsed.password ||
                        parsed.protocol !== "https:"
                      )
                        throw new Error(
                          tr(
                            "Bitte eine HTTPS-Adresse ohne Zugangsdaten eingeben.",
                          ),
                        );
                      await api("/services/origins", {
                        origin: parsed.origin,
                        purpose: "provider",
                      });
                      setOrigins(
                        await api("/services/origins?purpose=provider"),
                      );
                      setMessage(
                        tr(
                          "Anbieteradresse erlaubt. Du kannst die Verbindung jetzt prüfen.",
                        ),
                      );
                    } catch (e) {
                      setError((e as Error).message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  {tr("Diese Anbieteradresse erlauben")}
                </button>
                {origins.map((item) => (
                  <div className="list-row" key={item.origin}>
                    <code>{item.origin}</code>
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
                          setError("");
                          try {
                            await api(
                              "/services/origins",
                              { origin: item.origin, purpose: "provider" },
                              "DELETE",
                            );
                            setOrigins(
                              origins.filter((o) => o.origin !== item.origin),
                            );
                          } catch (e) {
                            setError((e as Error).message);
                          } finally {
                            setBusy(false);
                          }
                        }}
                      >
                        {tr("Sperren")}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </details>
        </fieldset>
        {busy && (
          <p role="status" className="connection-feedback">
            {tr(
              "Modell auswählen und Antwort prüfen. Das kann etwa eine Minute dauern.",
            )}
          </p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {message && (
          <p role="status" className="connection-feedback healthy">
            <Check size={17} />
            {message}
          </p>
        )}
        <small>
          {tr(
            "Dein Schlüssel wird verschlüsselt gespeichert. Eine bestehende Verbindung bleibt bis zur erfolgreichen Prüfung erhalten.",
          )}
        </small>
      </form>
      {saved?.configured&&<VisionSetup connection={saved} changed={model=>setSaved(value=>value?{...value,vision_model:model}:value)}/>}
    </section>
  );
}
