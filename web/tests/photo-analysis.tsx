import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import '../src/photos.css';
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import PhotoSettings, { type PhotoLibrary } from '../src/photo-settings';
import PhotoDiscover from '../src/photo-discover';
import { setCsrf } from '../src/api';

setCsrf('photo-analysis-fixture');
function Fixture() {
  const [library,setLibrary]=useState<PhotoLibrary|null>(null),[revision,setRevision]=useState(0),[dirty,setDirty]=useState(false);
  Object.assign(window,{photoAnalysisFixture:{
    settings:(value:PhotoLibrary)=>{setLibrary(value);setRevision(n=>n+1);},
    discover:()=>{setLibrary(null);setRevision(n=>n+1);},
    refresh:()=>setRevision(n=>n+1),
  }});
  return <main className="panorama photos-content">
    <header className="photos-section-title"><h2>{library?'Photos-Einstellungen':'Entdecken'}</h2></header>
    {library?<PhotoSettings key={library.id+':'+revision} library={library} onDirty={setDirty}/>:<PhotoDiscover view="discover" navigate={()=>{}} filter={()=>{}} openTask={()=>{}} revision={revision} changed={()=>setRevision(n=>n+1)}/>}
    <output hidden data-testid="dirty">{String(dirty)}</output>
  </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
