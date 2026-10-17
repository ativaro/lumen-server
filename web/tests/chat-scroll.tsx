import '../src/style.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConversationPage} from '../src/conversation-page';
import type {Task} from '../src/api';
const initial = {id:'turn-1',conversation_id:'root',parent_id:'old',prompt:'Die neue Frage',result:'Erster Absatz',state:'completed',kind:'assistant',title:'Scrolltest',attachments:[]} as unknown as Task;
function Fixture(){
 const [selected,setSelected]=useState<Task>(initial);
 Object.assign(window,{chatFixture:{stream:(text:string)=>setSelected(t=>({...t,result:text})),next:()=>setSelected(t=>({...t,id:'turn-2',prompt:'Nächste Frage',result:'Kurze Antwort'}))}});
 return <div className="shell conversations-active" style={{height:'100dvh'}}><main className="main"><div className="content"><ConversationPage selected={selected} select={t=>t&&setSelected(t)} diagnose={()=>{}} writable refresh={async()=>{}} savedTool={()=>{}}><textarea aria-label="Nachricht" onInput={e=>{e.currentTarget.style.height='auto';e.currentTarget.style.height=e.currentTarget.scrollHeight+'px';}}/></ConversationPage></div></main></div>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
