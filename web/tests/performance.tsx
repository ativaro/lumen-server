import React from 'react';
import {createRoot} from 'react-dom/client';
import {Loading} from '../src/loading';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
import '../src/loading.css';
createRoot(document.getElementById('root')!).render(<main className="panorama" style={{padding:24,maxWidth:1000,margin:'auto'}}><h1>Posteingang</h1><Loading label="Nachricht wird geladen …"/></main>);
