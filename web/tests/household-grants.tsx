import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Household} from '../src/household';
const onDirty=()=>{};
function Fixture(){
  const [allowed,setAllowed]=useState(true),[visible,setVisible]=useState(true);
  Object.assign(window,{householdFixture:{files:setAllowed,unmount:()=>setVisible(false)}});
  return <main className="panorama" style={{padding:24}}>{visible&&<Household canCreate canReadFiles={allowed} onDirty={onDirty} routines={()=>{}}/>}</main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
