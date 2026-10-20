import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {newFlow} from '../src/code-flow-editor';
import {CodeLibrary} from '../src/code-library';
import {LanguageSwitch,useLanguage} from '../src/i18n';
function Fixture(){
 useLanguage();
 const [id,setId]=useState<string|null>(null),[visible,setVisible]=useState(true);
 Object.assign(window,{catalogFixture:{select:setId,legacy:newFlow,unmount:()=>setVisible(false),mount:()=>{setId(null);setVisible(true);}}});
 return <main className="panorama" style={{maxWidth:1320,padding:24,margin:'auto'}}><header className="lc-actions"><span>Lumen Code</span><LanguageSwitch/><label>Theme<select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','atelier','glass','midnight'].map(t=><option key={t}>{t}</option>)}</select></label></header>{visible&&<CodeLibrary initialId={id||undefined} onSelect={setId} onDirty={()=>{}} openTask={()=>{}} go={()=>{}}/>}</main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
