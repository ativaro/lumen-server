import { useEffect, useState } from "react";
import { Power } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type Device = {
  id: string;
  name: string;
  revoked: boolean;
  last_seen: string | null;
  capabilities: string[];
  wake_profile?: { relay: string; mac: string; broadcast: string };
};
export function DeviceWake({
  device,
  devices,
  reload,
  recent, onStart, onAction, onError, onBusy,
}: {
  device: Device;
  devices: Device[];
  reload: () => Promise<void>;
  recent?: any;
  onStart?: (request: string) => void;
  onAction?: (action: any) => void;
  onError?: (error: string) => void;
  onBusy?: (busy: boolean) => void;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [receipt, setReceipt] = useState<string | null>(() => {
    try {
      return sessionStorage.getItem("lumen-wake:" + device.id);
    } catch {
      return null;
    }
  });
  const [action, setAction] = useState<any>(recent ?? null);
  useEffect(() => {
    if (recent && !action) setAction(recent);
  }, [recent, action]);
  const relays = devices.filter(
    (d) =>
      d.id !== device.id &&
      !d.revoked &&
      d.capabilities.includes("wake") &&
      d.capabilities.includes("desktop"),
  );
  const relay = relays.find((d) => d.id === device.wake_profile?.relay);
  const online = (d?: Device) =>
    !!d?.last_seen && Date.now() - Date.parse(d.last_seen) < 90000;
  const waiting =
    action && !action.expired && ["pending", "claimed"].includes(action.state);
  useEffect(() => {
    if (!waiting) return;
    let active = true;
    const timer = window.setInterval(
      () =>
        api("/desktop-actions/" + action.id)
          .then((value) => {
            if (active) { setAction(value); onAction?.(value); }
          })
          .catch((e) => {
            if (active) setError(e.message);
          }),
      2500,
    );
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [action?.id, waiting]);
  async function wake() {
    const id = receipt ?? crypto.randomUUID();
    setReceipt(id);
    onStart?.(id);
    onBusy?.(true);
    onError?.("");
    try {
      sessionStorage.setItem("lumen-wake:" + device.id, id);
    } catch {}
    setBusy(true);
    setError("");
    try {
      const value = await api("/devices/" + device.id + "/wake", { request_id: id });
      setAction(value);
      onAction?.(value);
      setReceipt(null);
      try {
        sessionStorage.removeItem("lumen-wake:" + device.id);
      } catch {}
    } catch (e: any) {
      setError(e.message);
      onError?.(e.message);
      if (e.status >= 400 && e.status < 500) {
        setReceipt(null);
        try {
          sessionStorage.removeItem("lumen-wake:" + device.id);
        } catch {}
      }
    } finally {
      setBusy(false);
      onBusy?.(false);
    }
  }
  const returned =
    action &&
    online(device) &&
    device.last_seen &&
    Date.parse(device.last_seen) > Date.parse(action.created);
  return (
    <div className="device-wake">
      {device.wake_profile && (
        <div className="inline-actions">
          <button
            className="secondary"
            disabled={busy || waiting || (!receipt && !online(relay))}
            onClick={wake}
          >
            <Power size={16} aria-hidden="true" />
            {receipt ? tr("Übermittlung erneut prüfen") : tr("Gerät aufwecken")}
          </button>
          <small>
            {relay
              ? tr("Wecksignal über") +
                " " +
                relay.name +
                (online(relay) ? "" : " · Offline")
              : tr("Sendendes Gerät nicht freigegeben")}
          </small>
        </div>
      )}
      <details>
        <summary>{tr("Wake-on-LAN einrichten")}</summary>
        <p>
          {tr(
            "Das Ziel benötigt aktiviertes Wake-on-LAN in Firmware und Betriebssystem. Ein anderes eingeschaltetes Gerät im selben Netzwerk sendet das Signal – auch wenn Lumen Server auf einem VPS läuft.",
          )}
        </p>
        {!relays.length ? (
          <p>
            {tr(
              "Erlaube bei einem anderen Gerät unter Fähigkeiten sowohl Desktop-Übergaben als auch Geräte im lokalen Netzwerk aufwecken.",
            )}
          </p>
        ) : (
          <form
            className="wake-form"
            onSubmit={async (e) => {
              e.preventDefault();
              const fields = Object.fromEntries(new FormData(e.currentTarget));
              setBusy(true);
              setError("");
              try {
                await api("/devices/" + device.id + "/wake", fields, "PUT");
                await reload();
              } catch (e: any) {
                setError(e.message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <label>
              {tr("Sendendes Gerät")}
              <select
                name="relay"
                defaultValue={device.wake_profile?.relay ?? relays[0]?.id}
                required
                disabled={busy || waiting || !!receipt}
              >
                {relays.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}
                    {online(d) ? "" : " · Offline"}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {tr("MAC-Adresse des Zielgeräts")}
              <input
                name="mac"
                defaultValue={device.wake_profile?.mac}
                placeholder="00:11:22:33:44:55"
                pattern="([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}"
                maxLength={17}
                required
                disabled={busy || waiting || !!receipt}
              />
            </label>
            <label>
              {tr("Broadcast-Adresse des Netzwerks")}
              <input
                name="broadcast"
                defaultValue={device.wake_profile?.broadcast}
                placeholder="192.168.1.255"
                required
                maxLength={15}
                disabled={busy || waiting || !!receipt}
              />
            </label>
            <p className="muted">
              {tr(
                "Die Broadcast-Adresse muss zu einem direkt verbundenen Netzwerk des sendenden Geräts gehören. Nur das feste Weckpaket wird gesendet.",
              )}
            </p>
            <div className="inline-actions">
              <button
                className="primary"
                disabled={busy || waiting || !!receipt}
              >
                {tr("Speichern")}
              </button>
              {device.wake_profile && (
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setError("");
                    try {
                      await api(
                        "/devices/" + device.id + "/wake",
                        {},
                        "DELETE",
                      );
                      await reload();
                    } catch (e: any) {
                      setError(e.message);
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  {tr("Wake-on-LAN entfernen")}
                </button>
              )}
            </div>
          </form>
        )}
      </details>
      {action && !onStart && (
        <p role="status">
          {returned
            ? tr("Gerät wieder verbunden")
            : action.expired
              ? tr(
                  "Weckversuch nicht bestätigt. Keine automatische Wiederholung.",
                )
              : action.state === "completed"
                ? Date.now() - Date.parse(action.created) > 300000
                  ? tr(
                      "Keine Rückmeldung. Das Wecksignal wurde gesendet; Netzwerk und Zielgerät prüfen.",
                    )
                  : tr("Wecksignal gesendet. Auf Verbindung des Geräts warten.")
                : action.state === "failed"
                  ? tr(
                      "Wecksignal konnte nicht gesendet werden. Netzwerk und sendendes Gerät prüfen.",
                    )
                  : tr("Sendendes Gerät verarbeitet die Weckanfrage …")}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
