import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

type Choice={id:string;title:string;config?:Record<string,any>};
export function EventChoice({value,change,onPending}:{value:Record<string,any>;change:(source:Record<string,any>)=>void;onPending:(pending:boolean)=>void}){
  const trigger=value.trigger,service=trigger.kind==='service',account=trigger.service_id||'';
  const [choices,setChoices]=useState<Choice[]>([]),[services,setServices]=useState<Choice[]>([]);
  const [error,setError]=useState(''),[retry,setRetry]=useState(0),[loading,setLoading]=useState(true);
  const sample=service?trigger.sample_id:value.ref?.id;
  useEffect(()=>{
    const c=new AbortController();
    setChoices([]);setLoading(true);setError('');onPending(true);
    const base='/code-library/event-sources?category='+trigger.kind;
    Promise.all([service?api<{items:Choice[]}>(base,undefined,undefined,c.signal):null,
      service&&!account?null:api<{items:Choice[]}>(base+(service?'&account_id='+encodeURIComponent(account):trigger.project_id?'&project_id='+encodeURIComponent(trigger.project_id):''),undefined,undefined,c.signal)])
      .then(([services,page])=>{if(!c.signal.aborted){setServices(services?.items||[]);setChoices(page?.items||[]);}})
      .catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setLoading(false);});
    return()=>c.abort();
  },[service,account,trigger.project_id,retry]);
  useEffect(()=>{onPending(!sample||!choices.some(row=>row.id===sample)||!!error);},[sample,choices,error]);
  return <>
    {service&&<label>{tr('Dienst')}<select value={account} onChange={e=>change({...value,trigger:{kind:'service',service_id:e.target.value}})}>
      <option value="">{tr('Dienst auswählen')}</option>{services.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>}
    {(!service||account)&&<label>{tr(service?'Beispielereignis':'Beispielnotiz')}<select value={sample||''} onChange={e=>{
      const selected=choices.find(row=>row.id===e.target.value)?.config;
      if(selected)change({...value,...selected,trigger:{...selected.trigger,...(!service?{event:trigger.event||'changed'}:{})}});
    }}><option value="" disabled>{tr('Beispiel wählen')}</option>{choices.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>}
    {!error&&!loading&&!choices.length&&(!service||account||!services.length)&&<p className="muted" role="status">{tr(service?'Kein freigegebenes Dienstereignis verfügbar.':'Keine freigegebene Beispielnotiz verfügbar.')}</p>}
    {error&&<p role="alert">{error} <button type="button" onClick={()=>setRetry(n=>n+1)}>{tr('Neu laden')}</button></p>}
  </>;
}
