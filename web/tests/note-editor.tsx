import {StrictMode,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {NoteEditor} from '../src/note-editor';
import {LanguageSwitch,useLanguage} from '../src/i18n';
import {checkRichDocument} from './note-rich-document';
import '../src/style.css';import '../src/knowledge.css';
let results='';try{results=`${checkRichDocument()} checks passed`;}catch(e){results=String(e);}
const initial='---\ntags: [Test]\n---\n# Eine klare Notiz\n\nHier kannst du **direkt schreiben** und *formatieren*.\n\n- [ ] Plan prüfen\n- [x] Idee notieren\n\n| Thema | Status |\n| --- | --- |\n| Lumen | In Arbeit |\n\n[A](https://example.test) [[Projekt|Projektidee]]\n';
function App(){
 useLanguage();const [value,setValue]=useState(initial),[saved,setSaved]=useState(initial),[readonly,setReadonly]=useState(false),[key,setKey]=useState(0),[changes,setChanges]=useState(0);
 return <main style={{maxWidth:1000,margin:'auto',padding:16}}><h1>Lumen Notes</h1><LanguageSwitch/><output aria-label="Prüfergebnis">{results}</output>
 <div className="inline-actions"><button onClick={()=>setSaved(value)}>Speichern</button><button onClick={()=>{setValue(saved);setKey(key+1)}}>Wieder öffnen</button><button onClick={()=>setReadonly(!readonly)}>Schreibschutz</button><button onClick={()=>setValue(v=>v.replace('tags: [Test]','tags: [Neu]'))}>Tag ändern</button><button onClick={()=>{setValue('Leer');setKey(key+1)}}>Leere Notiz</button></div>
 <NoteEditor key={key} value={value} readOnly={readonly} onChange={v=>{setValue(v);setChanges(n=>n+1)}}/>
 <output aria-label="Änderungen">{changes}</output><pre aria-label="Gespeicherter Testtext" hidden>{saved}</pre><pre aria-label="Testtext" hidden>{value}</pre></main>;
}
createRoot(document.getElementById('root')!).render(<StrictMode><App/></StrictMode>);
