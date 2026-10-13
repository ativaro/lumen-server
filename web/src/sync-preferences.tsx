import { useEffect, useState } from 'react';
import { api } from './api';
import { choose, tr } from './i18n';

type Preferences = { enabled: boolean; revision: number; profile: { language: 'de' | 'en'; appearance: string } };

export function useAccountPreferences(user?: string) {
  useEffect(() => {
    if (!user) return;
    const controller = new AbortController();
    let busy = false;
    async function refresh() {
      if (busy) return;
      try {
        const state = await api<Preferences>('/sync-preferences', undefined, undefined, controller.signal);
        if (state.enabled && !controller.signal.aborted) choose(state.profile.language, false);
      } catch { /* Offline: retain the browser's last choice. */ }
    }
    async function changed(event: Event) {
      busy = true;
      try {
        const state = await api<Preferences>('/sync-preferences', undefined, undefined, controller.signal);
        if (state.enabled) await api('/sync-preferences', { ...state, profile: { ...state.profile, language: (event as CustomEvent).detail } }, 'PUT', controller.signal);
      } catch {
        if (!controller.signal.aborted) window.dispatchEvent(new Event('lumen-preference-conflict'));
      } finally { busy = false; }
    }
    void refresh();
    const interval = setInterval(refresh, 60000);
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
