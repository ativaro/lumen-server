const utf8=new TextEncoder();
export const OFFLINE_LIMIT=2*1024*1024;
export type Sealed={iv:Uint8Array;ciphertext:ArrayBuffer};
export async function offlineOwner(user:string,origin:string){
 const hash=await crypto.subtle.digest('SHA-256',utf8.encode(origin+'\0'+user));
 return Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
}
export async function offlineKey(passphrase:string,salt:Uint8Array){
 if(passphrase.length<12||passphrase.length>1024||salt.byteLength!==16)throw Error('Eine eigene Offline-Passphrase mit mindestens 12 Zeichen verwenden.');
 const bytes=utf8.encode(passphrase);
 try{const base=await crypto.subtle.importKey('raw',bytes,'PBKDF2',false,['deriveKey']);return await crypto.subtle.deriveKey({name:'PBKDF2',hash:'SHA-256',salt:salt as BufferSource,iterations:600000},base,{name:'AES-GCM',length:256},false,['encrypt','decrypt']);}finally{bytes.fill(0);}
}
const aad=(owner:string,id:string)=>utf8.encode('lumen-inbox-offline:1:'+owner+':'+id);
export async function sealOffline(key:CryptoKey,owner:string,id:string,value:unknown):Promise<Sealed>{
 const clear=utf8.encode(JSON.stringify(value));if(clear.byteLength>OFFLINE_LIMIT){clear.fill(0);throw Error('Diese Offlinekopie ist zu groß.');}
 const iv=crypto.getRandomValues(new Uint8Array(12));
 try{return {iv,ciphertext:await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad(owner,id)},key,clear)};}finally{clear.fill(0);}
}
export async function openOffline<T>(key:CryptoKey,owner:string,id:string,value:Sealed):Promise<T>{
 if(!(value.iv instanceof Uint8Array)||value.iv.byteLength!==12||!(value.ciphertext instanceof ArrayBuffer)||value.ciphertext.byteLength>OFFLINE_LIMIT+16)throw Error('Ungültige Offlinekopie.');
 const clear=new Uint8Array(await crypto.subtle.decrypt({name:'AES-GCM',iv:value.iv as BufferSource,additionalData:aad(owner,id)},key,value.ciphertext));
 try{return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(clear));}finally{clear.fill(0);}
}
