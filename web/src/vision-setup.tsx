import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export function VisionSetup({connection,changed}:{connection:{provider:string;base_url:string;vision_model?:string};changed:(model:string)=>void}){
 const [model,setModel]=useState(connection.vision_model||''),[models,setModels]=useState<{id:string;name:string}[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
 useEffect(()=>{setModel(connection.vision_model||'');setModels([]);setMessage('');setError('');},[connection.provider,connection.base_url,connection.vision_model]);
 if(!connection.base_url)return null;
 return <details className="connection-advanced"><summary>{tr('Bildverständnis')} · {connection.vision_model||tr('Noch nicht eingerichtet')}</summary>
  <p>{tr('Ein separates Bildmodell beschreibt Fotos, Diagramme und gescannte Seiten für Lumen. Dein Gesprächsmodell bleibt erhalten. Bilder werden nur bei einem entsprechenden Werkzeugaufruf an denselben Anbieter gesendet.')}</p>
  <form onSubmit={async e=>{e.preventDefault();setBusy(true);setError('');setMessage('');try{const result=await api<{model:string}>('/provider/vision',{model},'PUT');changed(result.model);setMessage(tr(result.model?'Bildprüfung bestanden. Die Auswahl ist gespeichert.':'Bildverständnis ausgeschaltet.'));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>
   <fieldset disabled={busy}><label>{tr('Bildmodell')}<input list="vision-models" value={model} onChange={e=>setModel(e.target.value)} placeholder={tr('Modell-ID auswählen oder eingeben')}/><datalist id="vision-models">{models.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</datalist></label>
    <div className="inline-actions"><button type="button" onClick={async()=>{setBusy(true);setError('');try{setModels(await api('/provider/models',{provider:connection.provider,base_url:connection.base_url},'POST'));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr('Modelle laden')}</button><button className="primary">{tr(busy?'Bildmodell wird geprüft …':model?'Bildmodell prüfen und speichern':'Bildverständnis ausschalten')}</button></div>
   </fieldset>
  </form>
  <p className="muted">{tr('Die Prüfung verwendet ein künstliches Testbild. Private Dateien werden dabei nicht übertragen. Ein leeres Feld schaltet das Bildwerkzeug aus.')}</p>
  {error&&<p className="error" role="alert">{error}</p>}{message&&<p role="status">{message}</p>}
 </details>;
}
