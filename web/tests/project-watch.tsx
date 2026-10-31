import React, {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ProjectJournal, type JournalView} from '../src/project-journal';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import '../src/project-collections.css';

function Fixture(){
 const [dirty,setDirty]=useState(false);
 const [opened,setOpened]=useState(''),[view,setView]=useState<JournalView>('journal');
 const project={id:'11111111-1111-4111-8111-111111111111',title:'Prüfprojekt',notes:'',revision:2,archived:false,role:'manager'};
 return <main className="panorama" style={{padding:24,maxWidth:1000,margin:'auto'}}>
  <ProjectJournal project={project} links={[]} hasMore={false} busy={false} editable={true}
   question="" setQuestion={()=>{}} view={view} setView={setView} ask={text=>setOpened('plan:'+text)} edit={()=>{}} archive={()=>{}}
   openExternal={(kind,id)=>setOpened(kind+':'+id)} pick={()=>{}} open={ref=>setOpened(ref.kind+':'+ref.resource_id)} unlink={()=>{}} more={()=>{}}
   createdTask={id=>setOpened("created:"+id)} onTasksDirty={setDirty} tasksChanged={()=>{}} members={()=>{}} startAnalysis={()=>{}}/>
  <p data-testid="dirty">{String(dirty)}</p><p role="status" data-testid="opened">{opened}</p>
 </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
