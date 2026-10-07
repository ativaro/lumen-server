import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { Monitor } from "lucide-react";
import { api } from "./api";
export function DesktopSend({ fileId }: { fileId: string }) {
  const [devices, setDevices] = useState<{ id: string; name: string }[]>([]),
    [device, setDevice] = useState(""),
    [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    api<any[]>("/devices")
      .then((rows) => {
        if (active) {
          const allowed = rows.filter(
            (d) =>
              !d.revoked &&
              d.capabilities?.includes("desktop") &&
              d.capabilities?.includes("artifacts"),
          );
          setDevices(allowed);
          setDevice(allowed[0]?.id ?? "");
        }
      })
      .catch((e) => {
        if (active) setMessage(e.message);
      });
    return () => {
      active = false;
    };
  }, [fileId]);
  return (
    <div className="desktop-send">
      {devices.length > 0 && (
        <div className="inline-actions">
          <select
            aria-label={tr("Zielgerät")}
            value={device}
            onChange={(e) => setDevice(e.target.value)}
          >
            {devices.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
          <button
            disabled={!device || busy}
            onClick={async () => {
              setBusy(true);
              try {
                await api("/devices/" + device + "/open-artifact", {
                  file_id: fileId,
                });
                setMessage(
                  tr(
                    "Anfrage gesendet. Bestätige das Öffnen auf deinem Desktop. Die Anfrage gilt fünf Minuten.",
                  ),
                );
              } catch (e) {
                setMessage((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            <Monitor size={16} />
            {tr("Auf Desktop öffnen")}
          </button>
        </div>
      )}
      {message && (
        <p role="status" className="muted">
          {message}
        </p>
      )}
    </div>
  );
}
