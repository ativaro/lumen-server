import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export type GitDraft={branch:string;base:string};
type Report={available:boolean;remote?:string;credentials_in_url?:boolean;head?:string;branch?:string;default_branch?:string;branches?:string[];dirty?:boolean};
export function CodeGit({base,enabled,busy,perform,setup,draft,change}:{base:string;enabled:boolean;busy:boolean;perform:(action:()=>Promise<void>)=>Promise<void>;setup:()=>void;draft:GitDraft;change:(value:GitDraft)=>void}){
 const [report,setReport]=useState<Report|null>(null),[job,setJob]=useState(''),[error,setError]=useState('');
 const cancelled=useRef(false);
 useEffect(()=>()=>{cancelled.current=true;},[]);
 async function run(operation:'inspect'|'branch'){
  cancelled.current=false;
  setError('');
  const started=await api<{id:string}>(base+'/git',{operation,...draft,base:draft.base||report?.default_branch||report?.branch||'',expected_head:report?.head||''});
  setJob(started.id);let output='',offset=0;
  try {
   while(!cancelled.current){
    const part=await api<{output:string;offset:number;more:boolean;exit_code:number|null;skipped?:number}>(base+'/jobs/'+started.id+'?offset='+offset);
    output+=part.output;offset=part.offset;
    if(part.skipped||output.length>1024*1024)throw Error(tr('Das Git-Prüfergebnis ist zu groß. Bitte prüfe die Prozessausgabe.'));
    if(part.exit_code!==null&&!part.more){
     let value;try{value=JSON.parse(output);}catch{throw Error(tr('Ungültiges Git-Prüfergebnis.'));}
     if(part.exit_code!==0||value.error)throw Error(tr(value.error||'Der Git-Vorgang wurde nicht abgeschlossen.'));
     if(typeof value.available!=='boolean'||value.available&&(!Array.isArray(value.branches)||value.branches.some((v:unknown)=>typeof v!=='string')||['head','remote','branch','default_branch'].some(k=>typeof value[k]!=='string')||typeof value.dirty!=='boolean'))throw Error(tr('Ungültiges Git-Prüfergebnis.'));
     setReport(value);if(operation==='branch')change({branch:'',base:''});return;
    }
    await new Promise(resolve=>setTimeout(resolve,300));
   }
  } finally {setJob('');}
 }
 const source=draft.base||report?.default_branch||report?.branch||'';
 return <section className="cs-git"><h2>{tr('Repository & Arbeitsbranch')}</h2>
  <p className="cs-note">{tr('Git läuft auf deinem freigegebenen Buildrechner. Die private Lumen-Prüffassung und der Repository-Commit werden getrennt angezeigt.')}</p>
  {!enabled&&<p>{tr('Wähle Bauen und ein freigegebenes SSH-Ziel.')} <button type="button" onClick={setup}>{tr('Build & Test einrichten')}</button></p>}
  {error&&<p role="alert" className="error">{error}</p>}
  <div className="cs-actions"><button type="button" disabled={!enabled||busy||!!job} onClick={()=>void perform(()=>run('inspect'))}>{tr(job?'Git wird geprüft …':'Repository prüfen')}</button>{job&&<button type="button" onClick={()=>{void api(base+'/jobs/'+job,undefined,'DELETE').then(()=>{cancelled.current=true;}).catch(e=>setError(e.message));}}>{tr('Abbrechen')}</button>}</div>
  {report&&<><dl><dt>{tr('Repository')}</dt><dd>{report.remote||tr('Noch kein Remote verbunden')}</dd><dt>{tr('Arbeitsbranch')}</dt><dd>{report.branch||'—'}</dd><dt>{tr('Repository-Commit')}</dt><dd><code>{report.head||tr('Noch kein Commit')}</code></dd><dt>{tr('Dateien')}</dt><dd>{tr(report.dirty?'Nicht committete Änderungen vorhanden':'Unverändert')}</dd></dl>
   {report.credentials_in_url&&<p className="error">{tr('Die Git-Adresse enthält Zugangsdaten. Entferne sie aus der Repository-Konfiguration, bevor du veröffentlichst.')}</p>}
   <form onSubmit={e=>{e.preventDefault();void perform(()=>run('branch'));}}><label>{tr('Ausgangsbranch')}<select disabled={busy} value={source} onChange={e=>change({...draft,base:e.target.value})}><option value="">{tr('Aktueller Stand')}</option>{[...new Set([...(report.branches||[]),source].filter(Boolean))].map(name=><option key={name}>{name}</option>)}</select></label><label>{tr('Neuer Arbeitsbranch')}<input disabled={busy} required maxLength={200} value={draft.branch} onChange={e=>change({...draft,branch:e.target.value})} placeholder="lumen/meine-aenderung"/></label><button className="primary" disabled={!enabled||busy||!!job||!draft.branch.trim()}>{tr(report.available?'Arbeitsbranch erstellen':'Git-Repository und Arbeitsbranch anlegen')}</button></form>
  </>}
 </section>;
}
