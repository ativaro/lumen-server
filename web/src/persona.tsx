import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import "./persona.css";

type Profile = Record<string, string>;
type Preset = { id: string; title: string; description: string; traits: Profile; example: string };
type Catalogue = {
  profile: Profile;
  revision: number;
  presets: Preset[];
  fields: { id: string; title: string; options: { id: string; title: string }[] }[];
};

export function PersonaSettings({ onDirty }: { onDirty: (dirty: boolean) => void }) {
  const [saved, setSaved] = useState<Catalogue | null>(null);
  const [draft, setDraft] = useState<Profile | null>(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);
  const dirty = !!saved && JSON.stringify(saved.profile) !== JSON.stringify(draft);
  useEffect(() => {
    let active = true;
    api<Catalogue>("/persona")
      .then((value) => {
        if (active) {
          setSaved(value);
          setDraft(value.profile);
          setError("");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [reload]);
  useEffect(() => {
    onDirty(dirty || busy);
    const leave = (event: BeforeUnloadEvent) => {
      if (dirty || busy) event.preventDefault();
    };
    window.addEventListener("beforeunload", leave);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", leave);
    };
  }, [dirty, busy, onDirty]);
  const preset = saved?.presets?.find((item) => item.id === draft?.preset);
  function change(patch: Profile) {
    setDraft((current) => ({ ...current, ...patch }));
    setNotice("");
  }
  async function save() {
    if (!saved || !draft) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await api<Pick<Catalogue, "profile" | "revision">>(
        "/persona",
        { profile: draft, revision: saved.revision },
        "PUT",
      );
      setSaved({ ...saved, ...value });
      setDraft(value.profile);
      setNotice(tr("Persönlichkeit gespeichert."));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel form-panel persona-settings" aria-label={tr("Personas")}>
      <h2>{tr("Personas")}</h2>
      <p>{tr("So spricht Lumen mit dir. Deine Persönlichkeit gilt für KI-Antworten auf diesem Server.")}</p>
      {error && (
        <div role="alert" className="error">
          <p>{error}</p>
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={() => {
              if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) {
                setReload((value) => value + 1);
                setNotice("");
              }
            }}
          >
            {tr("Aktuellen Stand laden")}
          </button>
        </div>
      )}
      {!draft || !saved || !preset ? (
        <p role="status">{tr("Personas werden geladen …")}</p>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <fieldset disabled={busy} className="persona-fields">
            <label>
              {tr("Persönlichkeitsvorlage")}
              <select
                value={draft.preset}
                onChange={(event) => {
                  const chosen = saved.presets.find((item) => item.id === event.target.value)!;
                  change({ ...chosen.traits, preset: chosen.id });
                }}
              >
                {saved.presets.map((item) => (
                  <option key={item.id} value={item.id}>
                    {tr(item.title)}
                  </option>
                ))}
              </select>
            </label>
            <p className="muted">{tr(preset.description)}</p>
            <div className="persona-preview" aria-label={tr("Beispielantwort")}>
              <h3>{tr("Beispiel · „Mein NAS ist nicht erreichbar.“")}</h3>
              <p>
                {draft.closeness === "personal" && draft.user_name ? draft.user_name + ", " : ""}
                {tr(preset.example)}
                {draft.length !== "short" &&
                  " " + tr("Danach sehen wir, ob die Anmeldung oder die Freigabe betroffen ist.")}
                {draft.length === "detailed" &&
                  " " + tr("Ich erkläre die Ergebnisse und den nächsten sinnvollen Schritt.")}
              </p>
              <small>
                {tr(
                  "Illustrative Vorschau ohne Modellanfrage. Echte Antworten hängen vom Auftrag und Modell ab.",
                )}
              </small>
            </div>
            <details>
              <summary>{tr("Persönlich anpassen")}</summary>
              <div className="persona-grid">
                {[
                  ["name", "Name der Persona"],
                  ["user_name", "Dein bevorzugter Name"],
                ].map(([key, title]) => (
                  <label key={key}>
                    {tr(title)}
                    <input
                      maxLength={60}
                      value={draft[key]}
                      onChange={(event) => change({ [key]: event.target.value })}
                    />
                  </label>
                ))}
                {saved.fields.map((field) => (
                  <label key={field.id}>
                    {tr(field.title)}
                    <select
                      value={draft[field.id]}
                      onChange={(event) => change({ [field.id]: event.target.value })}
                    >
                      {field.options.map((option) => (
                        <option key={option.id} value={option.id}>
                          {tr(option.title)}
                        </option>
                      ))}
                    </select>
                  </label>
                ))}
              </div>
            </details>
          </fieldset>
          <p className="muted">
            {tr(
              "Ab der nächsten Antwort. Werkzeugfreigaben, Gedächtnis und Stimme bleiben unabhängig. Desktop-Einstellungen werden nicht automatisch synchronisiert.",
            )}
          </p>
          <div className="inline-actions">
            <button type="submit" className="primary" disabled={busy || !dirty}>
              {tr(busy ? "Wird gespeichert …" : "Persönlichkeit übernehmen")}
            </button>
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={() =>
                change({
                  ...saved.presets[0].traits,
                  preset: "guide",
                  name: "Lumen",
                  user_name: "",
                  presentation: "neutral",
                  address: "du",
                })
              }
            >
              {tr("Auf Lotse zurücksetzen")}
            </button>
          </div>
          <p role="status">
            {dirty ? tr("Ungespeicherte Änderungen") : notice || tr("Alle Änderungen gespeichert")}
          </p>
        </form>
      )}
    </section>
  );
}

export function PersonaChoice({
  value,
  change,
  disabled,
}: {
  value: string;
  change: (value: string) => void;
  disabled: boolean;
}) {
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null),
    [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    let active = true;
    api<Catalogue>("/persona")
      .then((result) => {
        if (active) {
          setCatalogue(result);
          setError("");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [reload]);
  return (
    <div className="persona-picker">
      <label>
        {tr("Persona für dieses Gespräch")}
        <select
          value={value}
          disabled={disabled || !catalogue}
          onChange={(event) => change(event.target.value)}
        >
          <option value="">{tr("Meine Persona")}</option>
          {(catalogue?.presets || []).map((item) => (
            <option key={item.id} value={item.id}>
              {tr(item.title)}
            </option>
          ))}
        </select>
      </label>
      {error && (
        <span role="alert">
          {error}{" "}
          <button type="button" disabled={disabled} onClick={() => setReload((value) => value + 1)}>
            {tr("Erneut laden")}
          </button>
        </span>
      )}
    </div>
  );
}
