import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {createRoot} from 'react-dom/client';
import {useState} from 'react';
import {Files} from '../src/files';
import {useLanguage, choose} from '../src/i18n';
function Fixture(){
  useLanguage();
  const [visible,setVisible]=useState(true);
  Object.assign(window,{driveFixture:{language:choose,unmount:()=>setVisible(false)}});
  return <main className="panorama">{visible&&<Files canCreate action={async fn=>{await fn();}} openPhotos={()=>{}} openReader={()=>{}} summarize={()=>{}}/>}</main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
