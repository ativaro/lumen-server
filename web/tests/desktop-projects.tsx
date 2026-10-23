import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ProjectCollections} from '../src/project-collections';
import {LanguageSwitch,useLanguage} from '../src/i18n';
function Fixture(){
 useLanguage();
 const [id,setId]=useState('');
 const unexpected=()=>{throw Error('Unexpected cross-app navigation');};
 return <main className="panorama" style={{maxWidth:1320,padding:24,margin:'auto'}}><LanguageSwitch/><ProjectCollections initialId={id} onSelect={setId} onDirty={()=>{}} openQuestion={unexpected} openResource={async()=>unexpected()}/></main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
