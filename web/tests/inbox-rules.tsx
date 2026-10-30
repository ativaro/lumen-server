// Generate tests/.inbox-rules-capabilities.json from server.code_blocks.capabilities and .inbox-templates.json {catalog:CATALOG,plans:{id:template(id)}} from server.inbox_automation_templates before serving.
import React from 'react';
import {createRoot} from 'react-dom/client';
import {InboxRules} from '../src/inbox-rules';
import '../src/style.css';import '../src/appearance.css';import '../src/panorama.css';import '../src/inbox.css';
import '@fontsource/dm-sans/latin.css';
const account='10000000-0000-4000-8000-000000000001',mail='10000000-0000-4000-8000-000000000002';
const catalog=await (await fetch('/tests/.inbox-rules-capabilities.json')).json();
const templates=await (await fetch('/tests/.inbox-templates.json')).json();
const log=document.createElement('pre');log.id='fixture-log';log.hidden=true;document.body.append(log);const calls:any[]=[];
const entries=new Map<string,any>(),runs=new Map<string,any[]>(),triggers=new Map<string,any>();
const response=(value:any)=>new Response(JSON.stringify(value),{headers:{'content-type':'application/json'}});
window.fetch=async(input:any,init?:RequestInit)=>{
 const url=new URL(typeof input==='string'?input:input.url,location.origin),path=url.pathname,body=typeof init?.body==='string'?JSON.parse(init.body):{},method=init?.method||'GET';
 calls.push({path,method,body});log.textContent=JSON.stringify(calls);
 if(path==='/api/inbox/rule-templates')return response(url.searchParams.get('identity')?templates.plans[url.searchParams.get('identity')!]:templates.catalog);
 if(path==='/api/code-library/capabilities')return response(catalog);
 if(path==='/api/inbox/projects')return response([]);
 if(path==='/api/code-library/event-sources'&&url.searchParams.get('category')==='calendar')return response({items:url.searchParams.get('calendar_id')?[{id:'meeting:2030-01-01T09:00:00Z',title:'Projektgespräch',config:{trigger:{sample:{uid:'meeting',start:'2030-01-01T09:00:00Z'}}}}]:[{id:account,title:'Lumen Kalender'}]});
 if(path==='/api/code-library/event-sources')return response({items:!url.searchParams.get('account_id')?[{id:account,title:'Synthetisches Postfach'}]:!url.searchParams.get('mailbox')?[{id:'INBOX',title:'Posteingang'},{id:'QXJjaGl2',title:'Archiv'}]:[{id:'12',title:'Mara · Offerte',config:{trigger:{sample:{uid:12,validity:'9'}}}}]});
 if(path==='/api/inbox/rules'&&method==='POST'){
  const entry={id:body.id,revision:1,title:body.name,kind:'automation',definition:{flow:JSON.stringify(body.plan),...(body.policy?{assistant_policy:body.policy}:{})},archived:false,favorite:false,description:'',project_id:null,manual_blocks:true};
  entries.set(entry.id,entry);runs.set(entry.id,[]);triggers.set(entry.id,{entry_id:entry.id,entry_revision:1,revision:1,enabled:false,test_run_id:null,daily_budget:24,max_parallel:1});return response(entry);
 }
 if(path==='/api/inbox/rules'||path==='/api/code-library')return response({items:[...entries.values()].filter(e=>e.archived===(url.searchParams.get('archived')==='true')&&url.searchParams.get('kind')!=='tool'),next:null});
 const parts=path.split('/'),id=parts[path.startsWith('/api/inbox/rules/')?4:3],entry=entries.get(id),action=parts[4];
 if(path.startsWith('/api/code-library/')||path.startsWith('/api/inbox/rules/')){
  if(action==='block-preview')return response({labels:JSON.parse(entry.definition.flow).nodes.map((n:any)=>n.kind==='manual'?'Mara · Offerte':n.kind==='mail_action'?JSON.parse(n.config).label||n.title:n.title),writes:false});
  if(action==='block-runs'){
   if(method==='POST'){
    const run={id:crypto.randomUUID(),revision:1,entry_revision:entry.revision,state:'completed',testing:body.testing,cursor:2,value:{plan:JSON.parse(entry.definition.flow),text:'Test ohne Mailänderung',steps:JSON.parse(entry.definition.flow).nodes.map(()=>({state:'completed',input:'Synthetische Mail',output:'Test',error:''}))}};
    runs.set(id,[run]);triggers.get(id).test_run_id=run.id;return response(run);
   }return response(runs.get(id)||[]);
  }
  if(action==='block-trigger'){if(method==='PATCH'){triggers.set(id,{...triggers.get(id),...body,revision:triggers.get(id).revision+1});}return response(triggers.get(id));}
  if(method==='PUT'){entries.set(id,{...entry,...body,revision:entry.revision+1});triggers.set(id,{...triggers.get(id),enabled:false,test_run_id:null,entry_revision:entry.revision+1});return response(entries.get(id));}
  return response(entry);
 }
 throw Error('Unexpected fixture request '+method+' '+path);
};
document.documentElement.dataset.theme='graphite';
createRoot(document.getElementById('root')!).render(<main className="panorama" style={{maxWidth:1280,padding:24,margin:'auto'}}><InboxRules initialTemplate={new URLSearchParams(location.search).get('template')||undefined} accounts={[{id:account,title:'Synthetisches Postfach',address:'own@example.test'}]} canCreate onDirty={()=>{}} onContext={()=>{}}/></main>);
