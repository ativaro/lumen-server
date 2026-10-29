export async function prepareInboxOffline(){
 if(!isSecureContext||!navigator.serviceWorker||!('indexedDB' in window)||!crypto.subtle)throw Error('Dieser Browser unterstützt den geschützten Offlinebetrieb nicht.');
 const registration=await navigator.serviceWorker.register('/inbox-offline-sw.js',{scope:'/'});
 const worker=registration.active||registration.installing||registration.waiting;
 if(!worker)throw Error('Offlinebetrieb konnte nicht vorbereitet werden.');
 if(worker.state!=='activated')await new Promise<void>((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Offline-Vorbereitung dauert zu lange.')),30000);worker.addEventListener('statechange',()=>{if(worker.state==='activated'){clearTimeout(timeout);resolve();}else if(worker.state==='redundant'){clearTimeout(timeout);reject(Error('Offlinebetrieb nicht verfügbar.'));}});});
 await new Promise<void>((resolve,reject)=>{const channel=new MessageChannel(),timer=setTimeout(()=>{channel.port1.close();reject(Error('Offline-Vorbereitung dauert zu lange.'));},60000);channel.port1.onmessage=event=>{clearTimeout(timer);channel.port1.close();event.data?.ok?resolve():reject(Error('Offline-Dateien konnten nicht vollständig geladen werden.'));};worker.postMessage('lumen-inbox-offline:prepare',[channel.port2]);});
}
