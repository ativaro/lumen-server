import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';

export type MCPSource={kind:'mcp';connection_id:string;tool:string;arguments:Record<string,unknown>};
type Service={id:string;title:string;enabled:boolean;allow_tools:boolean;project_ids:string[]};
type Tool={name:string;description?:string;inputSchema:{properties?:Record<string,unknown>;required?:string[]}};

export function WatchMCPSources({projectId,value,change}:{projectId:string;value:MCPSource[];change:(value:MCPSource[])=>void}){
  const [services,setServices]=useState<Service[]>([]),[service,setService]=useState(''),[tools,setTools]=useState<Tool[]>([]),[tool,setTool]=useState('');
  const [parameters,setParameters]=useState('{}'),[error,setError]=useState(''),[busy,setBusy]=useState(false),[opened,setOpened]=useState(false);
  useEffect(()=>{if(!opened)return;const c=new AbortController();void api<Service[]>(`/projects/${projectId}/watch/source-options?kind=services`,undefined,undefined,c.signal)
    .then(rows=>{if(!c.signal.aborted)setServices(rows);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[opened,projectId]);
  useEffect(()=>{
    setTools([]);setTool('');setParameters('{}');if(!service){setBusy(false);return;}
    const c=new AbortController();setBusy(true);setError('');
    void api<Tool[]>(`/projects/${projectId}/watch/mcp/${service}/tools`,undefined,undefined,c.signal)
      .then(rows=>{if(!c.signal.aborted)setTools(rows);}).catch(e=>{if(!c.signal.aborted)setError(e.message);})
      .finally(()=>{if(!c.signal.aborted)setBusy(false);});return()=>c.abort();
  },[service,projectId]);
  const selected=tools.find(t=>t.name===tool);
  let args:Record<string,unknown>|null=null;
  try{const parsed=JSON.parse(parameters);if(parsed&&typeof parsed==='object'&&!Array.isArray(parsed))args=parsed;}catch{}
  const eligible=services.filter(s=>s.enabled&&s.allow_tools&&s.project_ids.includes(projectId));
  return <details className="watch-external" onToggle={event=>setOpened(event.currentTarget.open)}><summary>{tr('Einen Dienst beobachten')}</summary>
    <p>{tr('Wähle eine bestehende Projektfreigabe und ein lesendes MCP-Werkzeug. Die Beobachtung führt keine anderen Dienstwerkzeuge aus. Eine abgelaufene Vault-Freigabe stoppt den Zugriff.')}</p>
    <a href="?app=settings&section=connections">{tr('Dienstverbindungen einrichten')}</a>
    {error&&<p className="error" role="alert">{error}</p>}
    {value.map((s,i)=><div className="watch-actions" key={i}><span>{services.find(v=>v.id===s.connection_id)?.title||tr('Verbindung nicht verfügbar')} · {s.tool}</span><button type="button" onClick={()=>change(value.filter((_,n)=>n!==i))}>{tr('Entfernen')}</button></div>)}
    <label>{tr('Freigegebener Dienst')}<select value={service} onChange={e=>setService(e.target.value)}><option value="">{tr('Bitte auswählen')}</option>{eligible.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
    <label>{tr('Lesewerkzeug')}<select value={tool} disabled={!service||busy} onChange={e=>{setTool(e.target.value);setParameters('{}');}}><option value="">{tr(busy?'Wird geladen …':'Bitte auswählen')}</option>{tools.map(t=><option key={t.name} value={t.name}>{t.name}</option>)}</select></label>
    {service&&!busy&&!tools.length&&!error&&<p>{tr('Dieser Dienst bietet keine ausdrücklich lesenden Werkzeuge an.')}</p>}
    {selected?.description&&<p>{selected.description}</p>}
    {!!selected&&!!Object.keys(selected.inputSchema.properties||{}).length&&<label>{tr('Werkzeugparameter (JSON)')}<textarea rows={3} value={parameters} maxLength={8000} onChange={e=>setParameters(e.target.value)}/><small>{tr('Erforderliche Felder')}: {(selected.inputSchema.required||[]).join(', ')||'–'}</small></label>}
    {!args&&<p role="alert">{tr('Bitte ein gültiges JSON-Objekt als Werkzeugparameter eingeben.')}</p>}
    <button type="button" disabled={!selected||!args||busy} onClick={()=>{const next:MCPSource={kind:'mcp',connection_id:service,tool,arguments:args!};if(!value.some(v=>JSON.stringify(v)===JSON.stringify(next)))change([...value,next]);}}>{tr('Lesewerkzeug hinzufügen')}</button>
  </details>;
}
