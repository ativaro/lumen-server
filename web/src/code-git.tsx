import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {CodeDiff} from './code-diff-view';

export type GitDraft={branch:string;base:string;message?:string;remote?:string;provider?:string;prTitle?:string;prBody?:string};
type Operation='inspect'|'branch'|'review'|'commit'|'remote'|'prepare_push'|'push'|'pr_inspect'|'pr_create';
type PullRequest={number:number;url:string;state:string;title:string;head:string;base:string;created:boolean;feedback:{author:string;body:string;state:string}[]};
type Report={available:boolean;pull_request?:PullRequest|null;remote?:string;push_remote?:string;credentials_in_url?:boolean;head?:string;branch?:string;default_branch?:string;branches?:string[];dirty?:boolean;tree?:string;diff?:string;diff_truncated?:boolean;author_name?:string;author_email?:string;committed?:boolean;pushed?:boolean;already_pushed?:boolean;push?:{remote:string;branch:string;head:string;remote_head:string}};
/** The saved accesses to private Git hosts; they are entered with a clone. */
export function GitAccess(){
 const [items,setItems]=useState<{origin:string;username:string|null}[]>([]),[error,setError]=useState('');
 const load=()=>api<{items:typeof items}>('/code-git-access').then(value=>setItems(value.items??[])).catch(e=>setError((e as Error).message));
 useEffect(()=>{void load();},[]);
 if(!items.length&&!error)return null;
 return <section className="cs-git-access"><h3>{tr('Gespeicherte Git-Zugänge')}</h3><p className="cs-note">{tr('Nur fürs Klonen: Push und Pull Request nutzen den Git-Zugang des Rechners, auf dem die Befehle laufen.')}</p>{items.map(item=><div key={item.origin}><span>{item.origin}{item.username?' · '+item.username:''}</span><button type="button" onClick={()=>{setError('');void api('/code-git-access',{origin:item.origin},'DELETE').then(load).catch(e=>setError((e as Error).message));}}>{tr('Entfernen')}</button></div>)}{error&&<p role="alert" className="error">{error}</p>}</section>;
}

