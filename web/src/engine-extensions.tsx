import {useEffect, useState} from "react";
import {RefreshCw, Search} from "lucide-react";
import {api} from "./api";
import {tr} from "./i18n";
import "./engine-extensions.css";

type Extension = {name:string; description:string; status:string; source:string; content?:string};
type Inventory = {mcp:Extension[]; plugins:Extension[]|null; skills:Extension[]; issues:string[]};
const labels:Record<string,string> = {configured:"Eingerichtet", disabled:"Ausgeschaltet", approval_required:"Ziel freigeben", auth_required:"Anmeldung nötig", not_granted:"Für Lumen nicht freigegeben", unreadable:"Lässt sich nicht lesen"};
const kinds = [{id:"mcp",title:"MCP",description:"Verbindungen, über die Lumen Werkzeuge deiner Dienste nutzen kann."},
  {id:"plugins",title:"Plugins",description:"Zusätzliche Erweiterungen der OpenCode-Laufzeit."},
  {id:"skills",title:"Skills",description:"Anleitungen, mit denen Lumen seine Werkzeuge sinnvoll einsetzt."}] as const;

export function EngineExtensions({services}:{services:()=>void}) {
  const [data,setData]=useState<Inventory|null>(null),[kind,setKind]=useState<"mcp"|"plugins"|"skills">("mcp"),[query,setQuery]=useState(""),[error,setError]=useState(""),[loading,setLoading]=useState(true),[revision,setRevision]=useState(0);
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);setError("");
    void api<Inventory>("/engine/extensions",undefined,undefined,controller.signal).then(value=>{if(!controller.signal.aborted)setData(value);}).catch(error=>{if(!controller.signal.aborted)setError(error.message);}).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[revision]);
  const rows=data?.[kind],filtered=rows?.filter(row=>(row.name+" "+row.description+" "+row.source).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  return <section className="panel extension-inventory" aria-label={tr("Fähigkeiten und Erweiterungen")}>
    <div className="extension-toolbar"><p>{tr("Auf diesem Server · Die Freigaben für Inhalte und Aktionen gelten weiterhin für jeden Auftrag.")}</p><button disabled={loading} onClick={()=>setRevision(value=>value+1)}><RefreshCw size={16}/>{tr(loading?"Wird geladen …":"Aktualisieren")}</button></div>
    <nav className="extension-tabs" aria-label={tr("Erweiterungsarten")}>{kinds.map(item=><button key={item.id} aria-pressed={kind===item.id} onClick={()=>setKind(item.id)}>{tr(item.title)}{data?.[item.id]&&<span>{data[item.id]!.length}</span>}</button>)}</nav>
    <p className="muted">{tr(kinds.find(item=>item.id===kind)!.description)}</p>
    <label className="extension-search"><Search size={16}/><input type="search" aria-label={tr("Fähigkeiten durchsuchen")} placeholder={tr("Name oder Beschreibung suchen …")} value={query} onChange={event=>setQuery(event.target.value)}/></label>
    {error&&<p role="alert">{error}</p>}
    {data?.issues.map(issue=><p key={issue} role="status">{tr(issue)}</p>)}
    {loading&&!data&&<p role="status">{tr("Fähigkeiten werden ausgelesen …")}</p>}
    {data&&rows===null&&<p role="status">{tr("Die Plugin-Liste konnte nicht ausgelesen werden. Bitte erneut versuchen.")}</p>}
    {filtered?.length===0&&<p role="status">{tr(query?"Keine passenden Einträge.":kind==="plugins"?"Keine zusätzlichen Plugins eingerichtet.":"Keine Einträge eingerichtet.")}</p>}
    <div className="extension-list">{filtered?.map((row,index)=><details key={row.name+index} className="extension-row"><summary><span><strong>{tr(row.name)}</strong><small>{row.source}</small></span><span className="extension-status">{tr(labels[row.status]||"Unbekannt")}</span></summary><p>{tr(row.description)}</p>{row.content&&<pre tabIndex={0} aria-label={tr("Skill-Anleitung")}>{row.content}</pre>}</details>)}</div>
    {kind==="mcp"&&<button className="extension-services" onClick={services}>{tr("Dienstzugänge verwalten")}</button>}
  </section>;
}
