import {useState} from 'react';
import {ExternalLink,Monitor} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';

export function CodePreview({base,enabled,external,onError,startServer}:{base:string;enabled:boolean;external:boolean;onError:(message:string)=>void;startServer?:()=>Promise<void>}) {
  const [server,setServer]=useState(false),[busy,setBusy]=useState(false),[url,setUrl]=useState('');
  return <details className="cs-preview"><summary><Monitor size={15}/>{tr('Vorschau')}</summary>
    <div className="cs-preview-panel"><label>{tr('Anwendung')}<select value={server?'server':'static'} onChange={event=>setServer(event.target.value==='server')}>
      <option value="static">{tr('Statische Dateien (index.html)')}</option>
      <option value="server" disabled={!external}>{tr('Laufender App-Server auf dem SSH-Ziel')}</option>
    </select></label>
    <p className="cs-note">{tr('Die Vorschau öffnet separat. Ihre Freigabe endet nach 15 Minuten oder mit deiner Lumen-Sitzung.')}</p>
    <button disabled={!enabled||busy} onClick={async()=>{
      const page=window.open('about:blank','_blank');if(page)page.opener=null;
      setBusy(true);onError('');try{
        if(server&&startServer)await startServer();
        const result=await api<{url:string}>(base+'/preview',{server});setUrl(page?'':result.url);
        if(page)page.location.replace(result.url);
      }catch(error){page?.close();onError((error as Error).message);}finally{setBusy(false);}
    }}><ExternalLink size={15}/>{tr('Vorschau öffnen')}</button>
    {url&&<a href={url} target="_blank" rel="noopener noreferrer">{tr('Falls das neue Fenster blockiert wurde: Vorschau öffnen')}</a>}
  </div></details>;
}
