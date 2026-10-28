import {useMemo,useState} from 'react';
import {tr} from './i18n';
import {parseCodeDiff} from './code-diff';

export function CodeDiff({text,truncated=false}:{text:string;truncated?:boolean}){
 const files=useMemo(()=>parseCodeDiff(text),[text]);
 const [selected,setSelected]=useState(''),[wrap,setWrap]=useState(true);
 const current=files.find(file=>file.path===selected)||files[0];
 if(!current)return <p className="cs-note">{tr('Keine Dateiänderungen.')}</p>;
 return <section className="cs-diff" aria-label={tr('Dateiänderungen')}>
  <div className="cs-diff-tools"><label>{tr('Geänderte Datei')}<select value={current.path} onChange={e=>setSelected(e.target.value)}>{files.map((file,i)=><option key={i} value={file.path}>{file.path||tr('Fortsetzung aus vorherigem Abschnitt')}</option>)}</select></label><label className="checkbox-label"><input type="checkbox" checked={wrap} onChange={e=>setWrap(e.target.checked)}/>{tr('Zeilen umbrechen')}</label></div>
  {current.renamed&&<p className="cs-note">{tr('Umbenannt')}: {current.previous} → {current.path}</p>}
  {current.binary&&<p role="status">{tr('Binäre Datei geändert. Für eine Inhaltsprüfung öffne oder lade die Datei herunter.')}</p>}
  {!current.path&&<p role="status">{tr('Dieser Abschnitt beginnt mitten in einer Datei. Dateiname und fehlende Zeilennummern werden nicht ergänzt.')}</p>}
  <div className={'cs-diff-lines'+(wrap?' cs-diff-wrap':'')} tabIndex={0} aria-label={current.path||tr('Diff-Fortsetzung')}>{current.lines.map((line,index)=><div key={index} className={'cs-diff-line cs-diff-'+line.kind}><span className="cs-diff-number" aria-label={tr('Alte Zeile')}>{line.old}</span><span className="cs-diff-number" aria-label={tr('Neue Zeile')}>{line.next}</span><span className="cs-diff-sign" aria-label={line.kind==='add'?tr('Hinzugefügt'):line.kind==='remove'?tr('Entfernt'):undefined}>{line.kind==='add'?'+':line.kind==='remove'?'−':''}</span><code>{line.text||' '}</code></div>)}</div>
  {truncated&&<p role="status">{tr('Dieser Diff ist unvollständig. Lade weitere Abschnitte oder den vollständigen Diff, bevor du Änderungen bestätigst.')}</p>}
 </section>;
}
