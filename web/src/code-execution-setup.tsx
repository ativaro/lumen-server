import {useState,type RefObject} from 'react';
import {RefreshCw,X} from 'lucide-react';
import {Answer} from './answer';
import {tr} from './i18n';
import guide from '../../deploy/code-execution.md?raw';

export function CodeExecutionSetup({dialog,reload}:{dialog:RefObject<HTMLDialogElement|null>;reload:()=>Promise<void>}){
 const [busy,setBusy]=useState(false),[error,setError]=useState('');
 return <dialog ref={dialog} className="cs-dialog cs-execution-guide" aria-labelledby="cs-execution-title">
  <div className="cs-dialog-head"><h2 id="cs-execution-title">{tr('Build & Test einrichten')}</h2><button type="button" aria-label={tr('Schließen')} onClick={()=>dialog.current?.close()}><X size={18}/></button></div>
  <p>{tr('Dein Code-Chat funktioniert bereits. Für Befehle, Builds und Tests verbindest du einen eigenen SSH-Rechner. Es wird kein Projektcontainer angelegt.')}</p>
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
