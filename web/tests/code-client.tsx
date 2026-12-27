import {useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {CodeProject,type CodeDraft} from '../src/code-project';
import {CodeLibrary} from '../src/code-library';
import {clearCodeDrafts} from '../src/code-drafts';
import type {Entry} from '../src/code-library';
import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';

if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(location.origin))throw Error('Local synthetic fixture only');
const entry={id:'11111111-1111-4111-8111-111111111111',kind:'code',title:'Client-Aktualisierung prüfen',description:'Synthetische Prüfung',definition:{},revision:1} as Entry;
const session={id:'ses_fixture',title:'Bestehendes Gespräch',time:{created:1,updated:1}};
const original=window.fetch.bind(window);
let sent=0,serverMode='build',target='';
// `?engine`: a server that is still downloading OpenCode, and a project without a conversation yet (`=old`: with one).
// It takes a conversation and its messages at once; a message waits in its queue until the program is there.
const fresh=new URLSearchParams(location.search).has('engine'),old=new URLSearchParams(location.search).get('engine')==='old';let downloading=fresh,opened=0;const prompts:{prompt:string;session_id:string}[]=[];
const made={id:'ses_new',title:'Neues Gespräch',time:{created:2,updated:2}};
let turn:{id:string;session_id:string;mode:string;prompt:string;created:string;stopped?:boolean}|null=null;
const turnRow=()=>turn&&{...turn,kind:'assistant',target:'server',revision:turn.stopped?3:downloading?1:2,state:turn.stopped?'cancelled':downloading?'queued':'completed'};
// Each such page starts without the draft of the one before.
if(fresh){const language=localStorage.getItem('lumen-language');localStorage.clear();sessionStorage.clear();if(language)localStorage.setItem('lumen-language',language);}
Object.assign(window,{engineFixture:{arrive:()=>{downloading=false;},asked:()=>({opened,prompts,stopped:!!turn?.stopped})}});
const streams=new Set<ReadableStreamDefaultController<Uint8Array>>();let streamed='Das bestehende Gespräch bleibt erhalten.';let fullReads=0,partReads=0;
function streamText(){let index=0;const text='Direkt gestreamt: Text, Werkzeugstatus und Ergebnis bleiben im Gespräch.';streamed='';const timer=setInterval(()=>{streamed=text.slice(0,++index);const data='data: '+JSON.stringify({id:'evt_'+index,type:'message.part.delta',properties:{sessionID:session.id,messageID:'msg_fixture',partID:'part_fixture',field:'text',delta:text[index-1]}})+'\n\n';for(const stream of streams)stream.enqueue(new TextEncoder().encode(data));if(index>=text.length)clearInterval(timer);},30);}
let gitReport:any={available:true,remote:'https://git.example.invalid/demo/app.git',push_remote:'https://git.example.invalid/demo/app.git',credentials_in_url:false,head:'a'.repeat(40),branch:'main',default_branch:'origin/main',branches:['main','origin/main'],dirty:true};
window.fetch=async(input,init={})=>{
 const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,location.origin),path=url.pathname;
 if(!path.startsWith('/api/'))return original(input,init);
 if(fresh&&path==='/api/health')return Response.json({worker:true,...(downloading&&{engine:{percent:42}})});
 if(fresh&&path.endsWith('/engine/session')){if(init.method!=='POST')return Response.json([...(opened?[made]:[]),...(old?[session]:[])]);opened++;return Response.json(made);}
 if(fresh&&path.includes('/engine/session/ses_new/message'))return Response.json([]);
 if(fresh&&path.endsWith('/runtime/turns')){if(init.method!=='POST')return Response.json({items:turn?[turnRow()]:[]});const body=JSON.parse(String(init.body));prompts.push({prompt:body.prompt,session_id:body.session_id});turn={id:'task_fixture',session_id:body.session_id,mode:body.mode,prompt:body.prompt,created:new Date().toISOString()};return Response.json(turnRow());}
 if(fresh&&path.endsWith('/runtime/turns/stop')){if(turn)turn.stopped=true;return Response.json({cancelled:1});}
 if(fresh&&path==='/api/tasks/task_fixture')return Response.json(turnRow());
 if(path==='/api/project-collections')return Response.json({items:[],next_offset:null});
 if(path==='/api/code-library/'+entry.id)return Response.json(entry);
 if(path==='/api/code-library')return Response.json({items:[entry],next:null});
 if(path.endsWith('/runtime/git')){const body=JSON.parse(String(init.body));if(body.operation==='branch')gitReport={...gitReport,branch:body.branch};
  if(body.operation==='review')gitReport={...gitReport,tree:'b'.repeat(40),diff:'diff --git a/main.ts b/main.ts\n-const value = 1;\n+const value = 2;\n',diff_truncated:false,author_name:'Lumen',author_email:'code@lumen.invalid'};
  if(body.operation==='commit'){delete gitReport.tree;delete gitReport.diff;gitReport={...gitReport,head:'c'.repeat(40),dirty:false,committed:true};}
  if(body.operation==='pr_inspect')gitReport={...gitReport,pull_request:gitReport.pull_request||null};
  if(body.operation==='pr_create')gitReport={...gitReport,pull_request:{number:1,url:'https://git.example.invalid/demo/app/pulls/1',state:'open',title:body.title,head:gitReport.head,base:body.base,created:true,feedback:[{author:'reviewer',body:'Bitte den Randfall ergänzen.',state:'comment'}]}};
  if(body.operation==='remote')gitReport={...gitReport,push_remote:body.remote};
  if(body.operation==='prepare_push')gitReport={...gitReport,push:{remote:gitReport.push_remote,branch:gitReport.branch,head:gitReport.head,remote_head:''}};
  if(body.operation==='push'){delete gitReport.push;gitReport={...gitReport,pushed:true};}
  return Response.json({id:'git_fixture'});}
 if(path.endsWith('/runtime/jobs/git_fixture'))return Response.json({output:JSON.stringify(gitReport),offset:JSON.stringify(gitReport).length,more:false,exit_code:0});
 if(path.endsWith('/runtime/models'))return Response.json({selected:'synthetic/model',provider:'synthetic',items:[{id:'synthetic/model',name:'Testmodell'},{id:'synthetic/alternative',name:'Alternatives Testmodell'}]});
 if(path.endsWith('/runtime/evidence'))return Response.json({current:'a'.repeat(64)});
 if(path.endsWith('/runtime/status'))return Response.json({head:'a'.repeat(40),changes:false,preview_port:null,mode:serverMode});
 if(path.endsWith('/runtime/execution/check'))return Response.json({target:'builder',ready:true,checks:{system:true,shell:true,directory:true,owner:true,private:true,writable:true},free_bytes:34359738368,tools:['python3','git','node','npm']});
 if(path.endsWith('/runtime/execution')){if(init.method==='POST')target=JSON.parse(String(init.body)).target;return Response.json({target,available:!target||target==='builder',items:[{id:'builder',title:'Prüfrechner',kind:'ssh'}]});}
 if(path.endsWith('/runtime/open'))return Response.json({ready:true});
 if(path.endsWith('/events'))return new Response(new ReadableStream({start(controller){streams.add(controller);controller.enqueue(new TextEncoder().encode('data: {"type":"ready"}\n\n'));init.signal?.addEventListener('abort',()=>{streams.delete(controller);try{controller.close();}catch{}},{once:true});}}),{headers:{'Content-Type':'text/event-stream'}});
 if(path.endsWith('/engine/session'))return Response.json([session]);
 if(path.endsWith('/message/msg_fixture')){partReads++;return Response.json({info:{id:'msg_fixture',role:'assistant',time:{created:1}},parts:[{id:'part_fixture',type:'text',text:streamed}]});}
 if(path.endsWith('/message')){fullReads++;return Response.json([{info:{id:'msg_fixture',role:'assistant',time:{created:1}},parts:[{id:'part_fixture',type:'text',text:streamed}]}]);}
 if(path.endsWith('/engine/permission')||path.endsWith('/engine/question'))return Response.json([]);
 if(path.endsWith('/runtime/turns')){if(init.method==='POST'){sent++;return Response.json({id:'task_fixture',state:'completed'});}return Response.json({items:[]});}
 if(path.endsWith('/runtime/tree'))return Response.json({items:[{name:'main.ts',directory:false,size:23}]});
 if(path.endsWith('/runtime/file'))return new Response('export const value = 1;\n',{headers:{ETag:'original'}});
 if(path.endsWith('/applications')||path.endsWith('/runtime/jobs'))return Response.json({items:[]});
 if(path.endsWith('/runtime/mode')){serverMode=JSON.parse(String(init.body)).mode;return Response.json({mode:serverMode});}
 return Response.json({detail:'Unexpected fixture request: '+path},{status:404});
};
function Fixture(){
 const [user,setUser]=useState('alice'),[online,setOnline]=useState(true),[checks,setChecks]=useState('');
 const drafts=useRef(new Map<string,CodeDraft>());
 return <main style={{padding:24}}><header className="inline-actions"><strong>Isolierte Client-Prüfung</strong><button onClick={()=>{serverMode='build';drafts.current.clear();setOnline(false);}}>Sitzung ablaufen lassen</button><button onClick={()=>setOnline(true)}>Wieder anmelden</button><button onClick={()=>{clearCodeDrafts(user);drafts.current.clear();setOnline(false);}}>Explizit abmelden</button><button onClick={()=>{drafts.current.clear();setUser(user==='alice'?'bob':'alice');setOnline(true);}}>Konto wechseln</button><button onClick={streamText}>Text streamen</button><button onClick={()=>setChecks(JSON.stringify({fullReads,partReads}))}>Stream-Lesezugriffe</button><button onClick={()=>{for(const stream of streams)stream.close();streams.clear();}}>Stream trennen</button><button onClick={()=>setChecks('Gesendet: '+String(sent))}>Gesendete Aufträge prüfen</button><label>Theme <select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','glass','atelier','midnight'].map(t=><option key={t}>{t}</option>)}</select></label></header><output aria-label="Prüfresultat">{checks}</output>{online?new URLSearchParams(location.search).has('library')?<CodeLibrary key={user} userId={user} initialId={entry.id} onSelect={()=>{}} onDirty={()=>{}} openTask={()=>{}} go={()=>{}}/>:<CodeProject key={user} userId={user} entry={entry} back={()=>{}} details={()=>{}} openTask={()=>{}} onDirty={()=>{}} select={()=>{}} create={()=>{}} drafts={drafts.current}/>:<p>Anmeldung erforderlich.</p>}</main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