export function CodeGit({base,active,enabled,busy,perform,setup,draft,change,context}:{base:string;active:boolean;enabled:boolean;busy:boolean;perform:(action:()=>Promise<void>)=>Promise<void>;setup:()=>void;draft:GitDraft;change:(value:GitDraft)=>void;context?:(value:{branch:string;remote:string;head:string})=>void}){
 const [report,setReport]=useState<Report|null>(null),[job,setJob]=useState(''),[error,setError]=useState('');
 const cancelled=useRef(false),inspected=useRef(false);
 useEffect(()=>{if(active&&enabled&&!busy&&!inspected.current){inspected.current=true;void perform(()=>run('inspect'));}},[active,enabled,busy]);
 useEffect(()=>()=>{cancelled.current=true;},[]);
 async function run(operation:Operation){
  cancelled.current=false;
  setError('');
  const push=operation==='push'?report?.push:undefined;
  const started=await api<{id:string}>(base+'/git',{operation,provider:draft.provider||'forgejo',title:draft.prTitle||'',body:draft.prBody||'',message:draft.message||'',base:draft.base||report?.default_branch||(operation.startsWith('pr_')?'main':report?.branch)||'',branch:operation==='branch'?draft.branch:push?.branch||report?.branch||'',expected_head:push?.head||report?.head||'',tree:report?.tree||'',remote:operation==='remote'?draft.remote||'':push?.remote||'',remote_head:push?.remote_head||''});
  setJob(started.id);let output='',offset=0;
  try {
   while(!cancelled.current){
    const part=await api<{output:string;offset:number;more:boolean;exit_code:number|null;skipped?:number}>(base+'/jobs/'+started.id+'?offset='+offset);
    output+=part.output;offset=part.offset;
    if(part.skipped||output.length>1024*1024)throw Error(tr('Das Git-Prüfergebnis ist zu groß. Bitte prüfe die Prozessausgabe.'));
    if(part.exit_code!==null&&!part.more){
     let value;try{value=JSON.parse(output);}catch{throw Error(tr('Ungültiges Git-Prüfergebnis.'));}
     if(!value||typeof value!=='object'||Array.isArray(value))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     if(part.exit_code!==0||value.error)throw Error(tr(value.error||'Der Git-Vorgang wurde nicht abgeschlossen.'));
     if(typeof value.available!=='boolean'||value.available&&(!Array.isArray(value.branches)||value.branches.some((v:unknown)=>typeof v!=='string')||['head','remote','branch','default_branch'].some(k=>typeof value[k]!=='string')||typeof value.dirty!=='boolean'))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     if(value.push&&['remote','branch','head','remote_head'].some(k=>typeof value.push[k]!=='string'))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     if(['committed','pushed','already_pushed'].some(k=>value[k]!==undefined&&typeof value[k]!=='boolean')||value.tree!==undefined&&(typeof value.tree!=='string'||!/^([0-9a-f]{40}|[0-9a-f]{64})$/.test(value.tree)))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     if(value.pull_request&&(!Number.isInteger(value.pull_request.number)||typeof value.pull_request.url!=='string'||!value.pull_request.url.startsWith('https://')||!Array.isArray(value.pull_request.feedback)))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     setReport(value);context?.({branch:value.branch||'',remote:value.remote||'',head:value.head||''});
     if(operation==='branch')change({...draft,branch:'',base:''});
     if(operation==='commit')change({...draft,message:''});
     if(operation==='remote')change({...draft,remote:''});
     return;
    }
    await new Promise(resolve=>setTimeout(resolve,300));
   }
  } finally {setJob('');}
 }
 const source=draft.base||report?.default_branch||report?.branch||'';
 return <section className="cs-git"><h2>{tr('Repository & Arbeitsbranch')}</h2>
  <p className="cs-note">{tr('Git läuft auf deinem freigegebenen Buildrechner. In Lumen speichern sichert die private Prüffassung. Commit erstellt den Git-Stand, Push überträgt ihn; ein Pull Request bittet um Review.')}</p>
  {!enabled&&<p>{tr('Wähle Bauen und ein verfügbares Ziel.')} <button type="button" onClick={setup}>{tr('Build & Test einrichten')}</button></p>}
  {error&&<p role="alert" className="error">{error}</p>}
  <div className="cs-actions"><button type="button" disabled={!enabled||busy||!!job} onClick={()=>void perform(()=>run('inspect'))}>{tr(job?'Git arbeitet …':'Repository prüfen')}</button>{job&&<button type="button" onClick={()=>{void api(base+'/jobs/'+job,undefined,'DELETE').then(()=>{cancelled.current=true;}).catch(e=>setError(e.message));}}>{tr('Abbrechen')}</button>}</div>
  {report&&<><dl><dt>{tr('Repository')}</dt><dd>{report.remote||tr('Noch kein Remote verbunden')}</dd><dt>{tr('Arbeitsbranch')}</dt><dd>{report.branch||'—'}</dd><dt>{tr('Repository-Commit')}</dt><dd><code>{report.head||tr('Noch kein Commit')}</code></dd><dt>{tr('Dateien')}</dt><dd>{tr(report.dirty?'Nicht committete Änderungen vorhanden':'Unverändert')}</dd></dl>
   {report.committed&&<p role="status">{tr('Der geprüfte Commit ist lokal erstellt.')}</p>}
   {report.pushed&&<p role="status">{tr(report.already_pushed?'Dieser Commit ist bereits am Git-Server.':'Der Commit wurde an den Git-Server übertragen.')}</p>}
   {report.credentials_in_url&&<p className="error">{tr('Die Git-Adresse enthält Zugangsdaten. Entferne sie aus der Repository-Konfiguration, bevor du veröffentlichst.')}</p>}
   <details open={!report.available}><summary>{tr('Arbeitsbranch anlegen')}</summary><form onSubmit={e=>{e.preventDefault();void perform(()=>run('branch'));}}><label>{tr('Ausgangsbranch')}<select disabled={busy} value={source} onChange={e=>change({...draft,base:e.target.value})}><option value="">{tr('Aktueller Stand')}</option>{[...new Set([...(report.branches||[]),source].filter(Boolean))].map(name=><option key={name}>{name}</option>)}</select></label><label>{tr('Neuer Arbeitsbranch')}<input disabled={busy} required maxLength={200} value={draft.branch} onChange={e=>change({...draft,branch:e.target.value})} placeholder={tr("lumen/meine-aenderung")}/></label><button className="primary" disabled={!enabled||busy||!!job||!draft.branch.trim()}>{tr(report.available?'Arbeitsbranch erstellen':'Git-Repository und Arbeitsbranch anlegen')}</button></form></details>
   {report.available&&<>
    <details open={!report.push_remote}><summary>{tr('Push-Ziel')}</summary><p className="cs-note">{report.push_remote||tr('Noch kein Remote verbunden')}</p><form onSubmit={e=>{e.preventDefault();void perform(()=>run('remote'));}}><label>{tr('Git-Adresse für Push')}<input disabled={busy} required maxLength={2048} value={draft.remote||''} onChange={e=>change({...draft,remote:e.target.value})} placeholder={tr("https://git.example.org/team/projekt.git")}/></label><button disabled={!enabled||busy||!draft.remote?.trim()}>{tr('Push-Ziel speichern')}</button></form></details>
    {!report.tree&&report.dirty&&<button className="primary" disabled={!enabled||busy} onClick={()=>void perform(()=>run('review'))}>{tr('Änderungen für Commit prüfen')}</button>}
    {report.tree&&<section><h3>{tr('Prüffassung für den Commit')}</h3><CodeDiff text={report.diff||''} truncated={report.diff_truncated}/>{report.diff_truncated&&<p role="status">{tr('Die Diff-Anzeige ist gekürzt. Prüfe weitere Dateien vor dem Commit einzeln.')}</p>}<p className="cs-note">{tr('Autor')}: {report.author_name} &lt;{report.author_email}&gt;</p><form onSubmit={e=>{e.preventDefault();void perform(()=>run('commit'));}}><label>{tr('Commit-Nachricht')}<textarea disabled={busy} required maxLength={4000} value={draft.message||''} onChange={e=>change({...draft,message:e.target.value})}/></label><button className="primary" disabled={!enabled||busy||!draft.message?.trim()}>{tr('Geprüfte Änderungen committen')}</button></form></section>}
    {!report.dirty&&report.head&&!report.push&&<button className="primary" disabled={!enabled||busy||!report.push_remote||!!report.credentials_in_url} onClick={()=>void perform(()=>run('prepare_push'))}>{tr('Push vorbereiten')}</button>}
    {report.push&&<section className="cs-git-confirm"><h3>{tr('Commit an den Git-Server übertragen')}</h3><p>{report.push.remote}</p><p><strong>{report.push.branch}</strong> · <code>{report.push.head}</code></p><button className="primary" disabled={!enabled||busy} onClick={()=>void perform(()=>run('push'))}>{tr('Diesen Commit pushen')}</button></section>}
    {!report.dirty&&report.head&&report.push_remote&&<section className="cs-git-pr"><h3>{tr('Pull Request')}</h3>
     <label>{tr('Git-Anbieter')}<select disabled={busy} value={draft.provider||'forgejo'} onChange={e=>{change({...draft,provider:e.target.value});setReport({...report,pull_request:null});}}><option value="forgejo">Forgejo</option><option value="github">GitHub</option></select></label>
     <label>{tr('Zielbranch')}<input disabled={busy} value={draft.base||report.default_branch?.replace(/^origin\//,'')||'main'} onChange={e=>change({...draft,base:e.target.value})}/></label>
     <button disabled={!enabled||busy} onClick={()=>void perform(()=>run('pr_inspect'))}>{tr('Pull Request & Feedback aktualisieren')}</button>
     {report.pull_request?<><a href={report.pull_request.url} target="_blank" rel="noreferrer">#{report.pull_request.number} · {report.pull_request.title}</a><p>{report.pull_request.state} · <code>{report.pull_request.head}</code></p>{report.pull_request.feedback.map((row,index)=><blockquote key={index}><strong>{row.author} · {row.state}</strong><p className="preserve-lines">{row.body}</p></blockquote>)}</>:<form onSubmit={e=>{e.preventDefault();void perform(()=>run('pr_create'));}}><label>{tr('Pull-Request-Titel')}<input required maxLength={300} disabled={busy} value={draft.prTitle||''} onChange={e=>change({...draft,prTitle:e.target.value})}/></label><label>{tr('Beschreibung')}<textarea maxLength={30000} disabled={busy} value={draft.prBody||''} onChange={e=>change({...draft,prBody:e.target.value})}/></label><p className="cs-note">{tr('Erstellt einen Pull Request auf deinem Git-Server. Der Branch muss bereits gepusht sein. Es wird nichts zusammengeführt.')}</p><button className="primary" disabled={!enabled||busy||!draft.prTitle?.trim()}>{tr('Pull Request erstellen')}</button></form>}
    </section>}
   </>}
  </>}
  {active&&<GitAccess/>}
 </section>;
}
