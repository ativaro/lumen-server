import { useEffect, useState } from 'react';
import { api } from './api';
import { choose, confirmedLanguage, languageUser, pendingLanguage, preferredLanguage, tr, uiLanguage } from './i18n';

type Preferences = { enabled: boolean; revision: number; profile: { language?: 'de' | 'en'; appearance: string } };

const read = (signal: AbortSignal) => api<Preferences>('/sync-preferences', undefined, undefined, signal);

// One request at a time. A switch during a PUT stays pending until its own revision is confirmed.
export async function accountLanguage(signal: AbortSignal) {
  try {
    let state = await read(signal);
    const saved = state.revision ? state.profile?.language : undefined;
    if (!signal.aborted && saved && !pendingLanguage()) confirmedLanguage(saved);
    const shown = pendingLanguage() || saved;
    if (!signal.aborted && shown && (shown !== preferredLanguage() || shown !== uiLanguage())) await choose(shown, false);
    let retry = true;
    while (!signal.aborted) {
      const language = pendingLanguage();
      if (!language) return;
      try {
        state = await api<Preferences>('/sync-preferences', {...state, profile: {...state.profile, language}}, 'PUT', signal);
        if (signal.aborted || state.profile?.language !== language) return;
        confirmedLanguage(language);
        retry = true;
      } catch (error) {
        if (!retry || (error as {status?: number}).status !== 409) throw error;
        retry = false;
        state = await read(signal);
      }
    }
  } catch {
    if (!signal.aborted && pendingLanguage()) window.dispatchEvent(new Event('lumen-preference-conflict'));
  }
}

export function useAccountPreferences(user?: string) {
  useEffect(() => {
    if (!user) { languageUser(''); return; }
    const controller = new AbortController();
    let busy = false;
    async function refresh() {
      if (busy) return;
      busy = true;
      await accountLanguage(controller.signal);
      busy = false;
    }
    const interval = setInterval(refresh, 60000);
    window.addEventListener('lumen-language-change', refresh);
    return () => {
      controller.abort();
      clearInterval(interval);
      window.removeEventListener('lumen-language-change', refresh);
    };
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
    try {
      const result = await api<Preferences>('/sync-preferences', state, 'PUT');
      setState(result);
      if (!pendingLanguage() && result.profile.language) {
        confirmedLanguage(result.profile.language);
        await choose(result.profile.language, false);
      }
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="panel form-panel">
    <h2>{tr('Server & Synchronisation')}</h2>
    <p>{tr('Sprache für dein Konto, dazu das Design für Lumen Desktop, falls du es nutzt. Geräte-, Sicherheits- und KI-Einstellungen werden dabei nicht abgeglichen.')}</p>
    <p>{tr('Nutzt du Lumen Desktop, wählst du dort unter Server & Synchronisation, welche Daten abgeglichen werden. Die Rechte jedes Geräts stehen unter Geräte.')}</p>
    {state && <fieldset className="sync-preferences-fields" disabled={busy}>
      <label className="check"><input type="checkbox" checked={state.enabled} onChange={e => setState({...state, enabled: e.target.checked})}/>{tr('Persönliche Einstellungen synchronisieren')}</label>
      <label className="settings-row"><span><strong>{tr('Sprache')}</strong></span><select aria-label={tr("Sprache")} value={state.profile.language ?? preferredLanguage()} onChange={e => setState({...state, profile: {...state.profile, language: e.target.value as 'de' | 'en'}})}><option value="de">Deutsch</option><option value="en">English</option></select></label>
      <label className="settings-row"><span><strong>{tr('Desktop-Design')}</strong></span><select aria-label={tr("Desktop-Design")} value={state.profile.appearance} onChange={e => setState({...state, profile: {...state.profile, appearance: e.target.value}})}>{[['glass','Glas'],['graphite','Graphit'],['atelier','Atelier'],['midnight','Mitternacht'],['clear','Hell'],['system','System']].map(([id,title]) => <option key={id} value={id}>{tr(title)}</option>)}</select></label>
      <button onClick={save}>{tr('Speichern')}</button>
    </fieldset>}
    {error && <p role="alert">{error} <button onClick={load}>{tr('Erneut laden')}</button></p>}
  </section>;
}
