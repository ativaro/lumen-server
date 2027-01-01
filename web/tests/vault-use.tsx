import React from 'react'; import {createRoot} from 'react-dom/client';
import {VaultRequestPrompt,VaultRequestContent} from '../src/vault-request-prompt';
import {VaultAssistant, type VaultUseRequest} from '../src/vault-assistant';
import {VaultSession} from '../src/vault-crypto';
import '@fontsource/dm-sans/400.css'; import '@fontsource/dm-sans/600.css';
import '../src/style.css'; import '../src/vault.css'; import '../src/appearance.css'; import '../src/panorama.css';
const user='f10a2026-1022-4000-8000-000000000001',version='f10a2026-1022-4000-8000-000000000002';
const row:VaultUseRequest={id:'f10a2026-1022-4000-8000-000000000029',scope:'personal',version_id:version,entry_id:'f10a2026-1022-4000-8000-000000000003',title:'Lumen Vault Werkzeugtest',origin:'http://synthetic-service.invalid:8123',action:{kind:'http',requests:[{method:'POST',path:'/rpc',body:{method:'session.login',params:{user:'{{username}}',password:'{{password}}'}},capture_token:'/result/token'},{method:'GET',path:'/status',body:null}]},reason:'Den Zustand des Dienstes lesen.',state:'pending',expired:false,target_approval_required:true,can_approve_target:true};
const params=new URLSearchParams(location.search),mode=params.get('mode'),mcp=params.get('mcp')==='1';
if(mcp){row.origin='https://synthetic-mcp.invalid';row.action={kind:'mcp',title:'Lumen Synthetic MCP',path:'/mcp',connection_id:row.id,revision:0};row.reason='Die Dienstwerkzeuge für meine Aufträge verwenden.';}
if(params.get('shared')==='1')row.scope='shared/f10a2026-1022-4000-8000-000000000099';
const counters={origins:0,approve:0,versions:0,loads:0,secretReads:0,get:0};let lastCredentials:Record<string,string>|null=null, lastDelays:unknown=null, envelopeValid=false,workerArgs:unknown[]=[];
let freshPatch:Partial<VaultUseRequest>|null=null;
let failMetadata=false;
const session=new VaultSession();await session.create('synthetic vault password','Synthetic Vault');
row.entry_id=session.put(null,{Title:row.title,UserName:mcp?'':'test-user',LumenType:mcp?'token':'login',Password:'only-in-synthetic-vault',URL:row.origin,LumenHttpEnabled:'1'});
const encrypted=await session.save(),bundle=await session.credentials();
const sha=[...new Uint8Array(await crypto.subtle.digest('SHA-256',encrypted))].map(v=>v.toString(16).padStart(2,'0')).join('');
(window as any).webkit={messageHandlers:{lumenVaultUnlock:{postMessage:async(message:any)=>message.operation==='status'?{available:true,enrolled:true}:(counters.loads++,bundle)}}};
window.fetch=async(input:any,init:any={})=>{
  const path=String(input),json=(value:any)=>new Response(JSON.stringify(value),{headers:{'Content-Type':'application/json'}});
  if(failMetadata&&(path==='/api/vault/assistant/requests'||(path==='/api/vault/assistant/catalogue'&&init.method!=='PUT')))return new Response(JSON.stringify({detail:'Synthetic metadata unavailable.'}),{status:503,headers:{'Content-Type':'application/json'}});
  if(path==='/api/services/origins') {const body=JSON.parse(init.body);if(init.method!=='POST'||!row.can_approve_target||body.origin!==row.origin||!body.allow_plaintext)throw Error('unsafe origin approval');counters.origins++;row.target_approval_required=false;return json({ok:true});}
  if(path==='/api/vault/assistant/catalogue')return json(init.method==='PUT'?{ok:true}:[{scope:'personal',version_id:version,stale:false,entries:[{id:row.entry_id,title:row.title,kind:'login',origin:row.origin}]}]);
  if(path==='/api/vault/assistant/requests')return json([row]);
  if(path===`/api/vault/assistant/requests/${row.id}`) {counters.get++;return json({...row,...freshPatch});}
  if(path===(mcp?`/api/services/mcp/requests/${row.id}/approve`:`/api/vault/assistant/requests/${row.id}/approve`)) {counters.approve++;if(row.target_approval_required)throw Error('blocked target attempted');const body=JSON.parse(init.body);lastDelays=body.confirmed_delays??null;envelopeValid=Object.keys(body).sort().join(',')==='origin,token_secret,url'&&body.origin===row.origin&&body.url===row.origin+'/mcp'&&body.token_secret===(mode==='native'?'only-in-synthetic-vault':'synthetic');if(params.get('fail')==='1')return new Response(JSON.stringify({detail:'Synthetic approval declined.'}),{status:409,headers:{'Content-Type':'application/json'}});return json({ok:true});}
  if(path===`/api/vault/assistant/requests/${row.id}/decline`) {row.state='declined';return json({ok:true});}
  if(path==='/api/vault/personal/versions') {counters.versions++;return json([{id:version,current:true,sha256:sha,size:encrypted.byteLength,created:new Date().toISOString()}]);}
  if(path===`/api/vault/personal/versions/${version}/content`)return new Response(encrypted.slice(0));
  if(path==='/api/vault/unlock-requests')return json([]);
  if(path==='/api/vault/shared')return json([]);
  throw Error('unexpected fetch '+path);
};
const fakeWorker={call:async(operation:string,...args:unknown[])=>{if(operation==='catalogue'||operation==='deleted')return[];if(operation==='httpCredentials'){counters.secretReads++;return lastCredentials={auth:'login',username:'test-user',password:'synthetic'};}if(operation==='mcpCredentials'){counters.secretReads++;workerArgs=args;return lastCredentials={origin:row.origin,url:row.origin+'/mcp',token_secret:'synthetic'};}throw Error(operation);}};
const root=createRoot(document.getElementById('root')!);
if(mode==='native')row.can_approve_target=false;
if(params.get('ready')==='1')row.target_approval_required=false;
if(params.get('flow')==='1')row.action={kind:'http',requests:[
 {method:'POST',path:'/session/start',body:{client_id:row.origin},capture_values:{flow:'/flow_id'}},
 {method:'POST',path:'/session/{flow}',body:{username:{$vault:'username'},password:{$vault:'password'}},capture_values:{authorization:'/code'}},
 {method:'POST',path:'/session/token',encoding:'form_urlencoded',body:{grant_type:'authorization_code',code:{$response:'authorization'}},capture_token:'/access_token'},
 {method:'GET',path:'/status',body:null}
]};
// Timed plan: the second step waits; approval must acknowledge exactly [0,1500].
if(params.get('delay')==='1'&&row.action.kind==='http')row.action.requests=row.action.requests.map((step,index)=>index===1?{...step,delay_before_ms:1500}:step);
function render(){
 root.render(<main className="panorama" style={{padding:24,maxWidth:760,margin:'auto'}}><h1>Lumen Vault</h1>{mode==='assistant'?<VaultAssistant scope="personal" requestId={row.id} worker={fakeWorker as any} version={version} revision={0} busy={false} signal={new AbortController().signal} isCurrent={()=>true}/>:mode==='native'?<VaultRequestContent userId={user} request={{...row}} persistentUnlock={false} refresh={async()=>render()}/>:<VaultRequestPrompt userId={user} unlockedScope={null}/>}</main>);
}
(window as any).useFixture={patch:(value:Partial<VaultUseRequest>)=>Object.assign(row,value),failMetadata:(value:boolean)=>{failMetadata=value;},fresh:(value:Partial<VaultUseRequest>)=>{freshPatch=value;},render,status:()=>({...counters,delays:lastDelays,cleared:lastCredentials&&Object.values(lastCredentials).every(v=>v===''),envelopeValid,workerArgs})};render();
