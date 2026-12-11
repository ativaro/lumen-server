import {useEffect,useState,type RefObject} from 'react';
import {RefreshCw,X} from 'lucide-react';
import {Answer} from './answer';
import {tr,useLanguage} from './i18n';
import {api} from './api';
import guideGerman from '../../deploy/code-execution.md?raw';
import guideEnglish from '../../deploy/code-execution.en.md?raw';

type Probe={target:string;ready:boolean;checks:Record<string,boolean>;free_bytes:number;tools:string[]};
export const codeTargetChecks:Record<string,string>={system:'Linux auf x86_64 oder ARM64',shell:'Shell verfügbar',directory:'Buildordner vorhanden',owner:'Buildordner gehört dem SSH-Konto',private:'Buildordner ist privat',writable:'Buildordner ist beschreibbar'};
const help:Record<string,string>={system:'Lumen braucht einen Buildrechner mit Linux auf x86_64 oder ARM64 (aarch64) und sha256sum.',shell:'Stelle eine Shell für das SSH-Konto bereit.',directory:'Lege den freigegebenen Buildordner an.',owner:'Ordne den Buildordner dem SSH-Konto zu.',private:'Beschränke den Buildordner auf sein SSH-Konto (0700).',writable:'Gib dem SSH-Konto Schreibrechte im Buildordner.'};
export function CodeExecutionSetup({dialog,reload,base,items}:{dialog:RefObject<HTMLDialogElement|null>;reload:()=>Promise<void>;base:string;items:{id:string;title:string}[]}){
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[target,setTarget]=useState(''),[probe,setProbe]=useState<Probe|null>(null);
 const [manage,setManage]=useState(false);
 const guide=useLanguage()==='en'?guideEnglish:guideGerman;
 useEffect(()=>{void api<{user:{admin:boolean}}>('/me').then(value=>setManage(value.user.admin)).catch(()=>{});},[]);
 const selected=items.some(item=>item.id===target)?target:items[0]?.id||'';
 return <dialog ref={dialog} className="cs-dialog cs-execution-guide" aria-labelledby="cs-execution-title">
  <div className="cs-dialog-head"><h2 id="cs-execution-title">{tr('Build & Test einrichten')}</h2><button type="button" aria-label={tr('Schließen')} onClick={()=>dialog.current?.close()}><X size={18}/></button></div>
  <p>{tr('Code schreiben und Dateien bearbeiten geht bereits. Für Builds und Tests wählst du deinen eigenen, freigegebenen SSH-Rechner.')}</p>
  <section><h3>{tr('1 · Rechner wählen')}</h3>
   {items.length?<label>{tr('Freigegebener Buildrechner')}<select disabled={busy} value={selected} onChange={e=>{setTarget(e.target.value);setProbe(null);setError('');}}>{items.map(item=><option value={item.id} key={item.id}>{item.title}</option>)}</select></label>:<p role="status">{tr('Noch kein Buildrechner für dein Konto freigegeben. Die Serververwaltung kann ein eigenes SSH-Konto mit einem privaten Buildordner hinzufügen.')}</p>}
   <button type="button" disabled={busy} onClick={async()=>{setBusy(true);setError('');try{await reload();setProbe(null);}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}><RefreshCw size={15}/>{tr('Freigegebene Rechner neu laden')}</button>
  </section>
  {!!items.length&&<><section><h3>{tr('2 · Verbindung prüfen')}</h3>
   <p className="cs-note">{tr('Prüft Hostschlüssel, Verbindung, Buildordner und Werkzeuge. Führt keinen Projektcode aus.')}</p>
   <button type="button" disabled={busy||!selected} onClick={async()=>{setBusy(true);setError('');setProbe(null);try{setProbe(await api<Probe>(base+'/execution/check',{target:selected}));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr(busy?'Verbindung wird geprüft …':'Verbindung und Werkzeuge prüfen')}</button>
   {probe?.target===selected&&<div role="status"><p>{tr(probe.ready?'Der Buildrechner ist bereit.':'Der Buildrechner ist noch nicht bereit.')}</p><ul>{Object.entries(probe.checks).map(([key,ok])=><li key={key}>{tr(ok?'Erfüllt':'Fehlt')}: {tr(codeTargetChecks[key]||key)}{!ok&&help[key]&&<p>{tr(help[key])}</p>}</li>)}</ul><p>{tr('Verfügbare Werkzeuge')}: {probe.tools.join(', ')||'—'} · {tr('Freier Speicher')}: {(probe.free_bytes/1024**3).toFixed(1)} GiB</p></div>}
  </section><section><h3>{tr('3 · Für dieses Projekt verwenden')}</h3><p className="cs-note">{tr('Lumen wechselt deinen Rechner nicht automatisch. Deine Dateien werden für Befehle an dieses Ziel übertragen.')}</p>
   <button type="button" className="primary" disabled={busy||!probe?.ready||probe.target!==selected} onClick={async()=>{setBusy(true);setError('');try{await api(base+'/execution',{target:selected});await reload();dialog.current?.close();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr('Dieses Ziel für das Projekt verwenden')}</button>
  </section></>}
  {error&&<p className="error" role="alert">{error}</p>}
  {manage&&<p><a className="button" href="/?app=settings&section=code-build">{tr('Buildrechner in der Serververwaltung einrichten')}</a></p>}
  <details><summary>{tr('Einrichtungsanleitung für die Serververwaltung')}</summary><Answer text={guide}/></details>
 </dialog>;
}
