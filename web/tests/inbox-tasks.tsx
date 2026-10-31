// Generate .task-templates.json from TASK_CATALOG and template(); baseline comparison uses .task-baseline.tsx extracted from git325b8fd web/src/inbox.tsx. Generated files are not shipped.
import React from 'react';
import {createRoot} from 'react-dom/client';
import {InboxTasks} from '../src/inbox-tasks';
import '../src/style.css';import '../src/appearance.css';import '../src/panorama.css';import '../src/inbox.css';
import '@fontsource/dm-sans/latin.css';
const params=new URLSearchParams(location.search),delay=Number(params.get('delay')||200),native=window.fetch.bind(window),calls:any[]=[];
const templates=await (await native('/tests/.task-templates.json')).json();
const rows=[['101','Angebot prüfen','Die Rückmeldung ist bis Freitag nötig.'],['102','Unterlagen vorbereiten','Nutze den neuen Plan.']].map(([id,title,body])=>({id:'10000000-0000-4000-8000-'+id.padStart(12,'0'),operation_id:crypto.randomUUID(),title,body,revision:1,state:'ready',done:false,trashed:false,due:'2026-11-06',source_id:null}));
for(let i=2;i<Math.min(200,Number(params.get('count'))||2);i++)rows.push({...rows[0],id:'10000000-0000-4000-8000-'+String(101+i).padStart(12,'0'),operation_id:crypto.randomUUID(),title:'Zusatzaufgabe '+i,body:('Langer Prüftext '+i+'\n').repeat(300)});
const entries=new Map();
let contentFailure=params.has('content-failure');
const timing=document.createElement('output');timing.id='fixture-timing';timing.hidden=true;document.body.append(timing);
const timings:any[]=[];let started=0,expected='';
document.addEventListener('click',e=>{const button=(e.target as Element).closest('.inbox-message');if(!button)return;const row=rows.find(r=>button.textContent?.includes(r.title));if(row){started=performance.now();expected=row.body;}},true);
new MutationObserver(()=>{if(started&&document.querySelector('.inbox-body')?.textContent===expected){timings.push(performance.now()-started);timing.textContent=JSON.stringify(timings);started=0;}}).observe(document.getElementById('root')!,{subtree:true,childList:true,characterData:true});

window.fetch=async(input:any,init:any={})=>{
 const url=new URL(typeof input==='string'?input:input.url,location.origin),path=url.pathname,method=init.method||'GET',body=JSON.parse(init.body||'{}');
 calls.push({path,method,body,at:performance.now()});document.getElementById('fixture-log')!.textContent=JSON.stringify(calls);
 await new Promise(resolve=>setTimeout(resolve,delay));
 const response=(value:any)=>new Response(JSON.stringify(value),{headers:{'content-type':'application/json'}});
 if(path==='/api/inbox/projects')return response([]);
 if(path==='/api/inbox/task-templates')return response(url.searchParams.get('identity')?templates.plans[url.searchParams.get('identity')!]:templates.catalog);
 if(path==='/api/code-library/capabilities')return native('/tests/task-automation-catalog.json');
 if(path==='/api/code-library/clock-preview')return response({next_runs:['2030-01-01T08:00:00Z']});
 if(path==='/api/code-library/content/preview')return response({groups:body.blocks.map((b:any)=>({kind:b.kind,project_id:null,items:rows.filter(r=>!r.done).map(r=>({id:r.id,title:r.title}))})),projects:{},since:null,until:new Date().toISOString(),writes:false});
 if(path==='/api/inbox/task-automations'){const entry={id:body.id,title:body.name,kind:'automation',definition:{flow:JSON.stringify(body.plan),assistant_policy:body.policy},revision:1,manual_blocks:true,archived:false};entries.set(entry.id,entry);return response(entry);}
 if(path.startsWith('/api/code-library/')){if(path.endsWith('block-runs'))return response([]);if(path.endsWith('block-trigger'))return response({enabled:false,revision:1,entry_revision:1});return response(entries.get(path.split('/')[3]));}
 if(path==='/api/inbox/tasks'){
  if(method==='POST'){const row={...rows[0],...body,id:crypto.randomUUID(),revision:1,done:false,trashed:false};rows.unshift(row);return response(row);}
  const status=url.searchParams.get('status'),search=(url.searchParams.get('search')||'').trim().toLowerCase(),trash=url.searchParams.get('trash')==='true',today=url.searchParams.get('on')||'';
  return response({items:rows.filter(r=>r.trashed===trash&&(!status||status==='all'||(status==='done'?r.done:!r.done&&(status!=='due'||!!r.due&&r.due<=today)))&&r.title.toLowerCase().includes(search)).map(({body,...r})=>r),next:null});
 }
 const row=rows.find(r=>path.includes(r.id));
 if(row){if(path.endsWith('/content')){if(contentFailure){contentFailure=false;return new Response(JSON.stringify({detail:'Inhalt vorübergehend nicht verfügbar.'}),{status:503});}return response({body:row.body});}if(method==='PATCH'||method==='PUT'){if(params.has('fail'))return new Response(JSON.stringify({detail:'Testkonflikt'}),{status:409});Object.assign(row,body,{revision:row.revision+1});}return response(row);}
 throw Error('Unexpected '+path);
};
document.documentElement.dataset.theme=params.get('theme')||'graphite';
const baselineModule='./.task-baseline.tsx';
const Component=params.has('baseline')?(await import(/* @vite-ignore */ baselineModule)).InboxTasks:InboxTasks;
createRoot(document.getElementById('root')!).render(<main className="panorama" style={{padding:24,maxWidth:1280,margin:'auto'}}><div className="inbox-app"><section className="li-stage"><Component canCreate={!params.has('readonly')} onDirty={()=>{}} onContext={()=>{}}/></section></div></main>);
