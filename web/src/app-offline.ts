/** Puts Lumen's own files on this device (`public/sw.js`), so that it opens without a connection. */
export async function keepApp(){
 if(!isSecureContext||!navigator.serviceWorker)throw Error('Dieser Browser kann Lumen nicht für den Betrieb ohne Verbindung speichern.');
 const registration=await navigator.serviceWorker.register('/sw.js',{scope:'/'});
 // A newer worker before the one it replaces.
 const worker=registration.installing||registration.waiting||registration.active;
 if(!worker)throw Error('Offlinebetrieb konnte nicht vorbereitet werden.');
 if(worker.state!=='activated')await new Promise<void>((resolve,reject)=>{const timeout=setTimeout(()=>reject(Error('Offline-Vorbereitung dauert zu lange.')),30000);worker.addEventListener('statechange',()=>{if(worker.state==='activated'){clearTimeout(timeout);resolve();}else if(worker.state==='redundant'){clearTimeout(timeout);reject(Error('Offlinebetrieb nicht verfügbar.'));}});});
 // What this page has loaded, and what Chat may load only later: the group pictures and the recorder.
 const prepare=[...performance.getEntriesByType('resource').map(entry=>entry.name),'/recorder.js',...['house','mountain','leaf','ball'].map(id=>`/app-icons/ui/lumen-group-${id}.svg`)];
 await new Promise<void>((resolve,reject)=>{const channel=new MessageChannel(),timer=setTimeout(()=>{channel.port1.close();reject(Error('Offline-Vorbereitung dauert zu lange.'));},120000);channel.port1.onmessage=event=>{clearTimeout(timer);channel.port1.close();event.data?.ok?resolve():reject(Error('Offline-Dateien konnten nicht vollständig geladen werden.'));};worker.postMessage({prepare},[channel.port2]);});
}
