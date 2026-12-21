import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
import { isMobilePresentation } from "./app-routes";

export const dataAreas: Record<string, string> = {
  projects: "Alle Projekte", notes: "Alle Notizen", drive: "Alle Drive-Dateien", drive_sharing: "Eigene Drive-Freigaben verwalten",
  backup: "Verschlüsselte Sicherungen", device_control: "Eigene Servergeräte verwalten",
  vault_sync: "Verschlüsselter Tresor", memory: "Bestätigtes Servergedächtnis lesen",
  memory_sync: "Persönliches Gedächtnis abgleichen", tasks: "Gespräche und Serveraufträge",
  code: "Lumen Code", notifications: "Benachrichtigungen", translate: "Lumen Compose", media: "Lumen Audio Studio",
  artifacts: "Ergebnisdateien", preferences_sync: "Persönliche Einstellungen",
  inbox: "Mailkonten", household: "Haushaltseinträge", services: "Freigegebene Dienstzugänge", photos: "Alle Photos",
  chat: "Chat & Meet",
};
type Access = { areas: string[]; revision: number; revoked: boolean };
type Device = { id: string; name: string; revoked: boolean; kind?: string };
const mobileAreas = new Set(["notes", "memory", "memory_sync", "drive", "drive_sharing", "photos", "vault_sync", "tasks", "artifacts", "projects", "code", "notifications", "translate", "media", "services", "inbox", "household", "backup", "device_control", "chat"]);

export function DeviceData({ device, devices, onChoose, onChanged }: {
  device: Device; devices: Device[]; onChoose: (id: string) => void; onChanged: () => Promise<void>;
}) {
  const [data, setData] = useState<Access | null>(null), [areas, setAreas] = useState<string[]>([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [saved, setSaved] = useState(false), [refresh, setRefresh] = useState(0);
  const [target, setTarget] = useState("");
  const lock = useRef(false);
  const path = "/devices/" + encodeURIComponent(device.id) + "/data-access";
  useEffect(() => {
    let live = true;
    setData(null); setError(""); setSaved(false);
    api<Access>(path).then(r => { if (live) { setData(r); setAreas(r.areas); } })
      .catch(e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [path, refresh]);
  async function save() {
    if (lock.current || !data) return;
    lock.current = true; setBusy(true); setError(""); setSaved(false);
    try {
      const next = await api<Access>(path, { areas, revision: data.revision }, "PUT");
      setData(next); setAreas(next.areas); setSaved(true);
      await onChanged();
    } catch (e: any) { setError(e.message); }
    finally { lock.current = false; setBusy(false); }
  }
  const retired = device.revoked || data?.revoked;
  const targets = devices.filter(d => !d.revoked && d.id !== device.id);
  const dirty = !!data && (areas.length !== data.areas.length || areas.some(a => !data.areas.includes(a)));
  return <section className="dw-connection" aria-label={tr("Serverdaten für dieses Gerät")}>
    <h3>{tr("Serverdaten")}</h3>
    <p>{tr("Daten bleiben in deinem Konto. Wähle ganze Bereiche, die dieses Gerät nutzen und abgleichen darf. Es gelten weiterhin deine Projektrechte.")}</p>
    {isMobilePresentation() && <p className="dw-access-hint">{tr("Freigaben kannst du hier entziehen. Zusätzliche Bereiche bestätigst du in deinem persönlichen Browserkonto.")}</p>}
    <p className="dw-access-hint">{tr(device.kind === "mobile" ? "Mobile übernimmt die Freigaben beim nächsten Abgleich. Lokale Entwürfe bleiben erhalten. Für Server-KI gelten weiterhin die gesonderten Inhaltsfreigaben." : "Am Desktop richtest du den Datenabgleich anschließend unter Einstellungen → Server & Synchronisation ein. Lokale Inhalte werden durch diese Freigabe nicht automatisch hochgeladen. Für Server-KI gelten die gesonderten Notiz- und Gedächtnisfreigaben.")}</p>
    {retired && <>
      <p>{tr("Dieses Gerät ist getrennt. Die frühere Auswahl erteilt ihm keinen Zugriff. Lokale Kopien bleiben auf dem Gerät; Kontodaten kannst du weiteren Geräten bereitstellen.")}</p>
      {targets.length ? <div className="device-retention-actions">
        <label>{tr("Zielgerät")}<select value={target} onChange={e => setTarget(e.target.value)}>
          <option value="">{tr("Gerät auswählen")}</option>
          {targets.map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
        </select></label>
        <button className="secondary" disabled={!targets.some(d => d.id === target)} onClick={() => onChoose(target)}>{tr("Datenfreigaben des Zielgeräts öffnen")}</button>
      </div> : <p>{tr("Kopple zuerst ein neues Gerät. Danach kannst du ihm hier Datenbereiche freigeben.")}</p>}
    </>}
    {data && <fieldset className="device-rights" disabled={busy || !!retired}>
      <legend>{tr(retired ? "Frühere Datenfreigaben" : "Verfügbare Datenbereiche")}</legend>
      {Object.entries(dataAreas).filter(([key]) => device.kind !== "mobile" || mobileAreas.has(key)).map(([key, label]) => <label key={key}>
        <input type="checkbox" checked={areas.includes(key)} disabled={isMobilePresentation() && !data.areas.includes(key)} onChange={e => {
          setAreas(e.target.checked ? [...areas, key] : areas.filter(a => a !== key)); setSaved(false);
        }} />{tr(label)}
      </label>)}
    </fieldset>}
    {!data && !error && <p role="status">{tr("Datenübersicht wird geladen …")}</p>}
    {error && <p role="alert">{error}</p>}
    {saved && <p role="status">{tr(device.kind === "mobile" ? "Datenfreigaben gespeichert. Mobile übernimmt sie beim nächsten Abgleich." : "Datenfreigaben gespeichert. Lokalen Abgleich am Desktop einrichten.")}</p>}
    <div className="device-retention-actions">
      {!retired && <button className="primary" disabled={busy || !dirty} onClick={() => void save()}>{tr("Datenfreigaben speichern")}</button>}
      <button className="secondary" disabled={busy} onClick={() => setRefresh(n => n + 1)}>{tr("Freigaben neu laden")}</button>
    </div>
    <p>{tr("Das Entziehen einer Freigabe löscht keine bereits gespeicherten lokalen Kopien. Gerätesicherungen verwaltest du gesondert unter Sicherungen.")}</p>
  </section>;
}
