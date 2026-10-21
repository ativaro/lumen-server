import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';
import {MemorySources} from '../src/memory-sources';
import {TaskChanges} from '../src/proposals';
import type {Task} from '../src/api';

const task:Task={id:'20000000-0000-4000-8000-000000000001',title:'Lumen Test',prompt:'Own fixture',
  state:'completed',revision:1,result:null,error:null,created:'2026-10-21T10:00:00Z'};
createRoot(document.getElementById('root')!).render(<StrictMode>
  <MemorySources task={task}/><TaskChanges taskId={task.id} writable={false}/>
</StrictMode>);
