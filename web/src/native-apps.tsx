import { tr, locale } from "./i18n";
import { useEffect, useState } from "react";
import { Monitor } from "lucide-react";
import { api } from "./api";
import { PageTitle, Empty } from "./ui";

export function NativeSystem() {
  const [devices, setDevices] = useState<any[]>([]),
    [device, setDevice] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [snapshot, setSnapshot] = useState<any>(null);
  useEffect(() => {
    let active = true;
    api<any[]>("/devices")
      .then((rows) => {
        if (active) {
          const allowed = rows.filter(
            (d) => !d.revoked && d.capabilities?.includes("desktop"),
          );
          setDevices(allowed);
          setDevice(allowed[0]?.id || "");
        }
      })
      .catch((e) => {
        if (active) setMessage(e.message);
      });
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => {
    setSnapshot(null);
  }, [device]);
  useEffect(() => {
    if (
      !snapshot ||
      snapshot.expired ||
      !["pending", "claimed"].includes(snapshot.state)
    )
      return;
    let active = true;
    const timer = window.setInterval(() => {
      api("/desktop-actions/" + snapshot.id)
        .then((value) => {
          if (active) setSnapshot(value);
        })
        .catch((error) => {
          if (active) setMessage(error.message);
        });
    }, 1500);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [snapshot?.id, snapshot?.state, snapshot?.expired]);
  return (
    <>
      <PageTitle
        eyebrow={tr("DEIN DESKTOP BLEIBT IN DEINER HAND")}
        title={"Lumen " + tr("System")}
      />
      <section className="panel form-panel">
        <h2>{tr("System, Sound und Arbeitsmodi")}</h2>
        <p>
          {tr(
            "Öffne Lumen System auf einem verbundenen Desktop. Die dortigen Einstellungen wirken auf das gewählte Gerät.",
          )}
        </p>
        <p>
          {tr(
            "Der App-Start wird am Desktop bestätigt. Systemabfragen sind standardmäßig aktiv und jederzeit abschaltbar; sie sehen oder steuern deinen Bildschirm nicht.",
          )}
        </p>
        {devices.length ? (
          <div className="inline-actions">
            <label>
              Desktop
              <select
                disabled={busy}
                value={device}
                onChange={(e) => setDevice(e.target.value)}
              >
                {devices.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                    {!d.last_seen ||
                    Date.now() - Date.parse(d.last_seen) > 90000
                      ? " · Offline"
                      : ""}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="primary"
              disabled={
                busy ||
                !device ||
                !devices
                  .find((d) => d.id === device)
                  ?.capabilities.includes("system_read") ||
                !devices.find((d) => d.id === device)?.inventory
                  ?.status_access
              }
              title={tr(
                "Systemabfragen müssen in der Serververbindung eingeschaltet sein.",
              )}
              onClick={async () => {
                setBusy(true);
                setMessage("");
                try {
                  setSnapshot(
                    await api("/devices/" + device + "/launch", {
                      app: "system_snapshot",
                    }),
                  );
                } catch (e: any) {
                  setMessage(e.message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              {tr("Systemstatus anfragen")}
            </button>
            <button
              className="secondary"
              disabled={busy || !device}
              onClick={async () => {
                setBusy(true);
                setMessage("");
                try {
                  await api("/devices/" + device + "/launch", { app: "system" });
                  setMessage(
                    tr(
                      "Anfrage gesendet. Bestätige den App-Start auf deinem Desktop. Die Anfrage gilt fünf Minuten.",
                    ),
                  );
                } catch (e: any) {
                  setMessage(e.message);
                } finally {
                  setBusy(false);
                }
              }}
            >
              {tr("Auf Desktop öffnen")}
            </button>
          </div>
        ) : (
          <Empty
            icon={Monitor}
            title={tr("Kein Desktop freigegeben")}
            text={tr(
              "Kopple zuerst ein Gerät unter Geräte und erlaube Desktop-Übergaben.",
            )}
          />
        )}
        {message && <p role="status">{message}</p>}
        {snapshot && (
          <section className="device-snapshot" aria-live="polite">
            <h2>{tr("Momentaufnahme vom Desktop")}</h2>
            {snapshot.result && snapshot.state === "completed" ? (
              <>
                <p>
                  {tr("Gemessen:")}{" "}
                  {new Date(snapshot.result.measured).toLocaleString(locale())}
                </p>
                <dl className="snapshot-metrics">
                  <div>
                    <dt>CPU</dt>
                    <dd>
                      {snapshot.result.cpu === null
                        ? "—"
                        : snapshot.result.cpu + " %"}
                    </dd>
                  </div>
                  <div>
                    <dt>RAM</dt>
                    <dd>
                      {gib(snapshot.result.memory_used)} /{" "}
                      {gib(snapshot.result.memory_total)}
                    </dd>
                  </div>
                  <div>
                    <dt>{tr("Laufwerk")}</dt>
                    <dd>
                      {gib(snapshot.result.disk_used)} /{" "}
                      {gib(snapshot.result.disk_total)}
                    </dd>
                  </div>
                  <div>
                    <dt>{tr("Netzwerk")}</dt>
                    <dd>
                      ↓ {rate(snapshot.result.receive)} · ↑{" "}
                      {rate(snapshot.result.send)}
                    </dd>
                  </div>
                </dl>
                <small>
                  {tr(
                    "Einmalig freigegebene Messwerte. Keine laufende Überwachung.",
                  )}
                </small>
              </>
            ) : (
              <p role="status">
                {tr(
                  snapshot.expired
                    ? "Die Anfrage ist abgelaufen."
                    : snapshot.state === "declined"
                      ? "Anfrage abgelehnt."
                      : snapshot.state === "failed"
                        ? "Der Desktop konnte den Status nicht teilen."
                        : "Bestätige die Statusvorschau auf deinem Desktop. Die Anfrage gilt fünf Minuten.",
                )}
              </p>
            )}
          </section>
        )}
      </section>
    </>
  );
}

export function gib(value: number | null) {
  return value == null ? "—" : (value / 1024 ** 3).toFixed(1) + " GiB";
}
function rate(value: number | null) {
  return value == null ? "—" : (value / 1024).toFixed(1) + " KiB/s";
}
