import {useState,type RefObject} from 'react';
import {RefreshCw,X} from 'lucide-react';
import {Answer} from './answer';
import {tr} from './i18n';
import {api} from './api';
import guide from '../../deploy/code-execution.md?raw';

type Probe={target:string;ready:boolean;checks:Record<string,boolean>;free_bytes:number;tools:string[]};
const checks:Record<string,string>={python:'Python 3.11 oder neuer',shell:'Shell verfügbar',directory:'Buildordner vorhanden',owner:'Buildordner gehört dem SSH-Konto',private:'Buildordner ist privat',writable:'Buildordner ist beschreibbar'};
export function CodeExecutionSetup({dialog,reload,base,items}:{dialog:RefObject<HTMLDialogElement|null>;reload:()=>Promise<void>;base:string;items:{id:string;title:string}[]}){
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[target,setTarget]=useState(''),[probe,setProbe]=useState<Probe|null>(null);
 const selected=items.some(item=>item.id===target)?target:items[0]?.id||'';
 return <dialog ref={dialog} className="cs-dialog cs-execution-guide" aria-labelledby="cs-execution-title">
  <div className="cs-dialog-head"><h2 id="cs-execution-title">{tr('Build & Test einrichten')}</h2><button type="button" aria-label={tr('Schließen')} onClick={()=>dialog.current?.close()}><X size={18}/></button></div>
  <p>{tr('Dein Code-Chat funktioniert bereits. Für Befehle, Builds und Tests verbindest du einen eigenen SSH-Rechner. Es wird kein Projektcontainer angelegt.')}</p>
  {!!items.length&&<section>
   <label>{tr('Freigegebener Buildrechner')}<select disabled={busy} value={selected} onChange={e=>{setTarget(e.target.value);setProbe(null);setError('');}}>{items.map(item=><option value={item.id} key={item.id}>{item.title}</option>)}</select></label>
   <button type="button" disabled={busy||!selected} onClick={async()=>{setBusy(true);setError('');setProbe(null);try{setProbe(await api<Probe>(base+'/execution/check',{target:selected}));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr(busy?'Verbindung wird geprüft …':'Verbindung und Werkzeuge prüfen')}</button>
   {probe?.target===selected&&<div role="status"><p>{tr(probe.ready?'Der Buildrechner ist bereit.':'Der Buildrechner ist noch nicht bereit.')}</p><ul>{Object.entries(probe.checks).map(([key,ok])=><li key={key}>{tr(ok?'Erfüllt':'Fehlt')}: {tr(checks[key]||key)}</li>)}</ul><p>{tr('Verfügbare Werkzeuge')}: {probe.tools.join(', ')||'—'}</p><p>{tr('Freier Speicher')}: {(probe.free_bytes/1024**3).toFixed(1)} GiB</p><button type="button" className="primary" disabled={busy||!probe.ready} onClick={async()=>{setBusy(true);setError('');try{await api(base+'/execution',{target:selected});await reload();dialog.current?.close();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr('Dieses Ziel für das Projekt verwenden')}</button></div>}
  </section>}
  <ol className="cs-setup-steps">
   <li><strong>{tr('Buildrechner vorbereiten')}</strong><p>{tr('Ein eigenes, eingeschränktes SSH-Konto mit freiem Buildordner, Python 3.11 oder neuer und einer Shell verwenden.')}</p></li>
   <li><strong>{tr('Durch die Serververwaltung freigeben')}</strong><p>{tr('SSH-Schlüssel und geprüften Hostschlüssel geschützt im Code-Dienst hinterlegen und das Ziel deinem Lumen-Konto zuordnen. Die Einrichtung erfolgt derzeit serverseitig; Schlüssel gehören weder in dieses Gespräch noch in Projektdateien.')}</p></li>
   <li><strong>{tr('Ziel für dieses Projekt wählen')}</strong><p>{tr('Nach der Freigabe lädst du die Ziele neu und wählst den Rechner unter Build & Test. Lumen wechselt das Ziel niemals automatisch.')}</p></li>
  </ol>
  <details><summary>{tr('Einrichtungsanleitung für die Serververwaltung')}</summary><Answer text={guide}/></details>
  {error&&<p className="error" role="alert">{error}</p>}
  <div className="cs-actions"><button type="button" disabled={busy} onClick={async()=>{setBusy(true);setError('');try{await reload();dialog.current?.close();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}><RefreshCw size={15}/>{tr(busy?'Ziele werden geladen …':'Ziele neu laden und auswählen')}</button></div>
 </dialog>;
}
