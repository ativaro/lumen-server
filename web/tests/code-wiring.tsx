import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {NewCreation} from '../src/code-library-create';
import {BlockEditor,type BlockDraft} from '../src/code-block-editor';
import {LanguageSwitch,useLanguage} from '../src/i18n';
import {CodeLibrary,entryStatus,type Entry} from '../src/code-library';
function Fixture(){
 useLanguage();
 const drafts=useRef(new Map<string,BlockDraft>());
 const [libraryId,setLibraryId]=useState<string|undefined>();
 const [entry,setEntry]=useState<Entry|null>(null),[visible,setVisible]=useState(true),[library,setLibrary]=useState(false),[created,setCreated]=useState<object|null>(null);
 Object.assign(window,{wiringFixture:{status:entryStatus,entry:(e:Entry)=>{setEntry(e);setLibrary(false);setVisible(true);},library:(e:Entry|null)=>{setEntry(e);setLibraryId(e?.id);setLibrary(true);setVisible(true);},unmount:()=>setVisible(false),remount:()=>setVisible(true),created:()=>created}});
 return <main className="panorama lc-page" style={{maxWidth:1320,padding:24,margin:'auto'}}><header className="lc-actions"><h1 style={{fontSize:26,fontWeight:500}}>Lumen Automation</h1><LanguageSwitch/><label>Theme<select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','atelier','glass','midnight'].map(t=><option key={t}>{t}</option>)}</select></label></header>{visible&&(library?<CodeLibrary initialId={libraryId} onSelect={id=>setLibraryId(id||undefined)} onDirty={()=>{}} openTask={()=>{}} go={()=>{}}/>:entry?<BlockEditor key={entry.id+':'+entry.revision} entry={entry} projects={[]} drafts={drafts.current} saved={setEntry} back={()=>setEntry(null)} onDirty={()=>{}}/>:<NewCreation projects={[]} close={()=>setVisible(false)} create={setCreated} busy={false} onDirty={()=>{}}/>)}<pre hidden data-testid="created">{JSON.stringify(created)}</pre></main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
