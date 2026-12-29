import { useRef, useState, useEffect } from 'react';
import { RefreshCw, Trash2 } from 'lucide-react';
import { api } from './api';
import { tr } from './i18n';

export function DeviceConnectionActions({ device, onReconnect, onChanged }: {
  device: { id: string; name: string; kind?: string; revoked: boolean }; onReconnect: () => void; onChanged: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const dialog = useRef<HTMLDialogElement>(null), trigger = useRef<HTMLButtonElement>(null);
  const lock = useRef(false);
  useEffect(() => { if (open) dialog.current?.showModal(); }, [open]);
  function close() { if (!lock.current) { setOpen(false); trigger.current?.focus(); } }
  return <>
    <div className="dw-connection-actions">
      <button className="secondary" onClick={onReconnect}><RefreshCw size={17}/>{tr('Verbindung wiederherstellen')}</button>
      <button className="dw-text" ref={trigger} onClick={() => setOpen(true)}><Trash2 size={17}/>{tr('Gerät entfernen')}</button>
    </div>
    {open && <dialog ref={dialog} className="dw-dialog" aria-labelledby="remove-device-title" onCancel={e => { e.preventDefault(); close(); }}>
      <h2 id="remove-device-title">{tr('Gerät entfernen')} · {device.name}</h2>
      <p>{tr('Der Eintrag verschwindet aus deiner Geräteliste. Die bisherige Verbindung und ihre Anmeldungen verlieren sofort den Zugriff.')}</p>
      <p>{tr('Deine Dateien, Notizen, Projekte und Gerätesicherungen bleiben erhalten. Vorhandene Sicherungen findest du weiterhin unter Sicherungen.')}</p>
      {/* Lumen Desktop drops what it kept of the chat once its connection ends; a disconnected one has done so. */}
      {device.kind !== 'mobile' && !device.revoked && <p>{tr('Noch nicht gesendete Chat-Nachrichten und Chat-Entwürfe auf diesem Gerät gehen dabei verloren.')}</p>}
      <p className="muted">{tr('Möchtest du dieses Gerät weiterverwenden? Wähle stattdessen Verbindung wiederherstellen.')}</p>
      {error && <p role="alert">{error}</p>}
      <div className="inline-actions">
        <button className="secondary" autoFocus disabled={busy} onClick={close}>{tr('Abbrechen')}</button>
        <button className="primary" disabled={busy} onClick={async () => {
          if (lock.current) return;
          lock.current = true; setBusy(true); setError('');
          try { await api('/devices/' + device.id + '?remove=true', undefined, 'DELETE'); await onChanged(); setOpen(false); }
          catch (e: any) { setError(e.message); }
          finally { lock.current = false; setBusy(false); }
        }}>{tr(busy ? 'Wird entfernt …' : 'Entfernen und Daten behalten')}</button>
      </div>
    </dialog>}
  </>;
}
