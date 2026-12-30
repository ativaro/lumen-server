import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { api } from "./api";
import { tr, storageName } from "./i18n";
import { NO_BUDGET, type Storage, type Target } from "./storage";

type Location = { endpoint: string; bucket: string; prefix: string; region: string; root: string };

export function StorageEditor({ target, storage, close, changed }: {
  target: Target; storage: Storage; close: () => void; changed: () => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [location, setLocation] = useState<Location | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [saved, setSaved] = useState(false), [rotate, setRotate] = useState(false);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement;
    dialog.current?.showModal();
    let active = true;
    void api<Location>("/storage/targets/" + target.id).then(value => { if (active) setLocation(value); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; previous?.focus(); };
  }, [target.id]);
  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget, data = new FormData(form);
    setBusy(true); setError("");
    try {
      if (!saved) {
        await api("/storage/targets/" + target.id, {
          name: data.get("name"), budget_bytes: data.get("budget") ? Math.round(Number(data.get("budget")) * 1024 ** 3) : NO_BUDGET,
          reserve_bytes: target.kind === "s3" ? target.reserve_bytes : Math.round(Number(data.get("reserve")) * 1024 ** 3),
          reserve_percent: target.kind === "s3" ? target.reserve_percent : Number(data.get("percent")),
          encryption_enabled: data.has("encryption"),
          ...(rotate ? { credentials: { access_key: data.get("access_key"), secret_key: data.get("secret_key") } } : {}),
        }, "PUT");
        form.reset(); setRotate(false); setSaved(true);
      }
      await changed(); close();
    } catch (e) { setError(e instanceof Error ? e.message : tr("Speichern fehlgeschlagen.")); }
    finally { setBusy(false); }
  }
  const field = (name: string, label: string, value: number, min: number, max: number, step: string) =>
    <label>{tr(label)}<input name={name} type="number" required defaultValue={value} min={min} max={max} step={step} /></label>;
  return <dialog ref={dialog} className="storage-wizard storage-editor" aria-labelledby="storage-editor-title" onCancel={e => { e.preventDefault(); if (!busy) close(); }}>
    <header><div><small>{storageName(target.name)}</small><h2 id="storage-editor-title">{tr("Lumen Speicher bearbeiten")}</h2></div><button type="button" className="secondary" aria-label={tr("Schließen")} onClick={close} disabled={busy}><X size={20}/></button></header>
    <form onSubmit={save}>
      <div className="storage-wizard-body">
        {saved ? <p role="status">{tr("Einstellungen gespeichert. Die Übersicht konnte noch nicht neu geladen werden.")}</p> : <fieldset disabled={busy}>
          <label>{tr("Name in Lumen")}<input name="name" required maxLength={80} defaultValue={target.name} autoFocus /></label>
          <section className="storage-review"><h3>{tr("Speicherverbindung")}</h3>
            {!location ? <p>{tr("Verbindungsdetails werden geladen …")}</p> : <dl className="storage-location">
              {target.kind === "s3" ? <>{[["S3-Adresse", location.endpoint], ["Bucket", location.bucket], ["Präfix (optional)", location.prefix || "—"], ["Region", location.region]].map(([label, value]) => <div key={label}><dt>{tr(label)}</dt><dd>{value}</dd></div>)}</> : <div><dt>{tr("Am Server verfügbar")}</dt><dd>{storage.roots.find(r => r.id === location.root)?.name || location.root || target.name}</dd></div>}
            </dl>}
            {target.held && <p>{tr("Die Dateien dieses Speicherorts liegen seit dem Zurückholen auf diesem Server.")}</p>}
            <p className="muted">{tr("Die Ablage bleibt fest mit vorhandenen Daten verbunden. Für einen anderen Speicherort richte ein neues Ziel ein; Umbenennen verschiebt keine Dateien.")}</p>
          </section>
          <h3>{tr("Speichergrenzen")}</h3>
          <label>{tr("Speicherbudget in GiB")}<input name="budget" type="number" defaultValue={target.budget_bytes < NO_BUDGET ? target.budget_bytes / 1024 ** 3 : ""} min={0.001} max={8388607} step="any" /></label>
          <p className="muted">{tr(target.kind === "s3" ? "Leer heißt kein Budget: Lumen begrenzt die Belegung dort dann nicht." : "Leer heißt kein Budget: Dann zählt nur der freie Platz.")}</p>
          {target.kind !== "s3" && <div className="storage-two-fields">{field("reserve", "Mindestens frei halten in GiB", target.reserve_bytes / 1024 ** 3, 0, 8388607, "any")}{field("percent", "Mindestens frei halten in Prozent", target.reserve_percent, 0, 90, "1")}</div>}
          {target.kind !== "s3" && <p className="muted">{tr("10 GiB und 10 % sind die Vorgabe: Dann bleibt ein Zehntel des Datenträgers frei, mindestens 2 und höchstens 10 GiB. Bei anderen Werten gilt der größere der beiden.")}</p>}
          <p className="muted">{tr("Das Budget begrenzt neue Schreibvorgänge. Vorhandene Daten werden auch bei einem kleineren Budget nicht gelöscht.")}</p>
          <label className="storage-check"><input name="encryption" type="checkbox" defaultChecked={target.encryption_enabled}/><span>{tr("Zusätzliche Dateiverschlüsselung")}</span></label>
          <p className="muted">{tr("Standardmäßig aus. Gilt für neue Dateien auf diesem Ziel. Bereits verschlüsselte Dateien bleiben geschützt. Tresore und Restic-Backups behalten ihre eigene Verschlüsselung.")}</p>
          {target.kind === "s3" && !target.held && <><label className="storage-check"><input type="checkbox" checked={rotate} onChange={e => setRotate(e.target.checked)}/><span>{tr("Zugangsschlüssel erneuern")}</span></label>
            {rotate && <><p>{tr("Beide neuen Schlüssel werden vor dem Speichern geprüft. Ohne Änderung bleiben die gespeicherten Schlüssel erhalten.")}</p><div className="storage-two-fields">
              <label>{tr("Zugriffsschlüssel")}<input name="access_key" type="password" autoComplete="new-password" required maxLength={256}/></label>
              <label>{tr("Geheimer Schlüssel")}<input name="secret_key" type="password" autoComplete="new-password" required maxLength={512}/></label>
            </div></>}
          </>}
          <p className="muted">{tr("Die Verwendung für Drive, Photos, Tresore und Backups änderst du unter „Zuordnung ändern“ in der Speicherübersicht.")}</p>
        </fieldset>}
        {error && <p role="alert" className="storage-error">{error}</p>}
      </div>
      <footer><small>{tr("Bestehende Daten bleiben erhalten.")}</small><div><button type="button" className="secondary" onClick={close} disabled={busy}>{tr("Schließen")}</button><button className="primary" disabled={busy}>{tr(busy ? "Wird gespeichert …" : saved ? "Übersicht neu laden" : rotate ? "Prüfen und speichern" : "Speichern")}</button></div></footer>
    </form>
  </dialog>;
}
