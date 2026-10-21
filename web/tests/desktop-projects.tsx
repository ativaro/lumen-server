import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ProjectCollections,type Project} from '../src/project-collections';
import {LanguageSwitch,useLanguage} from '../src/i18n';
import {Projects} from '../src/projects';
function Fixture(){
 useLanguage();
 const [id,setId]=useState(''),[planning,setPlanning]=useState<Project|null>(null);
 const unexpected=()=>{throw Error('Unexpected cross-app navigation');};
 return <main className="panorama" style={{maxWidth:1320,padding:24,margin:'auto'}}><LanguageSwitch/>{planning?<><button onClick={()=>setPlanning(null)}>Zurück zum Projektjournal</button><Projects project={planning} go={unexpected} openTask={unexpected} openConversation={unexpected} openNote={unexpected} openPhoto={unexpected} onDirty={()=>{}}/></>:<ProjectCollections initialId={id} onSelect={setId} onDirty={()=>{}} openPlanning={setPlanning} openQuestion={unexpected} openResource={async()=>unexpected()}/>}</main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
