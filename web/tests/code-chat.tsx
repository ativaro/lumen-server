import {useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {CodeProject,type CodeDraft,type CodeModels} from '../src/code-project';
import {CodeChat,type CodeMessage} from '../src/code-chat';
import {PublishedCodeApp} from '../src/code-app-use';
import type {Entry} from '../src/code-library';
import {changeAccount} from '../src/account-request';
import {LanguageSwitch,useLanguage} from '../src/i18n';
import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';

if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(location.origin))throw Error('Local synthetic fixture only');
changeAccount('fixture-user');
const entry={id:'11111111-1111-4111-8111-111111111111',kind:'code',title:'Vier gewinnt weiterentwickeln',description:'Synthetische Chatprüfung',definition:{},revision:1} as Entry;
const second={...entry,id:'22222222-2222-4222-8222-222222222222',title:'Notiz-App weiterentwickeln'};
const session={id:'ses_fixture',title:'Eine Idee wird zur App',time:{created:Date.now(),updated:Date.now()}};
let messages:CodeMessage[]=Array.from({length:8},(_,i)=>({info:{id:'msg_history'+i,role:i%2?'assistant':'user',parentID:i%2?'msg_history'+(i-1):undefined,time:{created:Date.now()-600000+i*1000}},parts:[{id:'prt_history'+i,type:'text',text:i%2?'Die Änderung ist vorbereitet.\n\n'+('Ein gut lesbarer Absatz mit dem Ergebnis.\n\n').repeat(6):'Bitte verbessere das Spiel, Schritt '+(i/2+1)+'.'}]}));
let task:any=null,questions:any[]=[],failures=0,configured=false,changed=false,denied=false,proofCase='missing',activeTarget='',probeCase='ready';
let modelFailures=new URLSearchParams(location.search).has('model-failure')?1:0;
let openFailures=new URLSearchParams(location.search).has('open-failure')?1:0;
let delayedUser:CodeMessage|null=null;
Object.assign(window,{codeWrites:0,modelReads:0});
let uploadFixture:any=null,uploadCount=0;
// `?fresh`: a project without a folder yet. Saved Git accesses and file writes are recorded for the checks.
let folderCreated=!new URLSearchParams(location.search).has('fresh'),gitAccess:{origin:string;username:string}[]=[];
Object.assign(window,{createBody:null,fileWrites:[]});
// The one file that is there from the start: whoever writes it names the state they saw of it.
let indexFile={etag:'b'.repeat(64),text:'<!doctype html><title>Vier gewinnt</title>'},indexVersion=0;
// `?gone`, or `dropIndex()`: it was removed from the project (a run, another window).
let indexGone=new URLSearchParams(location.search).has('gone');
Object.assign(window,{dropIndex:()=>{indexGone=true;}});
const missing=()=>Response.json({detail:'Projektdatei noch nicht vorhanden.'},{status:404});
const streams=new Set<ReadableStreamDefaultController<Uint8Array>>();
function emit(type:string,id?:string){for(const stream of streams)stream.enqueue(new TextEncoder().encode('data: '+JSON.stringify({type,properties:{sessionID:session.id,messageID:id}})+'\n\n'));}
if(new URLSearchParams(location.search).has('wake')){
 const when=Date.UTC(2026,11,16,10);
 const plan='Ich prüfe das Projekt um 11:00 Uhr.';
 const answer='Die Prüfung ist abgeschlossen.';
 messages=[
  {info:{id:'msg_initial',role:'user',time:{created:when-60001}},parts:[{id:'prt_prompt',type:'text',text:'Prüfe das Projekt bitte in einer Minute.'}]},
  {info:{id:'msg_plan',role:'assistant',parentID:'msg_initial',time:{created:when-60000}},parts:[{id:'prt_plan',type:'text',text:plan}]},
 ];
 const automatic:CodeMessage={info:{id:'msg_wake',role:'user',woken:true,time:{created:when}},parts:[]};
 const reply:CodeMessage={info:{id:'msg_done',role:'assistant',parentID:'msg_wake',time:{created:when+8000}},parts:[{id:'prt_done',type:'text',text:answer}]};
 const publish=()=>{messages.push(automatic,reply);emit('message.updated','msg_wake');emit('message.updated','msg_done')};
 if(new URLSearchParams(location.search).has('queued')){
  task={id:'task_fixture',session_id:session.id,created:new Date(when).toISOString(),woken:true,prompt:'',state:'queued',title:'Prüfung'};
 }else if(new URLSearchParams(location.search).has('live')){
  Object.assign(window,{publishWake:publish});
 }else publish();
}
if(new URLSearchParams(location.search).has('waiting')){
 // A turn that waits for its model provider, as every run does, and one behind it.
 task={id:'task_fixture',session_id:session.id,created:new Date().toISOString(),prompt:'Bitte ergänze die Zuganzeige.',state:'queued',title:'Anzeige',engine_trace:{provider:{state:'waiting',until:new Date(Date.now()+3600e3).toISOString(),quote:'Rate limit reached for requests.'}}};
}
// `?restarted`: a turn the server took back after its worker was gone. It is queued again and the history does not
// have it. `loaded`: the page is opened in that state; else `restart()` puts the sent turn into it.
const restarted=new URLSearchParams(location.search).get('restarted');
if(restarted!==null){
 const restart=()=>{task={...task,created:task.created||new Date(Date.now()-3600e3).toISOString(),state:'queued',engine_trace:{resume:{count:1}}};};
 Object.assign(window,{restart});
 if(restarted==='loaded'){task={id:'task_fixture',session_id:session.id,prompt:'Bitte ergänze die Zuganzeige.',title:'Anzeige'};restart();}
}
// `?lost`: a run that ended without an answer the engine kept. Its question is in the list of turns, not in the messages.
const lost=new URLSearchParams(location.search).get('lost');
const turnId=(n:number)=>'00000000-0000-4000-8000-00000000000'+n;
const turnRow=(n:number,state:string,prompt:string)=>({id:turnId(n),session_id:session.id,state,prompt,title:entry.title,created:new Date(Date.now()-600000+n*1000).toISOString(),error:state==='failed'?'Der Anbieter hat die Anmeldung abgelehnt. Bitte prüfe den Zugang unter Einstellungen → KI und Modelle.':null});
let lostTurns=[turnRow(3,'completed','Und die Punkte?'),turnRow(2,'failed','Bau die Zuganzeige.'),turnRow(1,'completed','Leg das Spielfeld an.')];
if(lost!==null){
 if(lost==='only')lostTurns=[lostTurns[1]];
 messages=lostTurns.filter(row=>row.state==='completed').reverse().flatMap((row,i)=>{const id='msg_'+row.id.replaceAll('-','');return[
  {info:{id,role:'user',time:{created:Date.parse(row.created)}},parts:[{id:'prt_asked'+i,type:'text',text:row.prompt}]},
  {info:{id:id+'-answer',role:'assistant',parentID:id,time:{created:Date.parse(row.created)+100}},parts:[{id:'prt_answer'+i,type:'text',text:'Fertig.'}]},
 ];});
}
const framed=new URLSearchParams(location.search).has('framed');
const execution=()=>({preview_window:!framed,target:activeTarget,available:framed||!!activeTarget,items:configured?[{id:'qa-builder',title:'Prüfrechner (synthetisch)',kind:'ssh'}]:[]});
const fetchOriginal=window.fetch.bind(window);
// The parts of an upload go by XMLHttpRequest (only it tells the progress): here they reach the stubbed fetch too.
(window as any).XMLHttpRequest=class{
 upload={};status=0;responseText='';method='';url='';headers:Record<string,string>={};
 onload?:()=>void;onerror?:()=>void;onabort?:()=>void;onloadend?:()=>void;
 open(method:string,url:string){this.method=method;this.url=url;}
 setRequestHeader(name:string,value:string){this.headers[name]=value;}
 send(body:Blob){window.fetch(this.url,{method:this.method,headers:this.headers,body}).then(async response=>{this.status=response.status;this.responseText=await response.text();this.onload?.();},()=>this.onerror?.()).finally(()=>this.onloadend?.());}
 abort(){this.onabort?.();}
};
window.fetch=async(input,init={})=>{
 const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,location.origin),path=url.pathname,method=init.method||'GET';
 if(!path.startsWith('/api/'))return fetchOriginal(input,init);
 if(path.endsWith('/runtime/models'))(window as any).modelReads++;
 if(new URLSearchParams(location.search).has('slow-catalogue')&&method==='GET'&&path.endsWith('/engine/session')){const started=performance.now();await new Promise(resolve=>setTimeout(resolve,5000));(window as any).catalogueDelayMs=performance.now()-started;}
 if(new URLSearchParams(location.search).has('slow-project')&&(path.endsWith('/runtime/models')||path.endsWith('/runtime/turns')||path.endsWith('/message')))await new Promise(resolve=>setTimeout(resolve,5000));
 if(path==='/api/code-library')return Response.json({items:[entry,second],next:null});
 if(path==='/api/me')return Response.json({user:{id:'fixture-user',csrf:'fixture'}});
 if(path==='/api/context/sources')return Response.json({items:[{id:'fixture-source',kind:'file',revision:1,title:'Bild aus Drive.png',supported:true,inspectable:true,reason:''}].filter(row=>(!url.searchParams.get('kind')||row.kind===url.searchParams.get('kind'))&&row.title.toLowerCase().includes((url.searchParams.get('query')||'').toLowerCase())),next_offset:null});
 if(path==='/api/context/capability')return Response.json({...JSON.parse(String(init.body)),title:'Bild aus Drive.png',supported:true,inspectable:true});
 if(path==='/api/context/preview')return Response.json({detail:'This image has no text layer.'},{status:422});
 if(path.startsWith('/api/drive/uploads/')){
  // The Drive of this fixture has a file of that name already: refused, unless the page asks for a numbered one.
  if(method==='POST'&&!path.endsWith('/finish')){uploadFixture={...JSON.parse(String(init.body)),id:'fixture-upload-'+(++uploadCount)};if(uploadFixture.name==='Bild aus Drive.png'){if(!uploadFixture.numbered)return Response.json({detail:'Dieser Name ist bereits vergeben.'},{status:409});uploadFixture.name='Bild aus Drive (2).png';}return Response.json({id:uploadFixture.id,offset:0,size:uploadFixture.size});}
  if(method==='PUT')return Response.json({id:uploadFixture.id,offset:uploadFixture.size,size:uploadFixture.size});
  if(path.endsWith('/finish'))return Response.json({id:uploadFixture.id,version:1,name:uploadFixture.name});
 }

 if(path.endsWith('/runtime/models')&&modelFailures-->0)return Response.json({detail:'Eine Verbindung wird gerade geprüft.'},{status:429});
 // `?usual=provider/model`: the model of her settings, as the server names it.
 const usual=new URLSearchParams(location.search).get('usual'),provider=usual?.split('/')[0]||'synthetic';
 if(path.endsWith('/runtime/models'))return Response.json({selected:usual||'synthetic/model',provider,items:[{id:provider+'/model',name:'Testmodell'},...usual?[{id:provider+'/second',name:'Zweitmodell'}]:[]]});
 if(path.endsWith('/events'))return new Response(new ReadableStream({start(controller){streams.add(controller);controller.enqueue(new TextEncoder().encode(': ready\n\n'));init.signal?.addEventListener('abort',()=>{if(streams.delete(controller))controller.close();},{once:true});}}),{headers:{'Content-Type':'text/event-stream'}});
 if(path.includes('/message/'))return Response.json(messages.find(m=>m.info.id===path.split('/').at(-1)));
 if(path.endsWith('/runtime/status'))return Response.json({head:'a'.repeat(40),changes:false,preview_port:null,mode:'build',execution:execution()});
 if(path.endsWith('/runtime/execution/check'))return probeCase==='host'?Response.json({detail:'Hostschlüssel nicht bestätigt'},{status:409}):Response.json({target:'qa-builder',ready:probeCase==='ready',checks:{system:probeCase==='ready',shell:true,directory:true,owner:true,private:true,writable:true},free_bytes:32*1024**3,tools:['git','python3']});
 if(path.endsWith('/runtime/execution')){if(method==='POST')activeTarget=JSON.parse(String(init.body)).target;return Response.json(execution());}
 if(path.endsWith('/runtime/open')&&!folderCreated)return Response.json({detail:'Bitte zuerst einen Projektordner anlegen oder importieren.'},{status:409});
 if(path.endsWith('/runtime/create')){const body=JSON.parse(String(init.body));(window as any).createBody=body;folderCreated=true;if(body.access)gitAccess.push({origin:new URL(body.remote).origin,username:body.access.username});return Response.json({head:'a'.repeat(64)});}
 if(path==='/api/code-git-access'){if(method==='DELETE')gitAccess=gitAccess.filter(item=>item.origin!==JSON.parse(String(init.body)).origin);return Response.json({items:gitAccess});}
 if(path.endsWith('/runtime/open'))return openFailures-->0?new Response('upstream disconnected',{status:502}):Response.json({ready:true});
 // `?framed`: a server without a preview address of its own shows the static page inside Lumen.
 if(path.endsWith('/runtime/preview'))return Response.json(framed?{url:'/__framed-app'}:{url:location.origin+'/tests/code-chat.html?preview-content'});
 if(path.endsWith('/runtime/app-result'))return Response.json({kind:JSON.parse(String(init.body)).kind,item:{id:'fixture-result'}});
 if(lost!==null){
  if(path.endsWith('/runtime/turns')){
   if(method==='GET')return Response.json({items:lostTurns});
   const row=turnRow(4,'failed',JSON.parse(String(init.body)).prompt);lostTurns=[row,...lostTurns];
   return Response.json({...row,state:'queued',error:null,revision:0});
  }
  const row=lostTurns.find(value=>path==='/api/tasks/'+value.id);
  if(row)return Response.json({...row,revision:1});
 }
 if(new URLSearchParams(location.search).has('session-switch')){
  if(path.endsWith('/engine/session')&&method==='GET')return Response.json([session,{...session,id:'ses_second',title:'Zweites Gespräch'}]);
  if(path.endsWith('/runtime/turns'))return Response.json({items:[{id:'task_switch',session_id:session.id,state:'failed',created:'2026-10-28T10:00:00Z'}]});
  if(path==='/api/tasks/task_switch')return Response.json({id:'task_switch',session_id:session.id,state:'failed',revision:1,created:'2026-10-28T10:00:00Z',error:'OLD_SESSION_FAILURE'});
  if(path.includes('/ses_second/message'))return Response.json([]);
 }
 if(path.endsWith('/engine/session'))return Response.json(method==='POST'?session:[session]);
 if(path.endsWith('/message')){if(failures){failures--;return Response.json({detail:'Simulierte Verbindungsunterbrechung'},{status:503});}return Response.json(messages);}
 if(path.endsWith('/engine/permission'))return Response.json([]);
 if(path.endsWith('/engine/question'))return Response.json(questions);
 if(path.endsWith('/question/que_fixture/reply')||path.endsWith('/question/que_fixture/reject')){questions=[];task.state='running';emit('question.replied');return Response.json(true);}
 if(path.endsWith('/runtime/turns/stop')){task.state='cancelled';return Response.json(task);}
 if(path==='/api/tasks/foreign_task'){(window as any).foreignTaskReads=((window as any).foreignTaskReads||0)+1;return Response.json({id:'foreign_task',state:'failed',error:'FOREIGN_SESSION_RESULT',session_id:'another_session'});}
 if(path.endsWith('/runtime/turns')){
  if(method==='GET'&&new URLSearchParams(location.search).has('foreign-history'))return Response.json({items:[{id:'foreign_task',session_id:'another_session',state:'failed'}]});
  if(method==='GET'&&new URLSearchParams(location.search).has('waiting'))return Response.json({items:[{id:'task_behind',session_id:session.id,state:'queued',created:new Date().toISOString(),prompt:'Und dann die Punkte.'},task]});
  if(method==='GET'&&restarted!==null&&task?.engine_trace)return Response.json({items:[{id:'task_behind',session_id:session.id,state:'queued',created:new Date().toISOString(),prompt:'Und dann die Punkte.'},task]});
  if(method==='GET')return Response.json({items:task?[task]:[]});
  (window as any).codeWrites++;
  const body=JSON.parse(String(init.body));(window as any).turnModel=body.model;task={id:'task_fixture',session_id:session.id,prompt:body.prompt,state:'running',title:entry.title};
  delayedUser={info:{id:'msg_new_user',role:'user',time:{created:Date.now()}},parts:[{id:'prt_new_user',type:'text',text:body.prompt}]};
  return Response.json(task);
 }
 if(path==='/api/tasks/task_fixture')return Response.json(task);
 if(path==='/api/tasks/task_behind')return Response.json({id:'task_behind',session_id:session.id,state:'queued',revision:1,created:new Date().toISOString(),prompt:'Und dann die Punkte.'});
 if(path==='/api/tasks/task_fixture/cancel'){task.state='cancelled';return Response.json(task);}
 if(path.endsWith('/runtime/diff'))return denied?Response.json({detail:'Zugriff entzogen'},{status:403}):Response.json({head:'a'.repeat(40),tree:(changed?'c':'b').repeat(40),output:'diff --git a/index.html b/index.html\n--- a/index.html\n+++ b/index.html\n@@ -1 +1,2 @@\n-<title>Spiel</title>\n+<title>Vier gewinnt</title>\n+<main>Spielbrett</main>\ndiff --git a/bild.png b/bild.png\nBinary files a/bild.png and b/bild.png differ\n'});
 if(path.endsWith('/runtime/tree'))return url.searchParams.get('path')?missing():Response.json({items:indexGone?[]:[{name:'index.html',directory:false,size:100}]});
 if(path.endsWith('/runtime/file')&&method==='PUT'){const name=url.searchParams.get('path'),match=new Headers(init.headers).get('If-Match');(window as any).fileWrites.push([name,match?'replace':'new']);
  if(name!=='index.html')return Response.json({sha256:'c'.repeat(64)});
  if(match!==(indexGone?null:indexFile.etag))return Response.json({detail:'Die Datei wurde inzwischen geändert. Bitte neu laden.'},{status:409});
  indexGone=false;indexFile={etag:String(++indexVersion).padStart(64,'0'),text:await new Response(init.body).text()};return Response.json({sha256:indexFile.etag});}
 if(path.endsWith('/runtime/file')&&(indexGone&&url.searchParams.get('path')==='index.html'||url.searchParams.get('path')?.includes('/')))return missing();
 if(path.endsWith('/runtime/file'))return new Response(url.searchParams.get('path')==='index.html'?indexFile.text:'<!doctype html><title>Vier gewinnt</title>',{headers:{ETag:url.searchParams.get('path')==='index.html'?indexFile.etag:'b'.repeat(64)}});
 if(path.endsWith('/applications'))return Response.json({items:[]});
 if(path.endsWith('/runtime/mode'))return Response.json({mode:'build'});
 if(path.endsWith('/runtime/evidence'))return Response.json({current:'d'.repeat(64)});
 if(path.endsWith('/runtime/jobs'))return Response.json({items:proofCase==='missing'?[]:[{id:'job_test',command:'npm test',exit_code:['running','starting'].includes(proofCase)?null:proofCase==='failed'?1:0,evidence:{input:['starting','hashless'].includes(proofCase)?undefined:(proofCase==='stale'?'e':'d').repeat(64),target:'qa-builder',state:proofCase==='incomplete'?'interrupted':'complete'}}]});
 return Response.json({detail:'Unexpected fixture request: '+path},{status:404});
};
function stream(){
 if(!task)return;
 const id='msg_new_assistant';let message=messages.find(m=>m.info.id===id);
 if(!message){message={info:{id,role:'assistant',parentID:'msg_new_user',time:{created:Date.now()}},parts:[{id:'prt_read',type:'tool',tool:'read',label:'Datei lesen',state:{status:'completed',input:{path:'index.html'},output:'Synthetischer Quelltext'}},{id:'prt_answer',type:'text',text:'Ich ergänze die Zuganzeige.\n\n'}]};messages.push(message);}
 message.parts.at(-1)!.text+='Die Änderung bleibt übersichtlich und gut bedienbar.\n\n'.repeat(8);emit('message.updated',id);
}
function Fixture(){
 useLanguage();const modelCache=useRef<Promise<CodeModels>|null>(null);const drafts=useRef(new Map<string,CodeDraft>());const [selected,setSelected]=useState(entry);
 return <main style={{padding:24}}><header className="inline-actions" style={{marginBottom:16,flexWrap:'nowrap',overflowX:'auto',height:64}}><strong>Isolierte UI-Prüfung</strong><select aria-label="Zielzustand" onChange={e=>probeCase=e.target.value}>{['ready','host','tool'].map(v=><option key={v}>{v}</option>)}</select><select aria-label="Prüfnachweis" onChange={e=>proofCase=e.target.value}>{['missing','success','failed','stale','incomplete','running','starting','hashless'].map(v=><option key={v}>{v}</option>)}</select><button onClick={()=>{changed=true;}}>Prüffassung ändern</button><button onClick={()=>{denied=true;}}>Diff-Zugriff entziehen</button><button onClick={stream}>Antwort erweitern</button><button onClick={()=>{if(delayedUser){messages.push(delayedUser);emit('message.updated',delayedUser.info.id);delayedUser=null;}}}>Nutzerbeitrag bestätigen</button><button onClick={()=>{if(task){stream();task.state='completed';}}}>Antwort abschließen</button><button onClick={()=>{if(task)questions=[{id:'que_fixture',sessionID:session.id,questions:[{header:'Darstellung',question:'Wie soll die Zuganzeige aussehen?',options:[{label:'Kompakt',description:'Name und Farbe in einer Zeile'},{label:'Mit Symbol',description:'Mit zusätzlichem Spielstein'}],custom:true}]}];emit('question.created');}}>Rückfrage zeigen</button><button onClick={()=>{failures=2;for(const stream of streams){streams.delete(stream);stream.close();}}}>Verbindung kurz unterbrechen</button><button onClick={()=>{configured=true;}}>Testziel freigeben</button><label>Theme <select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','glass','atelier','midnight'].map(t=><option key={t}>{t}</option>)}</select></label><LanguageSwitch/></header><CodeProject modelCache={modelCache} key={selected.id} entry={selected} back={()=>{}} details={()=>{}} openTask={()=>{}} onDirty={()=>{}} select={id=>setSelected(id===entry.id?entry:second)} create={()=>{}} drafts={drafts.current} userId={new URLSearchParams(location.search).has('usual')?'fixture-user':undefined}/></main>;
}
function ActivityFixture(){
 useLanguage();const [phase,setPhase]=useState('running');
 const tools:CodeMessage['parts']=Array.from({length:13},(_,i)=>({id:'tool_'+i,type:'tool',tool:i===0?'write':i<5?'edit':'read',label:i===0?'Datei schreiben':i<5?'Datei bearbeiten':'Datei lesen',state:{status:i===12?(phase==='error'?'error':['running','cancelled'].includes(phase)?'running':'completed'):'completed',input:{filePath:i===12?'/project/src/spielregeln-mit-einem-sehr-langen-dateinamen.js':'/project/index.html'},output:'Synthetisches Werkzeugresultat',error:i===12&&phase==='error'?'Datei konnte nicht gelesen werden.':undefined}}));
 if(phase==='failures'){
  const errors=[
   'Klartext', {type:'tool.execution',message:'Fehler <b>als Text</b>'},
   {type:'tool.execution',message:JSON.stringify({call:'internal',error:'Nicht erneut ausgeführt.',error_code:'already_written'})},
   {}, null, {message:' '}, {message:42}, {message:'{"error":'}, {message:'{"error":{"text":"internal"}}'},
   {message:JSON.stringify({error:JSON.stringify({error:'internal'})})}, {message:'["internal"]'}, {message:'{"error":" "}'},
  ];
  tools.splice(0,tools.length,...errors.map((error,i)=>({id:'failed_'+i,type:'tool',tool:'read',label:'Datei lesen',state:{status:'error',input:{},error}})));
 }
 const steps=tools.flatMap((part,i)=>i<8?[{id:'reason_'+i,type:'reasoning',text:'INTERNAL_REASONING_FIXTURE'},part]:[part]);
 const messages:CodeMessage[]=[{info:{id:'user',role:'user',time:{created:1}},parts:[{id:'prompt',type:'text',text:'Bitte verbessere Vier gewinnt.'}]},{info:{id:'assistant',role:'assistant',parentID:'user',time:{created:2}},parts:phase==='reasoning'?[{id:'reason_only',type:'reasoning',text:'INTERNAL_REASONING_FIXTURE'}]:[{id:'commentary',type:'text',text:'Ich ergänze die Spielregeln und prüfe die geänderten Dateien.'},...steps]},{info:{id:'final',role:'assistant',parentID:'user',time:{created:3,completed:phase==='complete'?4:undefined}},parts:phase==='complete'?[{id:'answer',type:'text',text:'Die Spielregeln sind ergänzt. Externe Tests wurden nicht ausgeführt.'}]:[]}];
 return <main style={{padding:24,height:'100dvh',display:'flex',flexDirection:'column'}}><header className="inline-actions" style={{marginBottom:24}}><select aria-label="Aktivitätsfall" value={phase} onChange={e=>setPhase(e.target.value)}>{['running','complete','cancelled','error','failures','reasoning'].map(value=><option key={value}>{value}</option>)}</select><select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','glass','atelier','midnight'].map(value=><option key={value}>{value}</option>)}</select><LanguageSwitch/></header><div className="cs-studio" style={{display:'flex',flex:1,minHeight:0}}><CodeChat messages={messages} sent={null} working={phase==='running'||phase==='reasoning'} waiting={false} state={phase==='complete'?'completed':phase==='error'?'failed':phase==='reasoning'?'running':phase} children={null}/></div></main>;
}
function SavedAppFixture(){
 useLanguage();
 return <main style={{padding:24}}><header className="inline-actions" style={{marginBottom:24}}><label>Theme <select aria-label="Theme" onChange={event=>document.documentElement.dataset.theme=event.target.value}>{['graphite','glass','atelier','midnight'].map(value=><option key={value}>{value}</option>)}</select></label><LanguageSwitch/></header><PublishedCodeApp entry={{...entry,kind:'app',title:'4 gewinnt',definition:{code_entry:entry.id}}} back={()=>{}} openCode={()=>{}}/></main>;
}
const params=new URLSearchParams(location.search);
createRoot(document.getElementById('root')!).render(params.has('preview-content')?<main><h1>Synthetische App-Vorschau</h1></main>:params.has('saved-app')?<SavedAppFixture/>:params.has('activity')?<ActivityFixture/>:<Fixture/>);
