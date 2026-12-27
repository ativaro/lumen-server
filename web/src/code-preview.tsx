import {useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {ExternalLink,Monitor,X} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {connectApp} from './code-result-review';

export function CodePreview({base,entry,enabled,external,onError,startServer}:{base:string;entry:string;enabled:boolean;external:boolean;onError:(message:string)=>void;startServer?:()=>Promise<void>}) {
  const [server,setServer]=useState(false),[busy,setBusy]=useState(false),[url,setUrl]=useState('');
  // Without an address of its own the server shows static pages inside Lumen instead of a second window.
  const [own,setOwn]=useState(true),[frame,setFrame]=useState(''),[offered,setOffered]=useState(false);
  const dialog=useRef<HTMLDialogElement>(null),disconnect=useRef(()=>{});
  useEffect(()=>()=>disconnect.current(),[]);
  function connect(app:Window,origin:string){disconnect.current();setOffered(false);disconnect.current=connectApp(app,origin,entry,()=>setOffered(true));}
  return <><details className="cs-preview" onToggle={event=>{if(event.currentTarget.open)void api<{preview_window?:boolean}>(base+'/execution').then(value=>setOwn(value.preview_window!==false)).catch(()=>{});}}><summary><Monitor size={15}/>{tr('Vorschau')}</summary>
    <div className="cs-preview-panel"><label>{tr('Anwendung')}<select value={server?'server':'static'} onChange={event=>setServer(event.target.value==='server')}>
      <option value="static">{tr('Statische Dateien (index.html)')}</option>
      <option value="server" disabled={!external}>{tr('Laufender App-Server')}</option>
    </select></label>
    <p className="cs-note">{tr(own?'Die Vorschau öffnet separat. Ihre Freigabe endet nach 15 Minuten oder mit deiner Lumen-Sitzung.':server?'Für Apps mit eigenem Server fehlt hier die Vorschau-Adresse: Die Serververwaltung richtet dafür eine eigene Domain mit DNS-Eintrag und Zertifikat ein.':'Die Seite öffnet abgeschottet in Lumen: ohne deine Anmeldung, ohne Browserspeicher und ohne Seiten, Bilder oder Daten aus dem Netz. Direkte Verbindungen zu anderen Geräten (WebRTC) kann der Browser nicht sperren: Öffne deshalb nur Apps, denen du vertraust. Dateien verknüpfst du relativ (assets/… statt /assets/…). Die Freigabe endet nach 15 Minuten oder mit deiner Lumen-Sitzung.')}</p>
    <button disabled={!enabled||busy||server&&!own} onClick={async()=>{
      const page=own?window.open('about:blank','_blank'):null;if(page)page.opener=null;
      setBusy(true);onError('');try{
        if(server&&own&&startServer)await startServer();
        const result=await api<{url:string}>(base+'/preview',{server});
        if(result.url.startsWith('/')){page?.close();setUrl('');setFrame(result.url);dialog.current?.showModal();return;}
        setUrl(page?'':result.url);
        if(page){page.location.replace(result.url);connect(page,new URL(result.url).origin);}
      }catch(error){page?.close();onError((error as Error).message);}finally{setBusy(false);}
    }}><ExternalLink size={15}/>{tr('Vorschau öffnen')}</button>
    {url&&<a href={url} target="_blank" rel="noopener noreferrer">{tr('Falls das neue Fenster blockiert wurde: Vorschau öffnen')}</a>}
  </div></details>
  {/* Outside the header: the preview stays open when the layout changes what the header shows. */}
  {createPortal(<dialog ref={dialog} className="cs-dialog cs-frame" aria-label={tr('Vorschau')} onClose={()=>{disconnect.current();setFrame('');}}>
    <div className="cs-dialog-head"><h2>{tr('Vorschau')}</h2>{offered&&<p role="status">{tr('Ein App-Ergebnis liegt zur Prüfung bereit.')}</p>}<button type="button" onClick={()=>dialog.current?.close()} aria-label={tr('Schließen')}><X size={18}/></button></div>
    {frame&&<iframe title={tr('Vorschau')} sandbox="allow-scripts allow-forms allow-modals" src={frame} onLoad={event=>{const app=event.currentTarget.contentWindow;if(app)connect(app,'*');}}/>}
  </dialog>,document.body)}</>;
}
