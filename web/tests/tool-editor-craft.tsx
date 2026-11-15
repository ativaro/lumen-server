import '@fontsource/dm-sans/400.css';
import '@fontsource/dm-sans/500.css';
import '@fontsource/dm-sans/600.css';
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ToolEditor} from '../src/code-tool-editor';
import type {Entry} from '../src/code-library';
import '../src/style.css';
import '../src/panorama.css';
import '../src/code-library.css';
if(!import.meta.env.DEV||location.hostname!=='127.0.0.1')throw Error('Local UI fixture only');
localStorage.setItem('lumen-language','de');
const p=new URLSearchParams(location.search);
const spec=JSON.stringify({input:'Text',output:'Zusammenfassung',rules:['Fasse die wichtigsten Punkte zusammen.']},null,2);
const entry:Entry={id:'00000000-0000-4000-8000-000000000001',kind:'tool',title:'Projekt planen',description:'Mit Notizen und Terminen arbeiten',definition:p.has('raw')?{prompt:'Ein Auftrag ohne feste Vorlage.'}:{tool_spec:spec,prompt:'Eingabe: Text\n\n1. Fasse die wichtigsten Punkte zusammen.\n\nErgebnis: Zusammenfassung'},revision:1,project_id:null,favorite:false,archived:false,last_task:null};
document.documentElement.dataset.theme='graphite';
function Fixture(){const [saved,setSaved]=useState(false);return <main style={{maxWidth:1100,margin:'24px auto',padding:24}}>{saved?<p>Prüffassung gespeichert</p>:<ToolEditor entry={entry} back={()=>{}} saved={()=>setSaved(true)} onDirty={()=>{}}/>}</main>;}
createRoot(document.getElementById('root')!).render(<Fixture/>);
