import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import {useCallback, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {CodeLibrary} from '../src/code-library';
import {useLanguage} from '../src/i18n';

function Fixture() {
  useLanguage();
  const [id, select] = useState<string | null>(null);
  const [generation, nextGeneration] = useState(0);
  const unchanged = useCallback(() => {}, []);
  // Only independent case setup; every tested entry is opened through the real catalogue.
  Object.assign(window, {automationParityFixture:{reset:()=>{select(null);nextGeneration(n=>n+1);}}});
  return <main className="panorama" style={{maxWidth:1320, padding:24, margin:'auto'}}>
    <CodeLibrary key={generation} initialId={id || undefined} onSelect={select} onDirty={unchanged}
      openTask={unchanged} go={unchanged}/>
  </main>;
}
document.documentElement.dataset.theme = 'graphite';
// Install the synthetic API transport before mounting the first real catalogue.
if (!new URL(location.href).searchParams.has('wait'))
  createRoot(document.getElementById('root')!).render(<Fixture/>);
