import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ProjectCollections} from '../src/project-collections';
import {LanguageSwitch,useLanguage} from '../src/i18n';
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(location.origin))throw Error('Local synthetic fixture only');
const project={id:'11111111-1111-4111-8111-111111111112',title:'Renovierung Küche',notes:'Angebote prüfen und die nächsten Schritte vorbereiten.',revision:2,archived:false,role:'manager'};
const sources=[{id:'11111111-1111-4111-8111-111111111113',kind:'file',title:'Angebot Schreinerei.pdf',revision:1,eligible:true,reason:''},{id:'11111111-1111-4111-8111-111111111114',kind:'note',title:'Meine Anforderungen',revision:3,eligible:true,reason:''}];
const links:any[]=sources.map(source=>({kind:source.kind,resource_id:source.id,available:true,resource:source}));
let task:any=null,fail=false;
const original=window.fetch.bind(window);
window.fetch=async(input,init={})=>{
 const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,location.origin),path=url.pathname;
 if(!path.startsWith('/api/'))return original(input,init);
 if(path==='/api/project-collections')return Response.json({items:[project],next_offset:null});
 if(path==='/api/project-collections/'+project.id)return Response.json({project,links,next_offset:null});
 if(path.endsWith('/source-status'))return Response.json({changed:0,unavailable:0,added:0,outdated:false});
 if(path.endsWith('/file-updates'))return Response.json({files:[]});
 if(path.endsWith('/source-preview'))return Response.json({text:'Synthetische Quelle für die isolierte UI-Prüfung.'});
 if(path.endsWith('/question-sources'))return Response.json({project,items:sources,next_offset:null});
 if(path.endsWith('/questions')){
  if(fail)return Response.json({detail:'Simulierte Verbindungsunterbrechung – bitte erneut starten.'},{status:503});
  const body=JSON.parse(String(init.body));task={id:'11111111-1111-4111-8111-111111111115',conversation_id:'11111111-1111-4111-8111-111111111115',conversation_title:body.question,kind:'assistant',state:'completed',title:body.question,prompt:body.question,result:'## Vergleich\n\nDas Angebot und deine Anforderungen sind gegenübergestellt.\n\n- **Leistung:** Arbeitsplatte und Montage.\n- **Offen:** Liefertermin bestätigen.\n\nQuelle: Angebot Schreinerei.pdf, Version 1; Meine Anforderungen, Version 3.',revision:2,attachments:[],can_write:true,created:new Date().toISOString(),project_context:{...project,purpose:body.purpose,format:body.format,length:body.length}};
  links.push({kind:'conversation',resource_id:task.id,available:true,resource:{id:task.id,title:body.question,kind:body.purpose,state:'completed'}});
  return Response.json({task,linked:true});
 }
 if(path.endsWith('/history'))return Response.json(task?[task]:[]);
 if(path.endsWith('/tools'))return Response.json([]);
 if(path.startsWith('/api/conversations/'))return Response.json(task);
 return Response.json({detail:'Unexpected fixture request: '+path},{status:404});
};
function Fixture(){
 useLanguage();const [id,setId]=useState(project.id),[narrow,setNarrow]=useState(false);
 return <main style={{padding:24,maxWidth:narrow?420:1600,margin:'auto'}}><header className="inline-actions"><strong>Isolierte Projektprüfung</strong><button onClick={()=>{fail=!fail;}}>Verbindung umschalten</button><button onClick={()=>setNarrow(v=>!v)}>Schmale Ansicht</button><label>Theme <select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','glass','atelier','midnight'].map(t=><option key={t}>{t}</option>)}</select></label><LanguageSwitch/></header><ProjectCollections initialId={id} onSelect={setId} onDirty={()=>{}} openResource={async()=>{}}/></main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
