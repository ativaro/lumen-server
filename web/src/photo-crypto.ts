// Versioned photo envelope; AES-GCM parts use distinct IVs under a per-asset HKDF key.
// The server stores ciphertext only. Each new encryption MUST use a fresh asset UUID.
export const CHUNK = 1024 * 1024;
const text = (s: string) => new TextEncoder().encode(s);
export const b64 = (a: Uint8Array) => { let s = ""; for (const b of a) s += String.fromCharCode(b); return btoa(s); };
export const unb64 = (s: string) => Uint8Array.from(atob(s), c => c.charCodeAt(0));
export type Recovery = { iv: string; ciphertext: string };
export type PhotoMeta = { name: string; type: string; size: number; modified: number };
const context = (vault: string) => "Lumen Photos recovery v1:" + vault;
export async function master(raw: Uint8Array) {
  if (raw.length !== 32) throw Error("Ungültiger Fotoschlüssel.");
  return crypto.subtle.importKey("raw", raw as BufferSource, "HKDF", false, ["deriveKey"]);
}
async function derive(key: CryptoKey, salt: string, info: string) {
  return crypto.subtle.deriveKey({name:"HKDF", hash:"SHA-256", salt:text(salt), info:text(info)}, key, {name:"AES-GCM", length:256}, false, ["encrypt","decrypt"]);
}
export function newRecovery() {
  return "LFP1-" + Array.from(crypto.getRandomValues(new Uint8Array(32)), b => b.toString(16).padStart(2,"0")).join("").toUpperCase().match(/.{8}/g)!.join("-");
}
export function confirmsRecovery(input: string, code: string) {
  const clean = input.replace(/[\s-]/g, "").toUpperCase();
  return clean === code.replace(/-/g, "").toUpperCase() || clean === code.slice(-8).toUpperCase();
}
async function recoveryKey(code: string, vault: string) {
  const clean = code.trim().replace(/-/g, "");
  if (!/^LFP1[0-9a-fA-F]{64}$/.test(clean)) throw Error("Ungültiger Wiederherstellungsschlüssel.");
  const raw = Uint8Array.from(clean.slice(4).match(/../g)!, part => parseInt(part,16));
  try { return await derive(await master(raw), vault, context(vault)); } finally { raw.fill(0); }
}
export async function wrapRecovery(raw: Uint8Array, code: string, vault: string): Promise<Recovery> {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const ciphertext = await crypto.subtle.encrypt({name:"AES-GCM", iv, additionalData:text(context(vault))}, await recoveryKey(code,vault), raw as BufferSource);
  return {iv:b64(iv), ciphertext:b64(new Uint8Array(ciphertext))};
}
export async function recover(wrapper: Recovery, code: string, vault: string) {
  return new Uint8Array(await crypto.subtle.decrypt({name:"AES-GCM", iv:unb64(wrapper.iv), additionalData:text(context(vault))}, await recoveryKey(code,vault), unb64(wrapper.ciphertext)));
}
// The public deposit key can seal new photos, but cannot open any stored photo.
export type Deposit = { public_key: string; private_key: Recovery };
const depositContext = (vault:string) => text("Lumen Photos deposit v1:"+vault);
export async function createDeposit(key:CryptoKey,vault:string):Promise<Deposit> {
  const pair=await crypto.subtle.generateKey({name:"RSA-OAEP",modulusLength:3072,publicExponent:new Uint8Array([1,0,1]),hash:"SHA-256"},true,["encrypt","decrypt"]);
  const privateBytes=new Uint8Array(await crypto.subtle.exportKey("pkcs8",pair.privateKey));
  try {
    const iv=crypto.getRandomValues(new Uint8Array(12));
    const ciphertext=await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:depositContext(vault)},await derive(key,vault,"Lumen Photos deposit private v1"),privateBytes);
    return {public_key:b64(new Uint8Array(await crypto.subtle.exportKey("spki",pair.publicKey))),private_key:{iv:b64(iv),ciphertext:b64(new Uint8Array(ciphertext))}};
  } finally { privateBytes.fill(0); }
}
export async function depositPublic(value:Deposit) {
  return crypto.subtle.importKey("spki",unb64(value.public_key),{name:"RSA-OAEP",hash:"SHA-256"},false,["encrypt"]);
}
export async function depositPrivate(key:CryptoKey,vault:string,value:Deposit) {
  const bytes=await crypto.subtle.decrypt({name:"AES-GCM",iv:unb64(value.private_key.iv),additionalData:depositContext(vault)},await derive(key,vault,"Lumen Photos deposit private v1"),unb64(value.private_key.ciphertext));
  try {return await crypto.subtle.importKey("pkcs8",bytes,{name:"RSA-OAEP",hash:"SHA-256"},false,["decrypt"]);}
  finally {new Uint8Array(bytes).fill(0);}
}
const iv = (part: number) => { const b = new Uint8Array(12); new DataView(b.buffer).setUint32(8,part); return b; };
const aad = (vault: string, asset: string, part: number, size: number, version=1) => text(`Lumen Photos v${version}:${vault}:${asset}:${part}:${size}`);
async function assetKey(key: CryptoKey, vault: string, asset: string) {
  return derive(key, vault, "Lumen Photos asset v1:" + asset);
}
export async function encryptPhoto(key: CryptoKey | null, vault: string, asset: string, original: Blob, metadata: PhotoMeta, preview: Blob, signal?: AbortSignal, publicKey?:CryptoKey) {
  if (!Number.isSafeInteger(original.size) || original.size<1 || Math.ceil(original.size/CHUNK)>0xfffffffe || preview.size>262128 || original.size!==metadata.size) throw Error("Ungültige Fotogröße oder Vorschau.");
  const version=publicKey ? 2 : 1;
  let wrapped=new Uint8Array(0), aes:CryptoKey;
  if(publicKey) {
    const raw=crypto.getRandomValues(new Uint8Array(32));
    try {
      wrapped=new Uint8Array(await crypto.subtle.encrypt({name:"RSA-OAEP",label:text(`Lumen Photos v2:${vault}:${asset}`)},publicKey,raw));
      aes=await assetKey(await master(raw),vault,asset);
    } finally {raw.fill(0);}
  } else {if(!key)throw Error("Fotos sind gesperrt.");aes=await assetKey(key,vault,asset);}
  async function encrypt(data: Uint8Array, part: number) {
    signal?.throwIfAborted();
    try { return await crypto.subtle.encrypt({name:"AES-GCM",iv:iv(part),additionalData:aad(vault,asset,part,original.size,version)},aes,data as BufferSource); }
    finally { data.fill(0); }
  }
  const meta = await encrypt(text(JSON.stringify(metadata)),0);
  if (wrapped.byteLength+meta.byteLength > 16384) throw Error("Fotometadaten zu groß.");
  const thumb = await encrypt(new Uint8Array(await preview.arrayBuffer()),1);
  const header = new Uint8Array(24), view = new DataView(header.buffer);
  header.set(text(version===2 ? "LMPHOT02" : "LMPHOT01")); view.setUint32(8,wrapped.byteLength+meta.byteLength); view.setUint32(12,thumb.byteLength); view.setBigUint64(16,BigInt(original.size));
  const parts: BlobPart[] = [header,wrapped,meta,thumb];
  for (let offset=0,index=2;offset<original.size;offset+=CHUNK,index++) parts.push(await encrypt(new Uint8Array(await original.slice(offset,offset+CHUNK).arrayBuffer()),index));
  signal?.throwIfAborted();
  return new Blob(parts,{type:"application/octet-stream"});
}
function header(data: ArrayBuffer) {
  const magic=new TextDecoder().decode(data.slice(0,8)), version=magic==="LMPHOT02" ? 2 : 1;
  if (data.byteLength<24 || !["LMPHOT01","LMPHOT02"].includes(magic)) throw Error("Ungültige geschützte Fotodatei.");
  const view = new DataView(data), meta = view.getUint32(8), preview = view.getUint32(12), size=Number(view.getBigUint64(16));
  if (meta<(version===2 ? 400 : 16) || meta>16384 || preview<16 || preview>262144 || size<1 || !Number.isSafeInteger(size) || Math.ceil(size/CHUNK)>0xfffffffe || data.byteLength<24+meta+preview) throw Error("Geschütztes Foto ist unvollständig.");
  return {meta,preview,size,version,offset:24+meta+preview};
}
async function readAssetKey(key:CryptoKey,vault:string,asset:string,data:ArrayBuffer,privateKey?:CryptoKey) {
  if(header(data).version===1)return assetKey(key,vault,asset);
  if(!privateKey)throw Error("Fotos sind gesperrt.");
  const raw=await crypto.subtle.decrypt({name:"RSA-OAEP",label:text(`Lumen Photos v2:${vault}:${asset}`)},privateKey,data.slice(24,408));
  try {return await assetKey(await master(new Uint8Array(raw)),vault,asset);}
  finally {new Uint8Array(raw).fill(0);}
}
export async function decryptHeader(key: CryptoKey, vault: string, asset: string, data: ArrayBuffer, privateKey?:CryptoKey) {
  const h=header(data), aes=await readAssetKey(key,vault,asset,data,privateKey);
  const plain = await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(0),additionalData:aad(vault,asset,0,h.size,h.version)},aes,data.slice(h.version===2 ? 408 : 24,24+h.meta));
  let meta: PhotoMeta;
  try { meta=JSON.parse(new TextDecoder().decode(plain)); } finally { new Uint8Array(plain).fill(0); }
  if (typeof meta.name!=="string" || meta.name.length>255 || !["image/jpeg","image/png","image/webp"].includes(meta.type) || meta.size!==h.size || !Number.isFinite(meta.modified)) throw Error("Ungültige Fotometadaten.");
  const preview = await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(1),additionalData:aad(vault,asset,1,h.size,h.version)},aes,data.slice(24+h.meta,h.offset));
  const blob=new Blob([preview],{type:"image/jpeg"}); new Uint8Array(preview).fill(0);
  return {meta,preview:blob};
}
export async function decryptPhoto(key: CryptoKey, vault: string, asset: string, data: ArrayBuffer, signal?: AbortSignal, privateKey?:CryptoKey) {
  const h=header(data), expected=h.offset+h.size+Math.ceil(h.size/CHUNK)*16;
  if (data.byteLength!==expected) throw Error("Geschütztes Foto ist unvollständig.");
  const {meta}=await decryptHeader(key,vault,asset,data,privateKey), aes=await readAssetKey(key,vault,asset,data,privateKey);
  const parts: BlobPart[]=[];
  for(let offset=h.offset, remaining=h.size,index=2;remaining>0;index++) {
    signal?.throwIfAborted(); const size=Math.min(remaining,CHUNK);
    const plain=await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(index),additionalData:aad(vault,asset,index,h.size,h.version)},aes,data.slice(offset,offset+size+16));
    parts.push(new Blob([plain])); new Uint8Array(plain).fill(0); offset+=size+16; remaining-=size;
  }
  signal?.throwIfAborted(); return {meta,blob:new Blob(parts,{type:meta.type})};
}
export async function photoPreview(file: File) {
  if (!["image/jpeg","image/png","image/webp"].includes(file.type) || !file.size) throw Error("JPEG, PNG oder WebP auswählen.");
  const image=await createImageBitmap(file,{imageOrientation:"from-image"});
  try {
    const scale=Math.min(1,512/Math.max(image.width,image.height));
    const canvas=document.createElement("canvas"); canvas.width=Math.max(1,Math.round(image.width*scale)); canvas.height=Math.max(1,Math.round(image.height*scale));
    const ctx=canvas.getContext("2d"); if(!ctx) throw Error("Vorschau konnte nicht erstellt werden.");
    ctx.fillStyle="white";ctx.fillRect(0,0,canvas.width,canvas.height);ctx.drawImage(image,0,0,canvas.width,canvas.height);
    try { return await new Promise<Blob>((resolve,reject)=>canvas.toBlob(blob=>blob ? resolve(blob) : reject(Error("Vorschau konnte nicht erstellt werden.")),"image/jpeg",0.8)); }
    finally { canvas.width=canvas.height=0; }
  } finally { image.close(); }
}
