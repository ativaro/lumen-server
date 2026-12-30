import { missingFolder, StorageFolders } from "./storage-folders";
import { useEffect, useState } from "react";
import { HardDrive, Database, ShieldCheck, Plus, Cloud, Network, Pencil } from "lucide-react";
import { api } from "./api";
import { counted, decimal, tr, storageName } from "./i18n";
import { StorageWizard } from "./storage-wizard";
import "./storage.css";
import { StorageEditor } from "./storage-editor";

export type Target = {
  id: string;
  name: string;
  kind: string;
  checked_at: string | null;
  files: number;
  devices: number;
  budget_bytes: number;
  reserve_bytes: number;
  reserve_percent: number;
  encryption_enabled: boolean;
  /** A restore keeps this destination's files on this server. */
  held?: boolean;
  capacity: {
    used?: number;
    budget?: number;
    free?: number | null;
    total?: number | null;
    reserve?: number | null;
    state: string;
    dedicated: boolean;
  };
};
/** `budget_bytes` of a destination without a budget (the server's `NO_BUDGET`): 8388607 GiB. */
export const NO_BUDGET = 8388607 * 1024 ** 3;
export type Storage = {
  targets: Target[];
  classes: Record<string, string>;
  roots: { id: string; name: string }[];
  external_only?: boolean;
};

