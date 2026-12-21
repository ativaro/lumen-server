import { useEffect, useState } from 'react';
import { api } from './api';
import { choose, tr } from './i18n';

type Preferences = { enabled: boolean; revision: number; profile: { language: 'de' | 'en'; appearance: string } };

export function useAccountPreferences(user?: string) {
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    let busy = false;
    // The server writes to the person too (Lumen's answers, mail subjects, the phone), so it keeps the language even
    // while nothing is synchronised between the devices: the one chosen last.
    const keep = (state: Preferences, language: string) =>
      api('/sync-preferences', { ...state, profile: { ...state.profile, language } }, 'PUT', controller.signal);
    async function refresh(opened = false) {
      if (busy) return;
      try {
        const state = await api<Preferences>('/sync-preferences', undefined, undefined, controller.signal);
        if (controller.signal.aborted) return;
        if (state.enabled) { choose(state.profile.language, false); return; }
        const mine = opened ? localStorage.getItem('lumen-language') : null;
        if (mine && mine !== state.profile.language) await keep(state, mine);
      } catch { /* Offline: retain the browser's last choice. */ }
    }
    async function changed(event: Event) {
      busy = true;
      try {
        const state = await api<Preferences>('/sync-preferences', undefined, undefined, controller.signal);
        await keep(state, (event as CustomEvent).detail);
      } catch {
        if (!controller.signal.aborted) window.dispatchEvent(new Event('lumen-preference-conflict'));
      } finally { busy = false; }
    }
    // The server names times to her ("Offen bis …", the clock of a run, quiet hours) in the zone of her notification
    // settings, UTC until she has saved them. The form shows the zone of her browser at that point; so does this, once.
    async function keepZone() {
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const row = await api<{ revision: number }>('/notifications/delivery', undefined, undefined, controller.signal);
      if (zone && row.revision === 0) {
        await api('/notifications/delivery', { ...row, timezone: zone }, 'PUT', controller.signal);
        window.dispatchEvent(new Event('lumen-delivery')); // The form of the settings, if open, takes the new revision.
      }
    }
    void keepZone().catch(() => {}); // Refused or offline: the form still offers it.
    void refresh(true);
    const interval = setInterval(() => void refresh(), 60000);
    window.addEventListener('lumen-language-change', changed);
    return () => { controller.abort(); clearInterval(interval); window.removeEventListener('lumen-language-change', changed); };
  }, [user]);
}

export function SyncedPreferences() {
  const [state, setState] = useState<Preferences>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = () => api<Preferences>('/sync-preferences').then(setState).catch(e => setError(e.message));
  useEffect(() => { void load(); }, []);
  useEffect(() => {
    const conflict = () => setError(tr('Einstellungen wurden inzwischen geändert. Bitte erneut laden.'));
    window.addEventListener('lumen-preference-conflict', conflict);
    return () => window.removeEventListener('lumen-preference-conflict', conflict);
  }, []);
  async function save() {
    if (!state) return;
    setBusy(true); setError('');
    try { const result = await api<Preferences>('/sync-preferences', state, 'PUT'); setState(result); if (result.enabled) choose(result.profile.language, false); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="panel form-panel">
    <h2>{tr('Server & Synchronisation')}</h2>
    <p>{tr('Sprache und Desktop-Design für dein Konto. Geräte-, Sicherheits- und KI-Einstellungen bleiben lokal.')}</p>
    <p>{tr('Datenbereiche steuerst du am Desktop unter Server & Synchronisation; Geräteberechtigungen unter Geräte.')}</p>
    {state && <fieldset className="sync-preferences-fields" disabled={busy}>
      <label className="check"><input type="checkbox" checked={state.enabled} onChange={e => setState({...state, enabled: e.target.checked})}/>{tr('Persönliche Einstellungen synchronisieren')}</label>
      <label className="settings-row"><span><strong>{tr('Sprache')}</strong></span><select aria-label={tr("Sprache")} value={state.profile.language} onChange={e => setState({...state, profile: {...state.profile, language: e.target.value as 'de' | 'en'}})}><option value="de">Deutsch</option><option value="en">English</option></select></label>
      <label className="settings-row"><span><strong>{tr('Desktop-Design')}</strong></span><select aria-label={tr("Desktop-Design")} value={state.profile.appearance} onChange={e => setState({...state, profile: {...state.profile, appearance: e.target.value}})}>{[['glass','Glas'],['graphite','Graphit'],['atelier','Atelier'],['midnight','Mitternacht'],['clear','Hell'],['system','System']].map(([id,title]) => <option key={id} value={id}>{tr(title)}</option>)}</select></label>
      <button onClick={save}>{tr('Speichern')}</button>
    </fieldset>}
    {error && <p role="alert">{error} <button onClick={load}>{tr('Erneut laden')}</button></p>}
  </section>;
}
