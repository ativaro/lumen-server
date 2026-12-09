import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {SentenceBuilder,newSentence,sentenceError,type SentencePlan} from '../src/code-sentence-editor';
import {LanguageSwitch,tr,useLanguage} from '../src/i18n';
import {codeCapabilities} from './server-data';
Object.assign(window,{codeCapabilities});
const projects=[{id:'10000000-0000-4000-8000-000000000001',title:'Gemeinsamer ausführlicher Projektname für Planung und barrierefreie Bedienelemente'}];
function Fixture(){
 useLanguage();
 const [value,setValue]=useState(newSentence),[visible,setVisible]=useState(true),[previewContext,setPreviewContext]=useState<{entryId?:string;revision?:number;dirty?:boolean}>({});
 Object.assign(window,{sentenceFixture:{value:()=>value,previewContext:setPreviewContext,reset:(plan?:SentencePlan)=>setValue(plan||newSentence()),unmount:()=>setVisible(false),remount:()=>setVisible(true)}});
 return <main className="panorama" style={{maxWidth:1120,padding:24,margin:'auto'}}><header style={{display:'flex',flexWrap:'wrap',gap:16,alignItems:'center',marginBottom:24}}><h1 style={{fontSize:26,fontWeight:500,margin:0}}>Lumen Automation</h1><LanguageSwitch/><label>Theme <select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','atelier','glass','midnight'].map(t=><option key={t}>{t}</option>)}</select></label></header>{visible&&<SentenceBuilder {...previewContext} value={value} change={setValue} projects={projects}/>}<p role="status" data-testid="save-state">{sentenceError(value)}</p><button disabled={!!sentenceError(value)}>{tr('Speichern')}</button><pre data-testid="plan" hidden>{JSON.stringify(value)}</pre></main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
