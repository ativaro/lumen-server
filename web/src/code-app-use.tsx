import {useRef,useState} from 'react';
import {ArrowLeft,Code2,Monitor,RotateCcw,Smartphone} from 'lucide-react';
import {tr} from './i18n';
import type {Entry} from './code-library';
import {AppPreview,type PreviewControls} from './code-app-preview';
import {AppData} from './code-app-data';

export function PublishedCodeApp({entry,back,openCode}:{entry:Entry;back:()=>void;openCode:(id:string)=>void}){
 const [narrow,setNarrow]=useState(false),[reset,setReset]=useState(0);
 const controls=useRef<PreviewControls>(null),base='/code-library/'+entry.id;
 return <section className="cs-private-app">
  <header className="cs-heading"><div><p className="eyebrow">{tr('Meine Apps')} · v{entry.revision}</p><h1>{entry.title}</h1>{entry.description&&<p className="cs-meta">{entry.description}</p>}</div><div className="cs-actions"><button onClick={back}><ArrowLeft size={16}/>{tr('Zur Sammlung')}</button><button onClick={()=>openCode(entry.definition.code_entry)}><Code2 size={16}/>{tr('Mit OpenCode bearbeiten')}</button></div></header>
  <div className="cs-pane"><div className="cs-preview-bar"><span>{tr('Deine private App')} · v{entry.revision}</span><span className="cs-spacer"/><button aria-pressed={!narrow} onClick={()=>setNarrow(false)}><Monitor size={16}/>{tr('Breit')}</button><button aria-pressed={narrow} onClick={()=>setNarrow(true)}><Smartphone size={16}/>{tr('Schmal')}</button><button onClick={()=>setReset(v=>v+1)}><RotateCcw size={15}/>{tr('Eingaben zurücksetzen')}</button></div>
   <AppPreview source={entry.definition.html||''} controls={controls} narrow={narrow} reset={reset} loadUrl={async channel=>'/api'+base+'/document?channel='+channel+'&revision='+entry.revision}/>
   <AppData revision={entry.revision} base={base} title={entry.title} controls={controls} html={entry.definition.html||''}/>
   <p className="cs-note">{tr('Eingaben bleiben in dieser geöffneten App. Inhalte speicherst du ausdrücklich über Lumen. Änderungen am Code erstellst du im Entwicklungsprojekt.')}</p>
  </div>
 </section>;
}