export function StorageSettings({
  initialAdding = false,
  setupOnly = false,
}: { initialAdding?: boolean; setupOnly?: boolean } = {}) {
  const [state, setState] = useState<Storage | null>(null);
  const [selection, setSelection] = useState<Record<string, string>>({});
  const [adding, setAdding] = useState(initialAdding);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showLegacy, setShowLegacy] = useState(false);
  const [editing, setEditing] = useState<Target | null>(null);
  async function load() {
    const data = await api<Storage>("/storage");
    setState(data);
    setSelection(data.classes);
  }
  async function run(work: () => Promise<void>, message: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await work();
      await load();
      setNotice(message);
    } catch (e) {
      setError(
        e instanceof Error ? e.message : tr("Speicherprüfung fehlgeschlagen."),
      );
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  // Every installation starts with a destination that takes nothing new (kind rest, `storage_classes`): it is shown
  // only where backups really lie on it, and it never counts as set up.
  const held = (t: Target) => t.kind !== "rest" || t.devices > 0 || t.files > 0;
  return (
    <section className="panel storage-settings" aria-labelledby="storage-heading">
      <div className="storage-heading">
        <div><h2 id="storage-heading">{tr("Deine Speicherorte")}</h2><p>{tr("Status, Belegung und Verwendung auf einen Blick.")}</p></div>
        <button className="primary" onClick={() => setAdding(true)} disabled={busy}><Plus size={16}/>{tr("Speicher hinzufügen")}</button>
      </div>
      {editing && state && <StorageEditor target={editing} storage={state} close={() => setEditing(null)} changed={load} />}
      {error && <p role="alert" className="storage-error">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {!state ? <p>{tr("Speicherziele werden geladen …")}</p> : <>
        {!setupOnly && <>
          <StorageFolders targets={state.targets}/>
          {state.targets.some(t => t.capacity.state === "unavailable" && !missingFolder(t)) && <p className="storage-offline" role="status">{tr("Ein Speicher ist nicht erreichbar. Seine Daten bleiben dort zugeordnet; Lumen verwendet keinen lokalen Ersatz.")}</p>}
          {state.targets.some(t => held(t) && ["local", "rest"].includes(t.kind) && !Object.values(state.classes).includes(t.id)) && <button className="text-button" onClick={() => setShowLegacy(!showLegacy)} aria-expanded={showLegacy}>{tr(showLegacy ? "Frühere Speicherorte ausblenden" : "Frühere Speicherorte anzeigen")}</button>}
          <div className="storage-card-grid">
              {state.targets.filter(t => held(t) && (showLegacy || !["local", "rest"].includes(t.kind) || Object.values(state.classes).includes(t.id))).map((t) => (
                <article className="storage-card" key={t.id}>
                  <div className="storage-card-icon">{t.kind==="s3"?<Cloud size={22}/>:t.kind==="filesystem"?<Network size={22}/>:<HardDrive size={22}/>}</div>
                  <div>
                    <strong>
                      {storageName(t.name)}
                    </strong>
                    <small>
                      {t.kind === "s3"
                        ? tr("S3-kompatibel")
                        : t.kind === "filesystem"
                          ? tr("Festplatte / NAS")
                          : tr("Lokal")}{" "}
                      · {t.files} {tr("Dateiversionen")} · {t.devices}{" "}
                      {tr("Geräte")}
                    </small>
                    {t.held && <small>{tr("Die Dateien dieses Speicherorts liegen seit dem Zurückholen auf diesem Server.")}</small>}
                    <p className={"storage-state " + t.capacity.state} role="status">{tr(t.capacity.state === "full" ? "Schreibpause: Speichergrenze erreicht" : t.capacity.state === "warning" ? "Wenig freier Speicher" : t.capacity.state === "unavailable" ? "Speicher nicht erreichbar" : t.capacity.state === "legacy" ? "Bisheriges Sicherungsziel · nur Wiederherstellung" : "Speicher bereit")}</p>
                    <p className="storage-card-usage">{t.capacity.used === undefined ? <span>{tr("Belegung derzeit nicht verfügbar")}</span> : t.budget_bytes < NO_BUDGET ? <><strong>{size(t.capacity.used)}</strong> / {size(t.budget_bytes)}<small>{tr("Lumen-Belegung / Budget")}</small></> : <><strong>{size(t.capacity.used)}</strong> {tr("Belegt")}{t.capacity.free != null && <> · <strong>{size(t.capacity.free)}</strong> {tr("Frei")}</>}</>}</p>
                    {t.capacity.used !== undefined && t.budget_bytes < NO_BUDGET && <meter min={0} max={Math.max(1, t.budget_bytes)} value={Math.min(t.capacity.used, t.budget_bytes)} aria-label={tr("Lumen-Belegung")} />}
                    <div className="storage-tags">{Object.entries(state.classes).filter(([, id]) => id === t.id && t.kind !== "rest").map(([category]) => <span key={category}>{tr(({data: "Drive", photos: "Photos", app_data: "Anwendungsdaten", vault: "Tresore", backup: "Gerätesicherungen"} as Record<string,string>)[category] || category)}</span>)}</div>
                    <div className="storage-card-actions">
                      {t.kind !== "rest" && <button className="secondary" disabled={busy} onClick={() => setEditing(t)} aria-label={tr("Bearbeiten") + ": " + storageName(t.name)}><Pencil size={16}/>{tr("Bearbeiten")}</button>}
                      <button className="text-button" disabled={busy} onClick={() => void run(async () => { await api("/storage/targets/" + t.id + "/check", {}); }, tr("Speicherziel erfolgreich geprüft."))}>{tr("Verbindung prüfen")}</button>
                    </div>
                  </div>
                </article>
              ))}

          </div>
          <h3>{tr("Hier speichert Lumen neue Daten")}</h3>
          <div className="storage-purpose-summary">{Object.entries({data:"Drive",photos:"Photos",app_data:"Anwendungsdaten",vault:"Tresore",backup:"Gerätesicherungen"}).map(([key,label]) => <div key={key}><span>{tr(label)}</span><strong>{storageName(state.targets.find(t=>t.id===state.classes[key] && t.kind!=="rest")?.name ?? "") || tr("Noch nicht eingerichtet")}</strong></div>)}</div>
          {state.classes.data && [state.classes.photos, state.classes.vault].includes(state.classes.data) && <p>{tr(state.classes.photos !== state.classes.data ? "Drive und Tresore liegen auf demselben Speicher. Ohne Sicherung gibt es keine zweite Kopie." : state.classes.vault !== state.classes.data ? "Drive und Photos liegen auf demselben Speicher. Ohne Sicherung gibt es keine zweite Kopie." : "Drive, Photos und Tresore liegen auf demselben Speicher. Ohne Sicherung gibt es keine zweite Kopie.")}</p>}
          <p className="muted">{tr("Vorhandene Dateien werden nicht verschoben. Bereits verbundene Geräte behalten ihr Backup-Ziel.")}</p>
          <details className="storage-management"><summary>{tr("Zuordnung ändern")}</summary>
              <div className="storage-classes">
                {(["data", "photos", "app_data", "vault", "backup"] as const).map(
                  (category) => (
                    <form
                      key={category}
                      onSubmit={(e) => {
                        e.preventDefault();
                        void run(async () => {
                          await api(
                            "/storage/classes/" + category,
                            { target_id: selection[category] },
                            "PUT",
                          );
                        }, tr("Standardziel gespeichert. Bestehende Daten bleiben am bisherigen Ort."));
                      }}
                    >
                      <h3>
                        {category !== "backup" ? (
                          <Database size={20} />
                        ) : (
                          <ShieldCheck size={20} />
                        )}
                        {category === "data"
                          ? tr("Drive")
                          : category === "photos" ? tr("Photos")
                          : category === "app_data"
                            ? tr("Anwendungsdaten")
                            : category === "vault"
                              ? tr("Tresore")
                              : tr("Gerätesicherungen")}
                      </h3>
                      <p>
                        {category === "data"
                          ? tr(
                              "Uploads und bewusst in Drive gespeicherte Ergebnisse.",
                            )
                          : category === "photos" ? tr("Originale, bearbeitete Fotos und Vorschauen.")
                          : category === "app_data"
                            ? tr(
                                "Neue Kontextdateien, Notizanhänge und Auftragsergebnisse. Gedächtnistexte bleiben in der Datenbank.",
                              )
                            : category === "vault"
                              ? tr(
                                  "Verschlüsselte Tresorfassungen. Ein eigener Speicher ist empfohlen.",
                                )
                              : tr(
                                  "Sicherungen neu verbundener Geräte. Bestehende Geräte behalten ihr Ziel.",
                                )}
                      </p>
                      <label>
                        {tr("Standardziel")}
                        <select
                          aria-label={
                            category === "data"
                              ? tr("Standardziel für Daten")
                              : category === "photos" ? tr("Standardziel für Photos")
                              : category === "app_data"
                                ? tr("Standardziel für Anwendungsdaten")
                                : category === "vault"
                                  ? tr("Standardziel für Tresore")
                                  : tr("Standardziel für Gerätesicherungen")
                          }
                          disabled={busy}
                          value={state.targets.some(t => t.id === selection[category] && t.kind !== "rest") ? selection[category] : ""}
                          onChange={(e) =>
                            setSelection({
                              ...selection,
                              [category]: e.target.value,
                            })
                          }
                        >
                          <option value="" disabled>
                            {tr("Speicherziel wählen")}
                          </option>
                          {state.targets
                            .filter((t) =>
                              t.kind !== "rest" && (!(state.external_only || category === "backup")
                                || t.capacity.dedicated || t.id === state.classes[category]),
                            )
                            .map((t) => (
                              <option value={t.id} key={t.id} disabled={t.capacity.state === "unavailable"}>
                                {storageName(t.name)}
                                {t.capacity.state === "unavailable" && ` · ${tr("Speicher nicht erreichbar")}`}
                              </option>
                            ))}
                        </select>
                      </label>
                      <button
                        className="secondary"
                        disabled={
                          busy ||
                          !selection[category] ||
                          selection[category] === state.classes[category]
                        }
                      >
                        {tr("Als Standard verwenden")}
                      </button>
                    </form>
                  ),
                )}
              </div>
              <p className="muted">
                {tr(
                  "Ein Wechsel verschiebt keine vorhandenen Daten. Nicht erreichbare Ziele werden nicht durch lokalen Speicher ersetzt.",
                )}
              </p>

          </details>
          <details className="storage-management"><summary>{tr("Vorhandene Daten verwalten")}</summary><StorageMigration kind="files" /></details>
        </>}
        {adding && <StorageWizard storage={state} close={() => setAdding(false)} changed={load} />}
      </>}
    </section>
  );
}

type Usage = {
  files: number;
  application: number;
  knowledge: number;
  cache: number | null;
  backups: number;
  backups_complete: boolean;
};
const size = (n: number) =>
  n < 1024
    ? n + " B"
    : n < 1024 ** 2
      ? decimal(n / 1024, 1) + " KiB"
      : n < 1024 ** 3
        ? decimal(n / 1024 ** 2, 1) + " MiB"
        : decimal(n / 1024 ** 3, 1) + " GiB";
export function StorageUsage() {
  const [usage, setUsage] = useState<Usage | null>(null),
    [error, setError] = useState("");
  useEffect(() => {
    const c = new AbortController();
    setUsage(null);
    setError("");
    api<Usage>(
      "/files-storage",
      undefined,
      undefined,
      c.signal,
    )
      .then((v) => {
        if (!c.signal.aborted) setUsage(v);
      })
      .catch((e) => {
        if (!c.signal.aborted) setError(e.message);
      });
    return () => c.abort();
  }, []);
  return (
    <section className="panel form-panel">
      <h2>{tr("Speicherbelegung")}</h2>
      <p>
        {tr(
          "Dateien und Anwendungsdaten werden getrennt erfasst. Angezeigt werden nur Daten, auf die du Zugriff hast.",
        )}
      </p>
      {error && <p role="alert">{error}</p>}
      {usage ? (
        <dl className="storage-breakdown">
          <div>
            <dt>{tr("Dateien")}</dt>
            <dd>{size(usage.files)}</dd>
            <small>{tr("Mit Versionen und Papierkorb")}</small>
          </div>
          <div>
            <dt>{tr("Anwendungsdaten")}</dt>
            <dd>{size(usage.application + usage.knowledge)}</dd>
            <small>{tr("App-Dateien, Notizen und Gedächtnis-Einträge")}</small>
          </div>
          <div>
            <dt>{tr("Cache")}</dt>
            <dd>
              {usage.cache === null
                ? tr("Nicht ermittelbar")
                : size(usage.cache)}
            </dd>
            <small>{tr("Dein Engine-Cache")}</small>
          </div>
          <div>
            <dt>{tr("Gerätesicherungen")}</dt>
            <dd>
              {usage.backups_complete
                ? size(usage.backups)
                : tr("Teilweise erfasst")}
            </dd>
            <small>
              {usage.backups_complete
                ? tr("Deine extern gespeicherten Sicherungsblöcke")
                : tr("Lokale Sicherungs-Volumes werden separat verwaltet.")}
            </small>
          </div>
        </dl>
      ) : (
        !error && <p role="status">{tr("Speicherbelegung wird geladen …")}</p>
      )}
      <p className="muted">
        {tr(
          "Temporäre Upload- und Lesedaten werden nach der Verarbeitung automatisch freigegeben. Laufende Engines und ihr Cache bleiben unangetastet.",
        )}
      </p>
    </section>
  );
}

export type VaultStorageState = {
  ready: boolean;
  configured: boolean;
  state: string;
  name?: string;
  legacy: number;
  admin: boolean;
  message?: string;
  one_storage?: boolean;
};
export function VaultStorageSetup({
  state,
  refresh,
}: {
  state: VaultStorageState;
  refresh: () => Promise<void>;
}) {
  const [opened, setOpened] = useState(false),
    [targets, setTargets] = useState<Target[]>([]),
    [choice, setChoice] = useState(""),
    [adding, setAdding] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const load = async () => {
    const data = await api<Storage>("/storage");
    setTargets(data.targets.filter((t) => t.capacity.dedicated));
  };
  return (
    <section className="panel form-panel vault-storage-setup">
      <ShieldCheck size={28} />
      <h2>
        {tr(
          state.ready
            ? "Geschützter Speicher verbunden"
            : state.state === "full"
              ? "Speicher voll – Schreiben pausiert"
              : "Ein sicherer Platz für deinen Tresor",
        )}
      </h2>
      <p>
        {state.ready
          ? storageName(state.name ?? "")
          : tr(
              state.state === "full" && !state.admin
                ? "Bestehende Tresore kannst du weiterhin lesen und exportieren."
                : "Verbinde ein Datenvolume, NAS oder S3. Bestehende Tresore kannst du weiterhin lesen und exportieren.",
            )}
      </p>
      {!state.ready && state.message && (
        <p role="status">{tr(state.message)}</p>
      )}
      {!state.ready && !state.admin && (
        <p>
          {tr(
            state.state === "full"
              ? "Die Serververwaltung muss wieder Platz schaffen."
              : "Die Serververwaltung muss zuerst zusätzlichen Speicher einrichten.",
          )}
        </p>
      )}
      {state.admin && (
        <button
          onClick={() => {
            setOpened(!opened);
            void load().catch((e) => setError(e.message));
          }}
          aria-expanded={opened}
        >
          {tr("Speicher einrichten")}
        </button>
      )}
      {error && <p role="alert">{error}</p>}
      {opened && (
        <>
          <h3>{tr("1 · Speicherziel vorbereiten")}</h3>
          <p>
            {tr(
              "Wähle ein geprüftes zusätzliches Ziel. Ein weiterer Ordner auf der Systempartition genügt nicht.",
            )}
          </p>
          <button onClick={() => setAdding(!adding)} aria-expanded={adding}>
            {tr("Speicherziel hinzufügen oder prüfen")}
          </button>
          {adding && (
            <>
              <StorageSettings initialAdding setupOnly />
              <button
                onClick={() => void load().catch((e) => setError(e.message))}
              >
                {tr("Ziele neu laden")}
              </button>
            </>
          )}
          <h3>{tr("2 · Für Vault verwenden")}</h3>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setBusy(true);
              setError("");
              void (async () => {
                try {
                  for (const c of ["vault", "backup"])
                    await api(
                      "/storage/classes/" + c,
                      { target_id: choice },
                      "PUT",
                    );
                  await refresh();
                  setOpened(false);
                } catch (e) {
                  setError(
                    e instanceof Error
                      ? e.message
                      : tr("Speicherprüfung fehlgeschlagen."),
                  );
                } finally {
                  setBusy(false);
                }
              })();
            }}
          >
            <label>
              {tr("Zusätzliches Speicherziel")}
              <select
                value={choice}
                onChange={(e) => setChoice(e.target.value)}
                required
                disabled={busy}
              >
                <option value="">{tr("Speicherziel wählen")}</option>
                {targets.map((t) => (
                  <option key={t.id} value={t.id}>
                    {storageName(t.name)}
                  </option>
                ))}
              </select>
            </label>
            {!targets.length && (
              <p>
                {tr("Noch kein zusätzliches geprüftes Speicherziel vorhanden.")}
              </p>
            )}
            <p>
              {tr(
                "Neue Tresore und neue Gerätesicherungen verwenden dieses Ziel. Vorhandene Daten werden nicht ungefragt verschoben.",
              )}
            </p>
            <button className="primary" disabled={busy || !choice}>
              {tr(busy ? "Wird geprüft …" : "Prüfen und aktivieren")}
            </button>
          </form>
        </>
      )}
      {state.admin && state.ready && (
        <StorageMigration kind="vault" onDone={refresh} />
      )}
    </section>
  );
}
export function StorageMigration({
  kind,
  onDone = async () => {},
}: {
  kind: "vault" | "files";
  onDone?: () => Promise<void>;
}) {
  const [rows, setRows] = useState<{ id: string; kind?: string }[]>([]),
    [busy, setBusy] = useState(false),
    [done, setDone] = useState(0),
    [error, setError] = useState("");
  const endpoint =
    kind === "vault"
      ? "/vault/storage/migration"
      : "/storage/encryption-pending";
  useEffect(() => {
    void api<typeof rows>(endpoint)
      .then(setRows)
      .catch((e) => setError(e.message));
  }, [endpoint]);
  if (!rows.length && !busy && !error) return null;
  return (
    <div className="storage-migration">
      <h3>
        {tr(
          kind === "vault"
            ? "Vorhandene Tresore übertragen"
            : "Bestehende Dateien verschlüsseln",
        )}
      </h3>
      <p>
        {tr(
          "Jede Datei wird kopiert, zurückgelesen und geprüft. Erst danach wird die bisherige Ablage ersetzt. Bei einem Fehler bleibt die Quelle erhalten.",
        )}
      </p>
      {error && <p role="alert">{error}</p>}
      {busy && (
        <p role="status">
          {counted(done, "1 Datei geprüft und übertragen", "Dateien geprüft und übertragen")}
        </p>
      )}
      <button
        disabled={busy}
        onClick={() => {
          setBusy(true);
          setError("");
          setDone(0);
          void (async () => {
            try {
              let batch = rows;
              while (batch.length) {
                for (const r of batch) {
                  await api(
                    kind === "vault"
                      ? "/vault/storage/migrate/" + r.kind + "/" + r.id
                      : "/storage/encrypt/" + r.id,
                    {},
                  );
                  setDone((n) => n + 1);
                }
                batch = await api(endpoint);
                setRows(batch);
              }
              await onDone();
            } catch (e) {
              setError(
                e instanceof Error
                  ? e.message
                  : tr("Übertragung fehlgeschlagen."),
              );
            } finally {
              setBusy(false);
            }
          })();
        }}
      >
        {tr(
          busy
            ? "Wird übertragen …"
            : kind === "vault"
              ? "Jetzt sicher übertragen"
              : "Jetzt verschlüsseln",
        )}
      </button>
    </div>
  );
}
