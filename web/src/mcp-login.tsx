import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

type Flow={status:string;url:string|null};
export function MCPLogin({identity,ready,disabled,refresh}:{identity:string;ready:boolean;disabled:boolean;refresh:()=>Promise<void>}) {
  const [flow,setFlow]=useState<Flow|null>(null),[error,setError]=useState(''),[starting,setStarting]=useState(false);
  const pending=flow?.status==='starting'||flow?.status==='waiting';
  useEffect(()=>{
    if(!pending)return;
    const abort=new AbortController();let timer:ReturnType<typeof setTimeout>;
    const load=async()=>{
      try {
        const value=await api<Flow>('/services/mcp/'+identity+'/oauth',undefined,undefined,abort.signal);
        if(abort.signal.aborted)return;
        setFlow(value);
        if(value.status==='ready')await refresh();
        else if(value.status==='starting'||value.status==='waiting')timer=setTimeout(()=>void load(),1000);
      } catch(cause) {if(!abort.signal.aborted){setError((cause as Error).message);setFlow(null);}}
    };
    void load();return()=>{abort.abort();clearTimeout(timer);};
  },[identity,pending]);
  return <div className="remote-mcp-login">
    <button className="secondary" disabled={disabled||starting||pending} onClick={async()=>{
      setStarting(true);setError('');try{setFlow(await api<Flow>('/services/mcp/'+identity+'/oauth',{}));}
      catch(cause){setError((cause as Error).message);}finally{setStarting(false);}
    }}>{tr(ready?'Erneut beim Dienst anmelden':'Beim Dienst anmelden')}</button>
    {flow?.url&&<a className="button" href={flow.url} target="_blank" rel="noopener noreferrer">{tr('Anmeldung öffnen')} ↗</a>}
    {flow&&<p role="status">{tr(({starting:'Anmeldung wird vorbereitet …',waiting:'Schließe die Anmeldung beim Dienst ab.',ready:'MCP-Anmeldung geprüft.',failed:'Anmeldung nicht abgeschlossen. Prüfe die Dienst- und Zielzulassung und versuche es erneut.',expired:'Die Anmeldung ist abgelaufen.',cancelled:'Anmeldung abgebrochen.'} as Record<string,string>)[flow.status]||'Anmeldung bitte erneut starten.')}</p>}
    {error&&<p role="alert">{error}</p>}
  </div>;
}
