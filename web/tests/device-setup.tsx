import {createRoot} from 'react-dom/client';
import {DeviceSetup,DeviceSetupLink} from '../src/device-setup';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';

// Stands in for the server: with ?own it offers a certificate, without it the address is not there (public certificate).
const params=new URLSearchParams(location.search),real=window.fetch.bind(window);
const pem=`-----BEGIN CERTIFICATE-----\n${btoa('synthetic certificate')}\n-----END CERTIFICATE-----\n`;
window.fetch=(input,init)=>String(input)==='/api/status'
 ?Promise.resolve(Response.json({ready:params.has('ready'),configured:params.has('configured')}))
 :String(input)==='/lumen-server-ca.crt'
 ?Promise.resolve(params.has('own')?new Response(pem):new Response('',{status:404})):real(input,init);
if(params.has('agent'))Object.defineProperty(navigator,'userAgent',{value:params.get('agent')});
Object.defineProperty(navigator,'maxTouchPoints',{value:Number(params.get('touch')??0)});

createRoot(document.getElementById('root')!).render(params.has('page')?<DeviceSetup/>:<main className="panorama" style={{padding:24}}><h1>Anmeldung</h1><DeviceSetupLink/></main>);
