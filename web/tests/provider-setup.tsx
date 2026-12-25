import React, {useState} from "react";
import {createRoot} from "react-dom/client";
import {ProviderSetup} from "../src/provider-setup";
import {AppearanceChoice} from "../src/appearance";
import {LanguageSwitch, tr, useLanguage} from "../src/i18n";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "../src/style.css";
import "../src/panorama.css";
import "../src/settings.css";

const vision={provider:"",base_url:"",model:"",has_key:false,configured:false};
const blank={provider:"",base_url:"",model:"",model_name:"",has_key:false,configured:false,verified_at:null as string|null,vision,fallback:vision};
const scenarios={
  empty:blank,
  legacy:{...blank,provider:"opencode",model:"opencode/fixture-zero",model_name:"Saved model",verified_at:"2026-11-04T12:00:00Z"},
  paid:{...blank,provider:"opencode",model:"opencode/fixture-zero",model_name:"Saved model",has_key:true,configured:true,verified_at:"2026-11-04T12:00:00Z"},
  local:{...blank,provider:"ollama",base_url:"https://local-models.test/v1",model:"ollama/fixture-local",model_name:"Local model",configured:true,verified_at:"2026-11-04T12:00:00Z"},
  // An address the administration approved and then withdrew: the saved connection no longer works.
  withdrawn:{...blank,provider:"custom",base_url:"http://10.0.0.5:11434/v1",address_approved:false,model:"custom/fixture-local",model_name:"Local model",configured:true,verified_at:"2026-11-04T12:00:00Z"},
};
const NOT_APPROVED="Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.";
// The origins of the administration, for `?admin=1`.
let origins:{origin:string;host_managed:boolean}[]=[];
type Scenario=keyof typeof scenarios;
let current:Record<string,any>={...blank}, calls:{path:string;method:string;body:Record<string,any>|null}[]=[], verified:boolean[]=[];
// A slow model: the answer to the check on saving (connection or image model) comes after `delay` ms, as the real server would
// send it, and a request that the page ends meanwhile is dropped (`aborted`), so nothing is saved. With `saveFirst` the server
// has saved already when the page ends the request (the answer is lost, the state is kept).
let delay=0, aborted=0, saveFirst=false;
const slowAnswer=(ms:number,signal?:AbortSignal|null)=>new Promise<void>((resolve,reject)=>{
  const timer=setTimeout(resolve,ms);
  signal?.addEventListener("abort",()=>{clearTimeout(timer);aborted++;reject(signal.reason);},{once:true});
});
window.fetch=async(input,init={})=>{
  const path=String(input),method=init.method??"GET",body=init.body?JSON.parse(String(init.body)):null;
  calls.push({path,method,body});
  if((path==="/api/provider/models"||path==="/api/provider/setup")&&body?.provider==="opencode"&&!body.api_key&&!body.base_url&&!current.has_key)
    return new Response(JSON.stringify({detail:"Der anonyme OpenCode-Zugang ist derzeit deaktiviert. Bitte eine eigene KI-Anbindung mit Schlüssel oder freigegebener Anbieteradresse einrichten."}),{status:400,headers:{"Content-Type":"application/json"}});
  if((path==="/api/provider/models"||path==="/api/provider/setup")&&body?.base_url&&current.address_approved===false)
    return new Response(JSON.stringify({detail:NOT_APPROVED}),{status:path.endsWith("models")?403:400,headers:{"Content-Type":"application/json"}});
  let data:unknown;
  if(path==="/api/provider"&&method==="GET") data=current;
  else if(path.startsWith("/api/services/origins")&&method==="GET") data=origins;
  else if(path==="/api/services/origins"&&method==="POST"){
    origins=[...origins.filter(row=>row.origin!==body?.origin),{origin:body?.origin,host_managed:false}];
    if(new URL(current.base_url||"http://none.invalid").origin===body?.origin) current={...current,address_approved:true};
    data={ok:true};
  } else if(path==="/api/services/origins"&&method==="DELETE"){
    origins=origins.filter(row=>row.origin!==body?.origin);
    if(new URL(current.base_url||"http://none.invalid").origin===body?.origin) current={...current,address_approved:false};
    data={ok:true};
  }
  else if(path==="/api/provider/models"&&method==="POST") data=[{id:current.model||`${body.provider}/fixture-zero`,name:"Fixture model · zero cost"}];
  else if(path==="/api/provider/setup"&&method==="POST"){
    const save=()=>{current={...current,provider:body.provider,base_url:body.base_url,model:body.model||`${body.provider}/fixture-zero`,model_name:"Fixture model",has_key:!!body.api_key||current.has_key,configured:true,verified_at:"2026-11-04T12:01:00Z"};};
    if(saveFirst) save();
    if(delay) await slowAnswer(delay,init.signal);
    if(!saveFirst) save();
    data={model:{id:current.model,name:"Fixture model"},models:[]};
  } else if(path==="/api/provider/vision"&&method==="PUT"){
    const save=()=>{current={...current,vision:{provider:body.provider??"",base_url:body.base_url??"",model:body.model,has_key:!!body.api_key||current.vision.has_key,configured:!!body.model}};};
    if(body.model&&saveFirst) save();
    if(body.model&&delay) await slowAnswer(delay,init.signal);
    if(!body.model||!saveFirst) save();
    data=current.vision;
  } else if(path==="/api/provider/fallback/models"&&method==="POST") data=[{id:`${current.provider}/fixture-spare`,name:"Fixture spare"}];
  else if(path==="/api/provider/fallback"&&method==="PUT"){
    const provider=body.use_main?current.provider:body.provider;
    current={...current,fallback:body.model?{provider,base_url:body.base_url??"",model:`${provider}/${body.model.replace(provider+"/","")}`,has_key:true,configured:true}:vision};
    data=current.fallback;
  } else throw Error("Unexpected synthetic provider API route");
  return new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}});
};
function Fixture(){
  useLanguage();
  const [scenario,setScenario]=useState<Scenario>("empty"),[revision,setRevision]=useState(0);
  const select=(value:Scenario)=>{current={...scenarios[value]};origins=value==="withdrawn"?[]:origins;calls=[];verified=[];setScenario(value);setRevision(n=>n+1);};
  (window as any).providerFixture={select,withdraw:()=>{current={...current,address_approved:false};},slow:(ms:number,first=false)=>{delay=ms;saveFirst=first;},state:()=>({calls,verified,aborted,current})};
  return <main className="content settings-content panorama">
    <div className="inline-actions" style={{alignItems:"center",marginBottom:16}}><label>Fixture<select aria-label="Fixture" value={scenario} onChange={e=>select(e.target.value as Scenario)}>{Object.keys(scenarios).map(value=><option key={value}>{value}</option>)}</select></label><LanguageSwitch/><div style={{minWidth:220}}><AppearanceChoice/></div></div>
    <div className="settings-layout">
      <aside className="settings-sidebar"><h2>{tr("Einstellungen")}</h2><nav><button aria-current="page">{tr("KI-Anbindung")}</button></nav></aside>
      <div className="settings-main">
        <div className="settings-breadcrumb">Server / {tr("KI-Anbindung")}</div>
        <header className="settings-heading"><h1>{tr("KI-Anbindung")}</h1></header>
        <div className="settings-page"><ProviderSetup key={revision} admin={new URLSearchParams(location.search).has("admin")} onVerified={value=>verified.push(value)}/></div>
      </div>
    </div>
  </main>;
}
createRoot(document.getElementById("root")!).render(<Fixture/>);
