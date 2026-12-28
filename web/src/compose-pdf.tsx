import { accountFetch } from "./account-request.ts";
import { Suspense, useEffect, useRef, useState } from 'react';
import { Download, FileText, LoaderCircle, Upload, X } from 'lucide-react';
import { api, csrf, states, type Task } from './api';
import { locale, tr } from './i18n';
import { Empty, later } from './ui';
import { ProviderNote } from './conversations';

const PdfReader = later(() => import('./pdf-reader'));
type PdfTask = Task & { original_url: string; result_url: string | null; layout: { reduced: { scale: number }[]; pages?: number } | null };
const active = (job: PdfTask | null) => Boolean(job && !['completed', 'failed', 'cancelled', 'interrupted'].includes(job.state));

export function ComposePdf({ canCreate, mode, language, style, setLanguage, setStyle, onDirty }: {
  canCreate: boolean; mode: string; language: string; style: string;
  setLanguage: (value: string) => void; setStyle: (value: string) => void; onDirty: (value: boolean) => void;
}) {
  const [file, setFile] = useState<File | null>(null), [job, setJob] = useState<PdfTask | null>(null),
    [history, setHistory] = useState<PdfTask[]>([]), [busy, setBusy] = useState(false),
    [error, setError] = useState(''), [blocked, setBlocked] = useState(false), [uncertain, setUncertain] = useState(false);
  const alive = useRef(true), attempt = useRef<{ file: File; mode: string; language: string; style: string; key: string } | null>(null);
  const fail = (e: any) => {
    setError(e.message);
    if ([401, 403].includes(e.status)) { setBlocked(true); setJob(null); setHistory([]); }
  };
  useEffect(() => { onDirty(Boolean(file)); }, [file, onDirty]);
  useEffect(() => { if (job) setHistory(rows => rows.some(row => row.id === job.id) ? rows.map(row => row.id === job.id ? job : row) : [job, ...rows].slice(0, 20)); }, [job]);
  useEffect(() => {
    alive.current = true;
    api<PdfTask[]>('/translate/pdf').then(rows => { if (alive.current) {
      setHistory(current => [...current, ...rows.filter(row => !current.some(saved => saved.id === row.id))].slice(0, 20));
      setJob(current => current ?? rows[0] ?? null);
    } }).catch(e => alive.current && fail(e));
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    if (!active(job) || blocked) return;
    const controller = new AbortController();
    const timer = setInterval(() => api<PdfTask>('/translate/pdf/' + job!.id, undefined, undefined, controller.signal)
      .then(value => { if (alive.current && !controller.signal.aborted) setJob(value); })
      .catch(e => { if (alive.current && !controller.signal.aborted) fail(e); }), 1500);
    return () => { clearInterval(timer); controller.abort(); };
  }, [job?.id, job?.state, blocked]);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!file || busy || blocked || active(job) || !canCreate) return;
    setBusy(true); setError('');
    const request = uncertain && attempt.current ? attempt.current : { file, mode, language, style, key: crypto.randomUUID() };
    attempt.current = request;
    try {
      const params = new URLSearchParams({ mode: request.mode, language: request.language, style: request.style });
      const response = await accountFetch('/api/translate/pdf?' + params, { method: 'POST',
        headers: { 'Content-Type': 'application/pdf', 'X-Lumen-CSRF': csrf, 'X-Lumen-Operation': request.key }, body: request.file });
      const value = await response.json();
      if (!response.ok) throw Object.assign(new Error(typeof value.detail === 'string' ? tr(value.detail) : tr('Bitte prüfe deine Eingaben.')), { status: response.status });
      if (!alive.current) return;
      const loaded = await api<PdfTask>('/translate/pdf/' + value.id);
      if (!alive.current) return;
      setJob(loaded); setHistory(rows => [loaded, ...rows.filter(row => row.id !== loaded.id)].slice(0, 20)); setFile(null); setUncertain(false);
    } catch (e: any) {
      if (!alive.current) return;
      if (!e.status || e.status === 408 || e.status >= 500) {
        setUncertain(true); setError(tr('Die Bestätigung ist unklar. Mit „Bestätigung prüfen“ wird derselbe Auftrag geprüft und kein zweiter angelegt.'));
      } else fail(e);
    } finally { if (alive.current) setBusy(false); }
  }
  return <section className="compose-pdf">
    <form className="panel compose-pdf-controls" onSubmit={submit}>
      <div className="compose-pdf-intro"><FileText size={24} aria-hidden="true"/><div><h2>{tr('Ein Dokument, eine neue Fassung')}</h2>
        <p className="muted">{tr('Bilder und Seitenaufbau bleiben erhalten. Dein Original bleibt unverändert.')}</p></div></div>
      <label className="compose-pdf-upload"><span className="secondary"><Upload size={18} aria-hidden="true"/> {tr('PDF auswählen')}</span>
        <input className="sr-only" type="file" accept="application/pdf,.pdf" aria-label={tr('PDF auswählen')} aria-describedby="compose-pdf-upload-hint" disabled={busy || blocked || uncertain || active(job) || !canCreate}
          onChange={e => { const selected = e.target.files?.[0] ?? null; e.target.value = ''; if (selected && selected.size > 50 * 1024 ** 2) { setError(tr('PDF-Dateien dürfen höchstens 50 MiB groß sein.')); return; } setFile(selected); setError(''); }}/>
        <small id="compose-pdf-upload-hint">{file ? file.name : tr('Bis 50 MiB und 100 Seiten · PDF mit Textschicht')}</small></label>
      {mode === 'translate' && <label>{tr('Zielsprache')}<input value={language} maxLength={100} required disabled={busy || uncertain} onChange={e => setLanguage(e.target.value)}/></label>}
      {mode !== 'correct' && <label>{tr('Stil')}<input value={style} maxLength={100} disabled={busy || uncertain} onChange={e => setStyle(e.target.value)} placeholder={tr('Optional, zum Beispiel sachlich oder herzlich')}/></label>}
      <button className="primary" disabled={!file || busy || blocked || active(job) || !canCreate}>{busy ? tr('Wird übertragen …') : uncertain ? tr('Bestätigung prüfen') : tr('Mit Lumen bearbeiten')}</button>
      <small className="muted">{tr('Der gewählte KI-Anbieter verarbeitet die Textschicht. Text in Bildern bleibt unverändert. Längerer Text kann kleinere Schrift benötigen.')}</small>
    </form>
    <section className="panel compose-pdf-work" aria-live="polite">
      <div className="section-title"><h2>{tr('Deine Dokumente')}</h2>{history.length > 0 && <label className="compose-pdf-history"><span className="sr-only">{tr('Dokumentauftrag auswählen')}</span>
        <select value={job?.id ?? ''} disabled={busy || blocked} onChange={e => { const found = history.find(row => row.id === e.target.value); if (found) setJob(found); }}>
          {history.map(row => <option key={row.id} value={row.id}>{new Date(row.created).toLocaleString(locale())} · {tr(states[row.state])}</option>)}
        </select></label>}</div>
      {error && <p role="alert" className="error">{error}</p>}
      {job ? <>
        <div className="compose-pdf-status" role="status">{active(job) && <LoaderCircle size={18} className="spin" aria-hidden="true"/>}
          <span>{tr(active(job) ? job.result || states[job.state] : states[job.state])}</span>
          {active(job) && <button type="button" className="secondary" onClick={async () => { try { setJob(await api<PdfTask>('/translate/pdf/' + job.id + '/cancel', {})); } catch (e) { fail(e); } }}><X size={16}/>{tr('Abbrechen')}</button>}
          {job.result_url && <a className="secondary" href={job.result_url} download><Download size={16}/>{tr('Neue PDF herunterladen')}</a>}
        </div>
        <ProviderNote task={job}/>
        {job.error && <p className="error" role="alert">{tr(job.error)}</p>}
        {job.layout && <p className="compose-pdf-report">{job.layout.reduced.length ? tr('Schrift verkleinert in Textblöcken:') + ' ' + job.layout.reduced.length : tr('Layout geprüft. Keine Schriftverkleinerung nötig.')}</p>}
        <div className="compose-pdf-pages"><section><h3>{tr('Original')}</h3><Suspense fallback={<p role="status">{tr('PDF wird geladen …')}</p>}>
          <PdfReader key={job.original_url} initialId={job.id} embedded source={{ id: job.id, title: tr('Original'), url: job.original_url }}/></Suspense></section>
          <section><h3>{tr('Neue Fassung')}</h3>{job.result_url ? <Suspense fallback={<p role="status">{tr('PDF wird geladen …')}</p>}>
            <PdfReader key={job.result_url} initialId={job.id} embedded source={{ id: job.id, title: tr('Neue Fassung'), url: job.result_url }}/></Suspense>
            : <Empty icon={FileText} title={tr('Platz für deine neue Fassung')} text={tr('Nach der Bearbeitung erscheint hier die geprüfte PDF.')}/>}</section></div>
      </> : <Empty icon={FileText} title={tr('Deine nächste Fassung beginnt mit einer PDF')} text={tr('Wähle ein Dokument und lass Lumen den Text übersetzen oder verbessern.')}/>}
    </section>
  </section>;
}
