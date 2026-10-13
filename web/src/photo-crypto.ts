// Versioned photo envelope; AES-GCM parts use distinct IVs under a per-asset HKDF key.
// The server stores ciphertext only. Each new encryption MUST use a fresh asset UUID.
export const CHUNK = 1024 * 1024;
export const MAX_PHOTO = 64 * CHUNK;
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
const iv = (part: number) => { const b = new Uint8Array(12); new DataView(b.buffer).setUint32(8,part); return b; };
const aad = (vault: string, asset: string, part: number, size: number) => text(`Lumen Photos v1:${vault}:${asset}:${part}:${size}`);
async function assetKey(key: CryptoKey, vault: string, asset: string) {
  return derive(key, vault, "Lumen Photos asset v1:" + asset);
}
export async function encryptPhoto(key: CryptoKey, vault: string, asset: string, original: Blob, metadata: PhotoMeta, preview: Blob, signal?: AbortSignal) {
  if (!original.size || original.size > MAX_PHOTO || preview.size > 262128 || original.size !== metadata.size) throw Error("Maximal 64 MiB pro geschütztem Foto.");
  const aes = await assetKey(key,vault,asset);
  async function encrypt(data: Uint8Array, part: number) {
    signal?.throwIfAborted();
    try { return await crypto.subtle.encrypt({name:"AES-GCM",iv:iv(part),additionalData:aad(vault,asset,part,original.size)},aes,data as BufferSource); }
    finally { data.fill(0); }
  }
  const meta = await encrypt(text(JSON.stringify(metadata)),0);
  if (meta.byteLength > 16384) throw Error("Fotometadaten zu groß.");
  const thumb = await encrypt(new Uint8Array(await preview.arrayBuffer()),1);
  const header = new Uint8Array(24), view = new DataView(header.buffer);
  header.set(text("LMPHOT01")); view.setUint32(8,meta.byteLength); view.setUint32(12,thumb.byteLength); view.setBigUint64(16,BigInt(original.size));
  const parts: BlobPart[] = [header,meta,thumb];
  for (let offset=0,index=2;offset<original.size;offset+=CHUNK,index++) parts.push(await encrypt(new Uint8Array(await original.slice(offset,offset+CHUNK).arrayBuffer()),index));
  signal?.throwIfAborted();
  return new Blob(parts,{type:"application/octet-stream"});
}
function header(data: ArrayBuffer) {
  if (data.byteLength<24 || new TextDecoder().decode(data.slice(0,8)) !== "LMPHOT01") throw Error("Ungültige geschützte Fotodatei.");
  const view = new DataView(data), meta = view.getUint32(8), preview = view.getUint32(12), size=Number(view.getBigUint64(16));
  if (meta<16 || meta>16384 || preview<16 || preview>262144 || size<1 || size>MAX_PHOTO || data.byteLength<24+meta+preview) throw Error("Geschütztes Foto ist unvollständig.");
  return {meta,preview,size,offset:24+meta+preview};
}
export async function decryptHeader(key: CryptoKey, vault: string, asset: string, data: ArrayBuffer) {
  const h=header(data), aes=await assetKey(key,vault,asset);
  const plain = await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(0),additionalData:aad(vault,asset,0,h.size)},aes,data.slice(24,24+h.meta));
  let meta: PhotoMeta;
  try { meta=JSON.parse(new TextDecoder().decode(plain)); } finally { new Uint8Array(plain).fill(0); }
  if (typeof meta.name!=="string" || meta.name.length>255 || !["image/jpeg","image/png","image/webp"].includes(meta.type) || meta.size!==h.size || !Number.isFinite(meta.modified)) throw Error("Ungültige Fotometadaten.");
  const preview = await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(1),additionalData:aad(vault,asset,1,h.size)},aes,data.slice(24+h.meta,h.offset));
  const blob=new Blob([preview],{type:"image/jpeg"}); new Uint8Array(preview).fill(0);
  return {meta,preview:blob};
}
export async function decryptPhoto(key: CryptoKey, vault: string, asset: string, data: ArrayBuffer, signal?: AbortSignal) {
  const h=header(data), expected=h.offset+h.size+Math.ceil(h.size/CHUNK)*16;
  if (data.byteLength!==expected) throw Error("Geschütztes Foto ist unvollständig.");
  const {meta}=await decryptHeader(key,vault,asset,data), aes=await assetKey(key,vault,asset);
  const parts: BlobPart[]=[];
  for(let offset=h.offset, remaining=h.size,index=2;remaining>0;index++) {
    signal?.throwIfAborted(); const size=Math.min(remaining,CHUNK);
    const plain=await crypto.subtle.decrypt({name:"AES-GCM",iv:iv(index),additionalData:aad(vault,asset,index,h.size)},aes,data.slice(offset,offset+size+16));
    parts.push(new Blob([plain])); new Uint8Array(plain).fill(0); offset+=size+16; remaining-=size;
  }
  signal?.throwIfAborted(); return {meta,blob:new Blob(parts,{type:meta.type})};
}
export async function photoPreview(file: File) {
  if (!["image/jpeg","image/png","image/webp"].includes(file.type) || !file.size || file.size>MAX_PHOTO) throw Error("JPEG, PNG oder WebP bis 64 MiB auswählen.");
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
