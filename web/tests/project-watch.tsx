import React, {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ProjectWatch, ProjectSuggestions} from '../src/project-watch';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';

function Fixture(){
 const [opened,setOpened]=useState('');
 return <main className="panorama" style={{padding:24,maxWidth:1000,margin:'auto'}}>
  <h1>Lumen Projekte · Mitdenken</h1>
  <ProjectWatch projectId="11111111-1111-4111-8111-111111111111" projectRevision={2}
   goal="Material vor Beginn bereitstellen" notes={[{id:'22222222-2222-4222-8222-222222222222',title:'Lieferzusage',ai_allowed:true}]}
   tasks={[{id:'33333333-3333-4333-8333-333333333333',title:'Freigabe einholen'}]} disabled={false} onDirty={()=>{}}/>
  <ProjectSuggestions projectId="11111111-1111-4111-8111-111111111111"
   openNote={id=>setOpened('note:'+id)} openProjectTask={id=>setOpened('project_task:'+id)}/>
  <p role="status" data-testid="opened">{opened}</p>
 </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
