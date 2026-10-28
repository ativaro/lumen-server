import {useEffect,useMemo,useState} from 'react';
import {tr} from './i18n';
import {parseCodeDiff,type DiffLine} from './code-diff';

export type ReviewPoint={path:string;line?:DiffLine;comment:string};

export function CodeDiff({text,truncated=false,feedback}:{text:string;truncated?:boolean;feedback?:(point:ReviewPoint)=>Promise<void>}){
 const files=useMemo(()=>parseCodeDiff(text),[text]);
 const [selected,setSelected]=useState(''),[wrap,setWrap]=useState(true);
 const [line,setLine]=useState<DiffLine>(),[comment,setComment]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
 useEffect(()=>{setLine(undefined);},[text,selected]);
 const current=files.find(file=>file.path===selected)||files[0];
 if(!current)return <p className="cs-note">{tr('Keine Dateiänderungen.')}</p>;
 return <section className="cs-diff" aria-label={tr('Dateiänderungen')}>
  <div className="cs-diff-tools"><label>{tr('Geänderte Datei')}<select value={current.path} onChange={e=>setSelected(e.target.value)}>{files.map((file,i)=><option key={i} value={file.path}>{file.path||tr('Fortsetzung aus vorherigem Abschnitt')}</option>)}</select></label><label className="checkbox-label"><input type="checkbox" checked={wrap} onChange={e=>setWrap(e.target.checked)}/>{tr('Zeilen umbrechen')}</label></div>
  {current.renamed&&<p className="cs-note">{tr('Umbenannt')}: {current.previous} → {current.path}</p>}
  {current.binary&&<p role="status">{tr('Binäre Datei geändert. Für eine Inhaltsprüfung öffne oder lade die Datei herunter.')}</p>}
  {!current.path&&<p role="status">{tr('Dieser Abschnitt beginnt mitten in einer Datei. Dateiname und fehlende Zeilennummern werden nicht ergänzt.')}</p>}
  <div className={'cs-diff-lines'+(wrap?' cs-diff-wrap':'')} tabIndex={0} aria-label={current.path||tr('Diff-Fortsetzung')}>{current.lines.map((row,index)=><div key={index} className={'cs-diff-line cs-diff-'+row.kind+(line===row?' cs-diff-selected':'')}><span className="cs-diff-number" aria-label={tr('Alte Zeile')}>{row.old}</span><span className="cs-diff-number" aria-label={tr('Neue Zeile')}>{row.next}</span><span className="cs-diff-sign" aria-label={row.kind==='add'?tr('Hinzugefügt'):row.kind==='remove'?tr('Entfernt'):undefined}>{row.kind==='add'?'+':row.kind==='remove'?'−':''}</span>{feedback&&current.path&&(row.old!==undefined||row.next!==undefined)?<button type="button" className="cs-diff-code" aria-label={tr('Rückfrage zur Zeile')+' '+(row.next??row.old)} aria-pressed={line===row} onClick={()=>setLine(row)}><code>{row.text||' '}</code></button>:<code>{row.text||' '}</code>}</div>)}</div>
  {truncated&&<p role="status">{tr('Dieser Diff ist unvollständig. Lade weitere Abschnitte oder den vollständigen Diff, bevor du Änderungen bestätigst.')}</p>}
  {feedback&&current.path&&<form className="cs-diff-feedback" onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');try{await feedback({path:current.path,line,comment});setComment('');setLine(undefined);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>
   <label>{tr(line?'Rückfrage zur ausgewählten Zeile':'Rückfrage zu dieser Datei')}<textarea value={comment} maxLength={6000} rows={2} onChange={e=>setComment(e.target.value)}/></label>
   <div className="cs-actions">{line&&<button type="button" onClick={()=>setLine(undefined)}>{tr('Ganze Datei besprechen')}</button>}<button disabled={busy||!comment.trim()}>{tr(busy?'Wird übernommen …':'In Gespräch übernehmen')}</button></div>
   <small>{tr('Ergänzt deinen Entwurf mit Dateipfad und geprüfter Fassung. Wird nicht automatisch gesendet.')}</small>{error&&<p role="alert" className="error">{error}</p>}
  </form>}
 </section>;
}
