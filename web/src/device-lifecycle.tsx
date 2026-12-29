import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { deviceRights } from "./device-rights";

type Overview = {
  id: string; name: string; revoked: boolean; capabilities: string[];
  backup: { state: string; kind: string; bytes: number | null; objects: number | null; active_recoveries: number };
};
const states: Record<string, string> = {
  undecided: "Datenentscheidung offen", retain: "Sicherungen werden behalten",
  deleting: "Löschung ausstehend", deleted: "Gerätesicherungen gelöscht",
  operator_required: "Löschauftrag offen: Betreiberbereinigung erforderlich",
};

export function DeviceLifecycle({ device, revoked, onChanged }: {
  device: string; revoked: boolean; onChanged: () => Promise<void>;
}) {
  const [data, setData] = useState<Overview | null>(null);
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [name, setName] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const lock = useRef(false);
  const path = "/devices/" + encodeURIComponent(device);
  useEffect(() => {
    if (!revoked && !open) return;
    let live = true;
    const poll = () => api<Overview>(path + "/disconnection").then(r => {
      if (live) { setData(r); setError(""); }
    }).catch(e => { if (live) { setData(null); setError(e.message); } });
    void poll();
    const timer = setInterval(poll, 10000);
    return () => { live = false; clearInterval(timer); };
  }, [path, revoked, open]);
  useEffect(() => { if (open) dialog.current?.showModal(); }, [open]);
  function close() { if (!lock.current) { setOpen(false); trigger.current?.focus(); } }
  async function change(decision?: "retain" | "delete") {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    try {
      if (decision) await api(path + "/backup-disposition", { decision, confirm_name: name });
      else await api(path, undefined, "DELETE");
      setData(await api<Overview>(path + "/disconnection"));
      await onChanged();
      setOpen(false); setName("");
    } catch (e: any) { setError(e.message); }
    finally { lock.current = false; setBusy(false); }
  }
  const retained = tr("Lokale Dateien und der lokale Tresor bleiben erhalten. Notizen, Gedächtnis, Projekte, Drive-Dateien und Tresore auf dem Server bleiben im Konto oder Projekt.");
  const recoverable = data && ["undecided", "retain"].includes(data.backup.state);
  return <>
    {!revoked && <button ref={trigger} className="secondary" onClick={() => setOpen(true)}>{tr("Verbindung trennen")}</button>}
    {revoked && <section className="panel device-retention" aria-label={tr("Daten des getrennten Geräts")}>
      <h3>{tr("Getrennt / verwaist")}</h3>
      <p>{tr("Dieses Gerät hat keinen Serverzugriff mehr. Kontodaten bleiben erhalten und können anderen Geräten freigegeben werden. Über die Gerätesicherungen entscheidest du gesondert.")}</p>
      <p>{retained}</p>
      {data ? <>
        <strong role="status">{tr(states[data.backup.state] ?? "Datenentscheidung offen")}</strong>
        <p>{data.backup.objects === null ? tr("Bestand am älteren REST-Ziel: Größe nicht erfasst.")
          : `${data.backup.objects} ${tr("Sicherungsobjekte")} · ${(Number(data.backup.bytes) / 1024 ** 2).toLocaleString(locale(), {maximumFractionDigits: 1})} MiB`}</p>
        {data.backup.state === "deleting" && <p>{tr("Die Löschung ist erst abgeschlossen, wenn der Speicher sie bestätigt. Bei einem Ausfall bleibt der Auftrag offen.")}</p>}
        {data.backup.state === "operator_required" && <p>{tr("Das ältere REST-Ziel ist gegen Löschen geschützt. Die Daten sind noch vorhanden; der Betreiber muss den bestätigten Auftrag am Speicher ausführen.")}</p>}
        {recoverable && <>
          <div className="device-retention-actions">
            <button className="secondary" disabled={busy || data.backup.state === "retain"} onClick={() => void change("retain")}>{tr("Sicherungen behalten")}</button>
            <a className="button secondary" href={"?app=backups&source=" + encodeURIComponent(device)}>{tr("Auf anderem Gerät wiederherstellen")}</a>
          </div>
          <details>
            <summary>{tr("Sicherungen endgültig löschen")}</summary>
            <p>{tr("Alle Sicherungsstände dieses Geräts werden zur Löschung bestimmt. Das kann nicht zurückgenommen werden. Kontodaten und Sicherungen anderer Geräte bleiben erhalten.")}</p>
            {data.backup.kind === "rest" && <p>{tr("Für dieses REST-Ziel wird ein Auftrag zur Betreiberbereinigung erfasst. Die Daten werden dadurch noch nicht gelöscht.")}</p>}
            {!!data.backup.active_recoveries && <p role="status">{tr("Zuerst aktive Wiederherstellungsfreigaben unter Sicherungen beenden.")}</p>}
            <label>{tr("Gerätenamen zur Bestätigung eingeben")}: <strong>{data.name}</strong>
              <input value={name} autoComplete="off" disabled={busy} onChange={e => setName(e.target.value)} /></label>
            <button className="secondary" disabled={busy || name !== data.name || !!data.backup.active_recoveries} onClick={() => void change("delete")}>{tr("Löschung verbindlich anfordern")}</button>
          </details>
        </>}
      </> : !error && <p role="status">{tr("Datenübersicht wird geladen …")}</p>}
      {error && <p role="alert">{error}</p>}
    </section>}
    {open && <dialog className="dw-dialog" ref={dialog} aria-labelledby="disconnect-title" onCancel={e => { e.preventDefault(); close(); }}>
      <h2 id="disconnect-title">{tr("Verbindung trennen")}{data ? ` · ${data.name}` : ""}</h2>
      <h3>{tr("Das fällt für diesen Desktop weg")}</h3>
      {data ? <ul>{data.capabilities.map(c => <li key={c}>{tr(deviceRights[c] ?? c)}</li>)}</ul> : !error && <p role="status">{tr("Datenübersicht wird geladen …")}</p>}
      <p>{tr("Der Desktop kann diese Serverfunktionen nicht mehr nutzen. Bereits gestartete Serveraufträge und serverseitige Automationen laufen weiter; prüfe sie bei Bedarf gesondert.")}</p>
      <p>{tr("Noch nicht gesendete Chat-Nachrichten und Chat-Entwürfe auf diesem Gerät gehen dabei verloren.")}</p>
      <h3>{tr("Das bleibt erhalten")}</h3><p>{retained}</p>
      <p>{tr("Vorhandene Sicherungen bleiben auf dem Server. Das Gerät bleibt als verwaist sichtbar. Über Behalten, Wiederherstellen oder Löschen entscheidest du danach.")}</p>
      {error && <p role="alert">{error}</p>}
      <div className="device-retention-actions">
        <button className="secondary" autoFocus disabled={busy} onClick={close}>{tr("Abbrechen")}</button>
        <button className="primary" disabled={busy || !data} onClick={() => void change()}>{tr("Trennen und Daten behalten")}</button>
      </div>
    </dialog>}
  </>;
}
