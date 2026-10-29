import React, {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Answer} from '../src/answer';
import {readAppRoute,useAppHistory} from '../src/app-routes';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';

function Fixture(){
 const [route,setRoute]=useState(readAppRoute),[text,setText]=useState(''),[dirty,setDirty]=useState(false);
 const [instance]=useState(crypto.randomUUID());
 useAppHistory(route,true,setRoute,()=>!dirty||confirm('Ungespeicherte Änderungen verwerfen?'));
 return <main className="panorama" style={{padding:24}} data-instance={instance}>
  {route.page==='settings'?<><h1>Dienstzugänge</h1><p>{new URLSearchParams(location.search).get('section')}</p></>:<>
   <h1>Lumen Gespräch</h1><label>Nachricht an Lumen<textarea value={text} onChange={e=>setText(e.target.value)}/></label>
   <p data-testid="context">Gespräch A · Quelldatei B · Version 2</p>
   <Answer text="[Dienstzugänge einrichten](/?app=settings&section=connections)"/>
   <label><input type="checkbox" checked={dirty} onChange={e=>setDirty(e.target.checked)}/>Andere ungespeicherte Änderungen</label>
  </>}
 </main>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
