import {tr} from './i18n';

export type EvidenceJob={id:string;command:string;title?:string;exit_code:number|null;evidence?:{input?:string;target?:string;state:string;exit_code?:number}};

export function CodeEvidence({jobs,current,error,open}:{jobs:EvidenceJob[];current:string;error:string;open:(id?:string)=>void}){
 return <section className="cs-evidence" aria-label={tr('Prozesse und Prüfnachweise')}>
  <h3>{tr('Prozesse und Prüfnachweise')}</h3>
  <p className="cs-note">{tr('Erfolg gilt für den angegebenen Befehl und Dateistand. Ein erfolgreicher Prozess bestätigt nicht automatisch alle Tests.')}</p>
  {error&&<p role="alert" className="error">{error}</p>}
  {!jobs.length&&<p role="status">{tr('Noch kein Prozess- oder Testnachweis vorhanden.')}</p>}
  {jobs.slice(0,5).map(job=>{
   const proof=job.evidence,valid=proof?.state==='complete'&&!!proof.input&&job.exit_code!==null;
   const result=job.exit_code===null?'Läuft':!valid?'Nachweis unvollständig':job.exit_code===0?'Erfolgreich beendet':'Fehlgeschlagen';
   const freshness=!valid?'':!current?'Dateistand noch nicht geprüft':proof.input===current?'Gleicher Dateistand':'Veraltet: Dateien seit dem Start geändert';
   return <button key={job.id} type="button" className="cs-evidence-job" onClick={()=>open(job.id)}><strong>{job.title||job.command}</strong><span>{tr(result)}{job.exit_code!==null?' · '+job.exit_code:''}</span>{freshness&&<span>{tr(freshness)}</span>}{proof&&<small>{proof.target}{proof.input&&<> · {proof.input.slice(0,12)}</>}</small>}</button>;
  })}
  <button type="button" onClick={()=>open()}>{tr('Befehle, Tests und Protokolle öffnen')}</button>
 </section>;
}
