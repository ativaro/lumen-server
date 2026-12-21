import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {readAppRoute,useAppHistory} from '../src/app-routes';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConversationPage} from '../src/conversation-page';
import type {Task} from '../src/api';
const initial = {id:'turn-1',conversation_id:'root',parent_id:'old',prompt:'Die neue Frage',result:'Erster Absatz',state:'completed',kind:'assistant',title:'Scrolltest',attachments:[]} as unknown as Task;
function Fixture(){
 const [route,setRoute]=useState(readAppRoute),[draft,setDraft]=useState('');
 const [instance]=useState(crypto.randomUUID());
 useAppHistory(route,true,setRoute,()=>true);
 const [selected,setSelected]=useState<Task>(initial);
 Object.assign(window,{chatFixture:{stream:(text:string)=>setSelected(t=>({...t,result:text,state:'running'})),next:()=>setSelected(t=>({...t,id:'turn-2',prompt:'Nächste Frage',result:'Kurze Antwort'}))}});
 return <div className="shell panorama conversations-active" data-instance={instance} style={{height:'100dvh'}}><main className="main"><div className="content"><div className="conversation-page-host" hidden={route.page!=='conversations'}><a href="/?app=reader&file=11111111-1111-4111-8111-111111111111">Quelle öffnen</a><a href="/?app=note&note=22222222-2222-4222-8222-222222222222">Notiz öffnen</a><a href="/?app=memory&document=33333333-3333-4333-8333-333333333333">Gedächtnis-Eintrag öffnen</a><ConversationPage selected={selected} select={t=>t&&setSelected(t)} diagnose={()=>{}} writable refresh={async()=>{}} savedTool={()=>{}}><textarea aria-label="Nachricht" value={draft} onChange={e=>setDraft(e.target.value)} onInput={e=>{e.currentTarget.style.height='auto';e.currentTarget.style.height=e.currentTarget.scrollHeight+'px';}}/></ConversationPage></div>{['reader','note','memory'].includes(route.page)&&<section><h1>Quelle</h1><button onClick={()=>setRoute({page:"conversations",jump:null})}>Zurück zum Gespräch</button></section>}</div></main></div>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
