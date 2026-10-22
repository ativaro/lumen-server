import React from 'react'; import {createRoot} from 'react-dom/client';
import {VaultBrowser} from '../src/vault'; import {VaultSession} from '../src/vault-crypto';
import {remoteCode} from '../src/vault-remote-crypto'; import '../src/style.css'; import '../src/vault.css'; import '../src/appearance.css';
const user=crypto.randomUUID(), version=crypto.randomUUID(); const session=new VaultSession();
await session.create('synthetic remote vault password','Synthetic Vault');session.put(null,{Title:'Synthetic entry',Password:'only-in-vault'});
const encrypted=await session.save(), bundle=await session.credentials();let pending:any=null;let loads=0;let consumes=0;
const sha=[...new Uint8Array(await crypto.subtle.digest('SHA-256',encrypted))].map(v=>v.toString(16).padStart(2,'0')).join('');
(window as any).webkit={messageHandlers:{lumenVaultUnlock:{postMessage:async(message:any)=>message.operation==='status'?{available:true,enrolled:true}:(loads++,bundle)}}};
window.fetch=async(input:any, init:any={})=>{
 const path=String(input); const json=(value:any)=>new Response(JSON.stringify(value),{status:200,headers:{'Content-Type':'application/json'}});
 if(path.includes('/versions/')&&path.endsWith('/content')) { if ((window as any).holdRemoteContent && consumes) { (window as any).remoteContentWaiting=true; await new Promise(resolve=>(window as any).releaseRemoteContent=resolve); } return new Response(encrypted.slice(0)); }
 if(path.endsWith('/versions'))return json([{id:version,current:true,sha256:sha,size:encrypted.byteLength,created:new Date().toISOString()}]);
 if(path==='/api/vault/unlock-requests'&&init.method==='POST'){
 pending={...JSON.parse(init.body),user_id:user,nonce:btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll('+','-').replaceAll('/','_').replaceAll('=',''),state:'pending',expires:new Date(Date.now()+120000).toISOString(),requester_label:'Lumen Desktop · Testbrowser'};
 pending.verification_code=await remoteCode(pending,user);return json(pending);
 }
 if(path==='/api/vault/unlock-requests')return json(pending?.state==='pending'?[pending]:[]);
 if(path.endsWith('/approve')){pending.state='approved';pending.ciphertext=JSON.parse(init.body).ciphertext;return json({ok:true});}
 if(path.endsWith('/consume')){consumes++;const ciphertext=pending.ciphertext;delete pending.ciphertext;pending.state='consumed';return json({ciphertext});}
 if(path.endsWith('/cancel'))return json({ok:true});
 if(path.includes('/unlock-requests/'))return json(pending);
 if(path.includes('/assistant/catalogue'))return json(init.method==='PUT'?{ok:true}:[]);
 if(path.includes('/assistant/requests'))return json([]);
 return json([]);
};
(window as any).remoteTest=()=>({loads,consumes,state:pending?.state});
createRoot(document.getElementById('root')!).render(<main style={{padding:24,display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(min(100%,340px),1fr))',gap:24}}><div data-testid="sender"><h1>Lumen Desktop</h1><VaultBrowser userId={user} scope="personal" storageReady onDirty={()=>{}} persistentUnlock/></div><div data-testid="mobile"><h1>Lumen Mobile</h1><VaultBrowser userId={user} scope="personal" storageReady onDirty={()=>{}} persistentUnlock={false}/></div></main>);
