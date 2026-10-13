import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { Monitor, ShieldCheck, RotateCcw } from "lucide-react";
import { api } from "./api";
import { Empty, PageTitle } from "./ui";

type Device = {
  id: string;
  name: string;
  revoked: boolean;
  backup_disposition?: string;
  last_backup: string | null;
  last_check: string | null;
  last_restore: string | null;
  backup_state: string;
  backup_operation: string;
  backup_error: string;
};
type Grant = {
  id: string;
  source_device: string;
  target_device: string;
  expires: string;
  revoked: boolean;
};
const date = (value: string | null) =>
  value ? new Date(value).toLocaleString() : tr("Noch nicht gemeldet");
const operations: Record<string, string> = {
  backup: "Sicherung",
  check: "Vollständige Prüfung",
  restore: "Wiederherstellung",
};
const states: Record<string, string> = {
  idle: "Bereit",
  running: "Läuft",
  completed: "Abgeschlossen",
  failed: "Fehlgeschlagen",
  cancelled: "Abgebrochen",
  interrupted: "Verbindung unterbrochen",
};
const errors: Record<string, string> = {
  quota: "Speichergrenze erreicht",
  storage: "Speicherdienst meldet einen Fehler",
  unavailable: "Sicherungsdienst nicht erreichbar",
  client: "Auf dem Desktop fehlgeschlagen – Details in Vault",
};

export function Backups({
  action,
  embedded = false,
}: {
  embedded?: boolean;
  action: (fn: () => Promise<void>) => void;
}) {
  const [devices, setDevices] = useState<Device[]>([]),
    [grants, setGrants] = useState<Grant[]>([]);
  const [source, setSource] = useState(new URLSearchParams(location.search).get("source") ?? ""),
    [target, setTarget] = useState(""),
    [message, setMessage] = useState("");
  const load = async () => {
    const [d, g] = await Promise.all([
      api<Device[]>("/devices?include_removed=true"),
      api<Grant[]>("/backups/recovery"),
    ]);
    setDevices(d);
    setGrants(g);
  };
  useEffect(() => {
    action(load);
    const timer = setInterval(() => action(load), 10000);
    return () => clearInterval(timer);
  }, []);
  const active = grants.filter(
    (g) => !g.revoked && Date.parse(g.expires) > Date.now(),
  );
  return (
    <>
      {!embedded && (
        <PageTitle
          eyebrow={tr("EIN SICHERER ORT")}
          title={tr("Lumen Sicherungen")}
        />
      )}
      <div className="panel backup-intro">
        <ShieldCheck size={50} />
        <div>
          <h2>{tr("Dein Tresor bleibt dein Tresor.")}</h2>
          <p>
            {tr(
              "Dein Desktop verschlüsselt die Dateien. Der Schlüssel bleibt bei dir. Sicherung und vollständige Prüfung werden getrennt angezeigt; die Meldungen stammen vom jeweiligen Gerät.",
            )}
          </p>
        </div>
      </div>
      <section className="panel">
        <div className="section-title">
          <h2>{tr("Deine Sicherungen")}</h2>
        </div>
        {devices.length ? (
          devices.map((d) => (
            <div key={d.id} className="list-row">
              <Monitor />
              <span>
                <strong>
                  {d.name}
                  {d.revoked ? tr(" · Gerät getrennt") : ""}
                </strong>
                {d.backup_disposition === "delete" && <small>{tr("Zur Löschung bestimmt · Status unter Geräte prüfen")}</small>}
                <small>
                  {tr(operations[d.backup_operation]) || tr("Sicherung")} ·{" "}
                  {tr(states[d.backup_state]) || tr("Bereit")}
                </small>
                {d.backup_error && (
                  <small role="status">
                    {tr(errors[d.backup_error]) ||
                      tr("Fehler – Details auf dem Desktop prüfen")}
                  </small>
                )}
                <small>
                  {tr("Letzte Sicherung:")}
                  {date(d.last_backup)}
                </small>
                <small>
                  {tr("Vollständig geprüft:")}
                  {date(d.last_check)}
                </small>
                {d.last_restore && (
                  <small>
                    {tr("Wiederhergestellt:")}
                    {date(d.last_restore)}
                  </small>
                )}
              </span>
              <button
                className="secondary"
                disabled={d.backup_disposition === "delete"}
                onClick={() => {
                  setSource(d.id);
                  setTarget("");
                  setMessage("");
                }}
              >
                <RotateCcw size={16} />
                {tr("Wiederherstellen")}
              </button>
            </div>
          ))
        ) : (
          <Empty
            icon={ShieldCheck}
            title={tr("Verbinde zuerst deinen Desktop")}
            text={tr(
              "Unter Geräte bestätigst du die Verbindung. Danach wählst du Lumen Server im Sicherungsassistenten von Vault.",
            )}
          />
        )}
      </section>
      {source && (
        <section className="panel form-panel">
          <h2>{tr("Sicherung auf einem anderen Desktop öffnen")}</h2>
          <p>
            {tr(
              "Wähle einen verbundenen Desktop. Er erhält für eine Stunde lesenden Zugriff auf die Sicherung von",
            )}{" "}
            {devices.find((d) => d.id === source)?.name}
            {tr(
              ". Deinen Sicherungsschlüssel gibst du ausschließlich dort in Vault ein.",
            )}
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              action(async () => {
                await api("/backups/" + source + "/recovery", {
                  target_device: target,
                });
                await load();
                setMessage(
                  tr(
                    "Freigegeben. Auf dem Zielgerät: Vault → Sicherungen → Sicherung einrichten → Lumen Server → Wiederherstellen. Den Assistenten gegebenenfalls neu öffnen.",
                  ),
                );
              });
            }}
          >
            <label>
              {tr("Zielgerät")}
              <select
                required
                value={target}
                onChange={(e) => setTarget(e.target.value)}
              >
                <option value="">{tr("Desktop auswählen")}</option>
                {devices
                  .filter((d) => !d.revoked && d.id !== source)
                  .map((d) => (
                    <option value={d.id} key={d.id}>
                      {d.name}
                    </option>
                  ))}
              </select>
            </label>
            {!devices.some((d) => !d.revoked && d.id !== source) && (
              <p>{tr("Verbinde den neuen Desktop zuerst unter Geräte.")}</p>
            )}
            <button className="primary" disabled={!target}>
              {tr("Für eine Stunde freigeben")}
            </button>
          </form>
          <p role="status">{message}</p>
        </section>
      )}
      {active.length > 0 && (
        <section className="panel">
          <h2>{tr("Aktive Wiederherstellungsfreigaben")}</h2>
          {active.map((g) => (
            <div className="list-row" key={g.id}>
              <ShieldCheck />
              <span>
                <strong>
                  {devices.find((d) => d.id === g.source_device)?.name} →{" "}
                  {devices.find((d) => d.id === g.target_device)?.name}
                </strong>
                <small>
                  {tr("Nur Wiederherstellung · bis")}
                  {date(g.expires)}
                </small>
              </span>
              <button
                className="secondary"
                onClick={() =>
                  action(async () => {
                    await api("/backups/recovery/" + g.id, undefined, "DELETE");
                    await load();
                  })
                }
              >
                {tr("Zugriff beenden")}
              </button>
            </div>
          ))}
        </section>
      )}
    </>
  );
}
