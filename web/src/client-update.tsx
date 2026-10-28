import {useEffect,useState} from 'react';
import {tr} from './i18n';

export function clientVersion(doc:Document) {
  return Array.from(doc.querySelectorAll<HTMLScriptElement|HTMLLinkElement>('script[type="module"][src],link[rel="stylesheet"][href]'))
    .map(node=>node.getAttribute(node.tagName==='SCRIPT'?'src':'href')).sort().join('\n');
}

const loadedVersion=clientVersion(document);

export function ClientUpdate({beforeReload,disabled=false}:{beforeReload:()=>boolean;disabled?:boolean}) {
  const [available,setAvailable]=useState(false),[failed,setFailed]=useState(false);
  useEffect(()=>{
    if(available||!loadedVersion)return;
    const controller=new AbortController();let pending=false;
    async function check(){
      if(pending||document.visibilityState==='hidden')return;
      pending=true;
      try {
        const response=await fetch(location.pathname,{cache:'no-store',signal:controller.signal});
        if(!response.ok||!response.headers.get('content-type')?.includes('text/html'))return;
        const version=clientVersion(new DOMParser().parseFromString(await response.text(),'text/html'));
        if(!controller.signal.aborted&&version&&version!==loadedVersion)setAvailable(true);
      } catch { /* An offline check must not interrupt editing. */ }
      finally {pending=false;}
    }
    const timer=setInterval(()=>void check(),60000);
    window.addEventListener('focus',check);document.addEventListener('visibilitychange',check);
    void check();
    return()=>{controller.abort();clearInterval(timer);window.removeEventListener('focus',check);document.removeEventListener('visibilitychange',check);};
  },[available]);
  if(!available)return null;
  return <div className="notice cs-update" role="status"><span>{tr(failed?'Dein Entwurf konnte nicht gesichert werden. Bitte kopiere den Text und speichere offene Dateiänderungen vor dem Neuladen.':'Eine neue Lumen-Version ist verfügbar. Dein Code-Entwurf bleibt beim Aktualisieren erhalten.')}</span><button disabled={disabled} onClick={()=>{if(beforeReload())location.reload();else setFailed(true);}}>{tr('Jetzt aktualisieren')}</button></div>;
}
