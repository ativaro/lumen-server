import { useState } from "react";
import { Smartphone, LogOut } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";

export function mobileSessionStatus(active?: boolean) {
  return active === false ? "Sitzung abgelaufen" : "Verbunden";
}

export function MobileDeviceDetails({ device, onChanged }: {
  device: { id: string; created: string; expires?: string; session_active?: boolean; revoked: boolean };
  onChanged: () => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const date = (value?: string) => value ? new Date(value).toLocaleString(locale(), { dateStyle: "medium", timeStyle: "short" }) : "—";
  async function disconnect() {
    setBusy(true); setError("");
    try {
      await api("/auth/mobile/sessions/" + device.id, undefined, "DELETE");
      await onChanged();
    } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <>
    <div className="dw-device-hero"><div className="dw-device-icon"><Smartphone size={46} strokeWidth={1.3}/></div><div>
      <h2>Lumen Mobile</h2><span className="dw-status">{tr(device.revoked ? "Getrennt · verwaist" : mobileSessionStatus(device.session_active))}</span>
      <p>{tr("Mobiler Zugang zu deinem Lumen-Konto")}</p>
    </div></div>
    <div className="dw-connection">
      <h3>{tr("Deine mobile Verbindung")}</h3>
      <p className="muted">{tr("Diese Anmeldung ermöglicht den Zugriff auf deine Serverdaten in Lumen Mobile. Ob das Gerät gerade online ist, wird nicht erfasst.")}</p>
      <div className="dw-info-line"><span>{tr("Angemeldet seit")}</span><strong>{date(device.created)}</strong></div>
      {device.expires && <div className="dw-info-line"><span>{tr("Sitzung gültig bis")}</span><strong>{date(device.expires)}</strong></div>}
      <p className="muted">{tr("Nutze Verbindung wiederherstellen, um dieses Gerät mit denselben Freigaben neu anzumelden. Das Telefonmodell wird nicht erfasst.")}</p>
      {error && <p role="alert">{error}</p>}
      {device.revoked ? <p>{tr("Dieses Gerät hat keinen weiteren Zugriff. Seine lokalen Daten und deine Kontodaten bleiben erhalten.")}</p> : confirming ? <div className="dw-offline" role="region" aria-label={tr("Mobile Verbindung trennen")}>
        <h3>{tr("Mobile Verbindung trennen?")}</h3>
        <p>{tr("Diese Anmeldung verliert den Zugriff auf den Server. Deine Daten auf dem Server und bereits auf dem Gerät gespeicherte Daten werden nicht gelöscht. Zum erneuten Verbinden ist eine neue Anmeldung nötig.")}</p>
        <div className="inline-actions"><button className="secondary" disabled={busy} onClick={() => setConfirming(false)}>{tr("Abbrechen")}</button><button className="primary" disabled={busy} onClick={() => void disconnect()}>{tr(busy ? "Wird getrennt …" : "Jetzt trennen")}</button></div>
      </div> : <button className="secondary" onClick={() => setConfirming(true)}><LogOut size={18}/>{tr("Verbindung trennen")}</button>}
    </div>
  </>;
}
