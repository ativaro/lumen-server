import { accountFetch } from "./account-request.ts";
import { useEffect, useRef, useState } from "react";
import { LockKeyhole, KeyRound, Plus, X, Trash2 } from "lucide-react";
import { createSHA256 } from "hash-wasm";
import { api, csrf } from "./api";
import { tr } from "./i18n";
import type { Photo } from "./photos";
import { PurgeDialog, type PurgeStays } from "./purge";
import { enroll, unlockPasskey, type Wrapper } from "./vault-passkey";
import { b64, unb64, master, newRecovery, confirmsRecovery, wrapRecovery, recover, encryptPhoto, decryptHeader, decryptPhoto, photoPreview, createDeposit, depositPublic, depositPrivate, type Deposit, type Recovery, type PhotoMeta } from "./photo-crypto";

type Config = { id: string; user_id: string; revision: number; recovery: Recovery; passkey: Wrapper; deposit: Deposit | null };
type Asset = { id: string; revision: number; created: string; trashed: boolean };
type Card = Asset & { meta: PhotoMeta; url: string };
type Page = { items: Asset[]; next_cursor: string | null };
type Setup = { id: string; code: string; raw: Uint8Array };
const path = "/photos/locked";
const passkeyContext = (id: string, user: string) => `lumen.photos.passkey.v1:${location.origin}:${user}:${id}`;

export default function LockedPhotos({ user, writable=false, incoming=[], moved, cancelIncoming }: {
  user: string; writable?: boolean; incoming?: Photo[]; moved?: (id:string)=>void; cancelIncoming?:()=>void;
}) {
  // WKWebView passkeys need associated domains for every configured server.
  // The native shell supplies a system-browser handoff; recovery needs only WebCrypto.
  const embedded = new URLSearchParams(location.search).get("presentation") === "mobile";
  const [config,setConfig]=useState<Config | null | undefined>(undefined), [unlocked,setUnlocked]=useState(false);
  const [setup,setSetup]=useState<Setup | null>(null), [confirmation,setConfirmation]=useState(""), [recovery,setRecovery]=useState("");
  const [showRecovery,setShowRecovery]=useState(embedded), [busy,setBusy]=useState(false), [error,setError]=useState("");
  const [cards,setCards]=useState<Card[]>([]), [next,setNext]=useState<string | null>(null), [cursor,setCursor]=useState<string | null>(null);
  const [history,setHistory]=useState<(string | null)[]>([]), [trash,setTrash]=useState(false), [revision,setRevision]=useState(0);
  const [opened,setOpened]=useState<{ meta:PhotoMeta; url:string } | null>(null), [progress,setProgress]=useState("");
  const [doomed,setDoomed]=useState<{items:{id:string;name:string}[]; stays:PurgeStays[]; confirmation:string|null} | null>(null);
  const [returning,setReturning]=useState<Card|null>(null), [returnName,setReturnName]=useState(""), [notice,setNotice]=useState("");
  const transfers=useRef(new Map<string,{id:string; encrypted:Blob; sha256:string}>());
  const restored=useRef(new Map<string,{id:string;sha256:string}>());
  const key=useRef<CryptoKey | null>(null), staged=useRef<Setup | null>(null), requests=useRef(new AbortController());
  const privateKey=useRef<CryptoKey | null>(null);
  const generation=useRef(0), urls=useRef(new Set<string>()), dialog=useRef<HTMLDialogElement>(null);
  const fileInput=useRef<HTMLInputElement>(null), live=useRef(true), lastInput=useRef(Date.now());
  function revoke(url: string) { URL.revokeObjectURL(url); urls.current.delete(url); }
  function makeURL(blob: Blob) { const url=URL.createObjectURL(blob);urls.current.add(url);return url; }
  function lock() {
    generation.current++;requests.current.abort();requests.current=new AbortController();key.current=null;privateKey.current=null;
    staged.current?.raw.fill(0);staged.current=null;
    for(const url of urls.current)URL.revokeObjectURL(url);urls.current.clear();
    transfers.current.clear();restored.current.clear();
    setSetup(null);setConfirmation("");setRecovery("");setUnlocked(false);setCards([]);setOpened(null);setReturning(null);setDoomed(null);setNotice("");setBusy(false);setProgress("");
  }
  useEffect(()=>{
    live.current=true;
    const c=new AbortController();
    api<Config | null>(path,undefined,undefined,c.signal).then(setConfig).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    const activity=()=>{lastInput.current=Date.now();};
    const hide=()=>{if(document.hidden)lock();};
    const timer=window.setInterval(()=>{if((key.current||staged.current)&&Date.now()-lastInput.current>5*60_000)lock();},10_000);
    document.addEventListener("visibilitychange",hide);window.addEventListener("pagehide",lock);
    document.addEventListener("pointerdown",activity);document.addEventListener("keydown",activity);
    return ()=>{live.current=false;c.abort();lock();window.clearInterval(timer);document.removeEventListener("visibilitychange",hide);window.removeEventListener("pagehide",lock);document.removeEventListener("pointerdown",activity);document.removeEventListener("keydown",activity);};
  },[user]);
  useEffect(()=>{if(opened)dialog.current?.showModal();else dialog.current?.close();},[opened]);
  useEffect(()=>{
    if(!unlocked||!config||!key.current)return;
    const c=new AbortController(), version=generation.current, currentKey=key.current;
    const abort=()=>c.abort();requests.current.signal.addEventListener("abort",abort,{once:true});
    const old=cards;setCards([]);old.forEach(card=>revoke(card.url));setNext(null);setBusy(true);
    (async()=>{
      const page=await api<Page>(`${path}/assets?trash=${trash}${cursor ? "&after="+cursor : ""}`,undefined,undefined,c.signal);
      const loaded:Card[]=[];
      // One preview at a time keeps decoded buffers bounded; each page has at most 30.
      try {
        for(const asset of page.items) {
          const response=await accountFetch(`/api${path}/assets/${asset.id}/header`,{signal:c.signal});
          if(!response.ok)throw Error(tr("Geschütztes Foto konnte nicht geladen werden."));
          const opened=await decryptHeader(currentKey,config.id,asset.id,await response.arrayBuffer(),privateKey.current??undefined);
          c.signal.throwIfAborted();if(version!==generation.current)return;
          loaded.push({...asset,meta:opened.meta,url:makeURL(opened.preview)});
        }
        if(!c.signal.aborted&&version===generation.current){setCards(loaded);setNext(page.next_cursor);}
      } catch(e) {loaded.forEach(card=>revoke(card.url));throw e;}
    })().catch(e=>{if(!c.signal.aborted&&version===generation.current)setError(e.message);})
      .finally(()=>{if(!c.signal.aborted&&version===generation.current)setBusy(false);});
    return ()=>{c.abort();requests.current.signal.removeEventListener("abort",abort);};
  },[unlocked,config?.id,cursor,trash,revision]);
  async function run(action:(signal:AbortSignal, version:number)=>Promise<void>) {
    if(busy)return;setBusy(true);setError("");const version=generation.current,signal=requests.current.signal;
    try {await action(signal,version);} catch(e){if(!signal.aborted&&live.current&&version===generation.current)setError(tr((e as Error).message));}
    finally{if(live.current&&version===generation.current){setBusy(false);setProgress("");}}
  }
  function beginSetup() {
    const value={id:crypto.randomUUID(),code:newRecovery(),raw:crypto.getRandomValues(new Uint8Array(32))};
    staged.current?.raw.fill(0);staged.current=value;setSetup(value);lastInput.current=Date.now();
  }
  async function passkey(raw:Uint8Array,id:string,signal:AbortSignal) {
    if(embedded)throw Error(tr("Passkeys bitte im Browser einrichten. Einen bestehenden Ordner kannst du hier mit deinem Wiederherstellungsschlüssel öffnen."));
    const context=passkeyContext(id,user);
    try {
      await enroll(context,"photo:"+id,{password:b64(raw),keyFile:""},signal,"Photos");
      const wrapper=JSON.parse(localStorage.getItem(context)!);
      if(!wrapper)throw Error(tr("Passkey konnte nicht gespeichert werden."));
      return wrapper as Wrapper;
    } finally {localStorage.removeItem(context);}
  }
  async function finishSetup() {
    if(!setup||!confirmsRecovery(confirmation,setup.code))return;
    const pending=setup;
    await run(async(signal,version)=>{
      const wrapped=await wrapRecovery(pending.raw,pending.code,pending.id);
      const credential=await passkey(pending.raw,pending.id,signal);
      const newKey=await master(pending.raw), deposit=await createDeposit(newKey,pending.id);
      signal.throwIfAborted();if(version!==generation.current)return;
      const created=await api<Config>(path,{id:pending.id,recovery:wrapped,passkey:credential,deposit},undefined,signal);
      signal.throwIfAborted();const reader=await depositPrivate(newKey,pending.id,deposit);
      signal.throwIfAborted();if(version!==generation.current)return;
      key.current=newKey;privateKey.current=reader;pending.raw.fill(0);staged.current=null;
      setSetup(null);setConfirmation("");setConfig(created);setUnlocked(true);
    });
  }
  async function unlock(useRecovery=false) {
    if(!config)return;
    await run(async(signal,version)=>{
      let raw:Uint8Array;
      if(useRecovery)raw=await recover(config.recovery,recovery,config.id);
      else {
        const context=passkeyContext(config.id,user);
        try {localStorage.setItem(context,JSON.stringify(config.passkey));const bundle=await unlockPasskey(context,signal);raw=unb64(bundle.password);}
        finally{localStorage.removeItem(context);}
      }
      try {
        // AES-GCM authentication verifies the selected key wrapper before importing the key.
        signal.throwIfAborted();const openedKey=await master(raw);if(version!==generation.current)return;
        let current=config;
        if(!current.deposit) {
          const deposit=await createDeposit(openedKey,current.id);
          signal.throwIfAborted();if(version!==generation.current)return;
          try {current=await api<Config>(path+"/deposit",{revision:current.revision,deposit},"PUT",signal);}
          catch(error) {signal.throwIfAborted();const latest=await api<Config>(path,undefined,undefined,signal);if(!latest.deposit)throw error;current=latest;}
        }
        const reader=await depositPrivate(openedKey,current.id,current.deposit!);
        signal.throwIfAborted();if(version!==generation.current)return;
        key.current=openedKey;privateKey.current=reader;setConfig(current);setUnlocked(true);setRecovery("");setShowRecovery(false);lastInput.current=Date.now();
      } finally{raw.fill(0);}
    });
  }
  async function upload(files:FileList | null) {
    if(!files||!config||!key.current)return;
    const chosen=Array.from(files), currentKey=key.current;
    if(chosen.length>100){setError(tr("Bitte höchstens 100 Fotos auf einmal auswählen."));return;}
    await run(async(signal,version)=>{
      let done=0;
      for(const file of chosen) {
        signal.throwIfAborted();setProgress(`${done+1} / ${chosen.length} · ${file.name}`);
        const preview=await photoPreview(file), id=crypto.randomUUID();
        const encrypted=await encryptPhoto(currentKey,config.id,id,file,{name:file.name,type:file.type,size:file.size,modified:file.lastModified},preview,signal,await depositPublic(config.deposit!));
        signal.throwIfAborted();
        const response=await accountFetch(`/api${path}/assets/${id}`,{method:"PUT",signal,headers:{"Content-Type":"application/octet-stream","X-Lumen-CSRF":csrf},body:encrypted});
        if(!response.ok){const detail=await response.json().catch(()=>null);throw Error(tr(typeof detail?.detail==="string" ? detail.detail : "Geschütztes Foto konnte nicht gespeichert werden."));}
        done++;
      }
      if(version===generation.current){setTrash(false);setCursor(null);setHistory([]);setRevision(n=>n+1);}
    });
    if(fileInput.current)fileInput.current.value="";
  }
  async function digest(blob:Blob) {
    const hash=await createSHA256();hash.init();
    for(let offset=0;offset<blob.size;offset+=1024*1024) {
      const bytes=new Uint8Array(await blob.slice(offset,offset+1024*1024).arrayBuffer());
      try {hash.update(bytes);} finally {bytes.fill(0);}
    }
    return hash.digest("hex");
  }
  async function contentBlob(url:string,signal:AbortSignal) {
    const response=await accountFetch(url,{signal,cache:"no-store"});
    if(!response.ok){const detail=await response.json().catch(()=>null);throw Error(tr(typeof detail?.detail==="string"?detail.detail:"Foto konnte nicht geladen werden."));}
    return response.blob();
  }
  async function moveIn() {
    if(!config?.deposit||!incoming.length||incoming.some(p=>!p.can_write))return;
    const chosen=[...incoming];
    await run(async(signal,version)=>{
      let count=0;
      try {for(const photo of chosen) {
        signal.throwIfAborted();setProgress(`${count+1} / ${chosen.length} · ${photo.name}`);
        let transfer=transfers.current.get(photo.id);
        if(!transfer) {
          const file=await api<Photo & {sha256:string}>(`/files/${photo.id}`,undefined,undefined,signal);
          if(file.revision!==photo.revision)throw Error(tr("Das Foto wurde inzwischen geändert. Bitte neu auswählen."));
          const original=await contentBlob(`/api/files/${photo.id}/content`,signal);
          if(await digest(original)!==file.sha256)throw Error(tr("Übertragungsprüfung fehlgeschlagen."));
          const image=new File([original],file.name,{type:file.mime,lastModified:new Date(file.created).getTime()});
          const preview=await photoPreview(image),id=crypto.randomUUID();
          const encrypted=await encryptPhoto(null,config.id,id,image,{name:image.name,type:image.type,size:image.size,modified:image.lastModified},preview,signal,await depositPublic(config.deposit!));
          transfer={id,encrypted,sha256:file.sha256};transfers.current.set(photo.id,transfer);
        }
        const response=await accountFetch(`/api${path}/assets/${transfer.id}`,{method:"PUT",signal,headers:{"Content-Type":"application/octet-stream","X-Lumen-CSRF":csrf},body:transfer.encrypted});
        if(!response.ok){const detail=await response.json().catch(()=>null);throw Error(tr(typeof detail?.detail==="string"?detail.detail:"Geschütztes Foto konnte nicht gespeichert werden."));}
        const stored=await contentBlob(`/api${path}/assets/${transfer.id}/content`,signal);
        if(await digest(stored)!==await digest(transfer.encrypted))throw Error(tr("Übertragungsprüfung fehlgeschlagen."));
        signal.throwIfAborted();
        await api(`${path}/assets/${transfer.id}/move-in`,{source_id:photo.id,revision:photo.revision,sha256:transfer.sha256},undefined,signal);
        if(version!==generation.current)return;
        transfers.current.delete(photo.id);moved?.(photo.id);count++;
        setNotice(`${count} / ${chosen.length} ${tr("Fotos verschoben.")}`);
      }} finally {if(version===generation.current){setTrash(false);setCursor(null);setHistory([]);setRevision(n=>n+1);}}
    });
  }
  async function moveOut(card:Card) {
    if(!config||!key.current||!writable)return;
    const currentKey=key.current;
    await run(async(signal,version)=>{
      let output=restored.current.get(card.id);
      if(!output) {
        const encrypted=await contentBlob(`/api${path}/assets/${card.id}/content`,signal);
        const plain=await decryptPhoto(currentKey,config.id,card.id,await encrypted.arrayBuffer(),signal,privateKey.current??undefined);
        const checksum=await digest(plain.blob), form=new FormData();
        form.set("photos","true");form.set("request_id",card.id);form.set("sha256",checksum);
        form.set("file",new File([plain.blob],returnName.trim(),{type:plain.meta.type,lastModified:plain.meta.modified}));
        signal.throwIfAborted();
        const file=await api<{id:string}>("/files",form,undefined,signal);
        output={id:file.id,sha256:checksum};restored.current.set(card.id,output);
      }
      await api(`${path}/assets/${card.id}/move-out`,{file_id:output.id,revision:card.revision,sha256:output.sha256},undefined,signal);
      if(version===generation.current){restored.current.delete(card.id);setReturning(null);setRevision(n=>n+1);setNotice(tr("Foto zurück in Photos verschoben."));}
    });
  }
  async function open(card:Card) {
    if(!config||!key.current)return;const currentKey=key.current;
    await run(async(signal,version)=>{
      const response=await accountFetch(`/api${path}/assets/${card.id}/content`,{signal});
      if(!response.ok)throw Error(tr("Geschütztes Foto konnte nicht geladen werden."));
      const result=await decryptPhoto(currentKey,config.id,card.id,await response.arrayBuffer(),signal,privateKey.current??undefined);
      if(version===generation.current)setOpened({meta:result.meta,url:makeURL(result.blob)});
    });
  }
  async function askPurge(target:{all:true}|{ids:string[]}) {
    await run(async(signal,version)=>{
      const shown=await api<NonNullable<typeof doomed>>("/trash/locked",target,undefined,signal);
      if(version===generation.current)setDoomed(shown);
    });
  }
  async function purge() {
    if(!doomed)return;
    const shown=doomed;
    await run(async(signal,version)=>{
      try {await api("/trash/locked",{ids:shown.items.map(item=>item.id),confirmation:shown.confirmation},undefined,signal);}
      finally {if(version===generation.current){setDoomed(null);setCursor(null);setHistory([]);setRevision(n=>n+1);}}
    });
  }
  // The server knows no names; those of the photos open here stand in, numbered for the others.
  const doomedRows=(doomed?.items??[]).map((item,index)=>({key:item.id,name:cards.find(card=>card.id===item.id)?.meta.name??`${item.name} ${index+1}`}));
  function closePhoto(){if(opened)revoke(opened.url);setOpened(null);}
  function saveRecovery(){if(!setup)return;const url=makeURL(new Blob([`Photos · ${setup.id}\n${setup.code}\n`],{type:"text/plain"}));const a=document.createElement("a");a.href=url;a.download="Photos-Wiederherstellung.txt";a.click();setTimeout(()=>revoke(url),1000);}
  const secure=window.isSecureContext&&!!crypto.subtle;
  const passkeyHost=!/^\d+\.\d+\.\d+\.\d+$/.test(location.hostname)&&!location.hostname.includes(":");
  const passkeyAvailable=passkeyHost&&!embedded;
  return <section className="photo-locked">
    <header className="photos-section-title"><div><h2>{tr("Gesperrter Ordner")}</h2><p>{tr("Nur für dich. Fotos, Dateinamen und Vorschauen werden im Browser verschlüsselt.")}</p></div>{unlocked&&<button onClick={lock}><LockKeyhole size={18}/>{tr("Jetzt sperren")}</button>}</header>
    {!!incoming.length&&<div className="photo-lock-panel"><p>{incoming.length} {tr(incoming.length===1 ? "Foto zum Verschieben ausgewählt." : "Fotos zum Verschieben ausgewählt.")}</p><p>{tr("Die Originale werden ohne Entsperren verschlüsselt übertragen und aus Drive entfernt. Albenzuordnungen, Favoriten, Bildnotizen und Analyseergebnisse werden entfernt. Separate Kopien, Notizen und Backups bleiben unverändert.")}</p>{config&&!config.deposit&&<p>{tr("Bitte einmal entsperren, um das Verschieben ohne Entsperren einzurichten. Bestehende Fotos bleiben unverändert.")}</p>}<div className="inline-actions"><button className="primary" disabled={busy||!config?.deposit||incoming.some(p=>!p.can_write)} onClick={()=>void moveIn()}>{tr("Ausgewählte Fotos verschieben")}</button><button disabled={busy} onClick={cancelIncoming}>{tr("Abbrechen")}</button></div></div>}
    {!passkeyHost&&<p role="alert">{tr("Passkeys benötigen einen Hostnamen über HTTPS oder localhost. Mit einer IP-Adresse ist nur die Wiederherstellung möglich.")}</p>}
    {!secure ? <p role="alert">{tr("Für den gesperrten Ordner ist HTTPS oder localhost erforderlich.")}</p> : config===undefined ? <p role="status">{tr("Wird geladen …")}</p> : !config ? <div className="photo-lock-panel">
      <LockKeyhole size={32}/><h3>{tr("Dein privater Fotoordner")}</h3><p>{tr("Du brauchst einen Passkey mit sicherer Schlüsselableitung und deinen Wiederherstellungsschlüssel. Lumen kann verlorene Schlüssel nicht zurücksetzen.")}</p>
      {!setup ? <button className="primary" disabled={!passkeyAvailable} onClick={beginSetup}>{tr("Gesperrten Ordner einrichten")}</button> : <>
        <p>{tr("Bewahre diesen Schlüssel außerhalb von Lumen sicher auf. Er kann deinen Fotoordner ohne Passkey öffnen.")}</p><code className="photo-recovery-code">{setup.code}</code>
        <button onClick={saveRecovery}>{tr("Wiederherstellungsschlüssel herunterladen")}</button>
        <label>{tr("Wiederherstellungsschlüssel bestätigen")}<input autoComplete="off" spellCheck={false} aria-describedby="photo-recovery-confirm-hint" value={confirmation} onChange={e=>setConfirmation(e.target.value)}/></label>
        <p id="photo-recovery-confirm-hint">{tr("Füge den vollständigen Schlüssel ein oder gib seine letzten 8 Zeichen ein.")}</p>
        <button className="primary" disabled={busy||!confirmsRecovery(confirmation,setup.code)} onClick={finishSetup}><KeyRound size={18}/>{tr("Passkey einrichten")}</button><button disabled={busy} onClick={lock}>{tr("Abbrechen")}</button>
      </>}
    </div> : !unlocked ? <div className="photo-lock-panel"><LockKeyhole size={32}/><h3>{tr("Deine Fotos sind gesperrt")}</h3>{!embedded&&<button className="primary" disabled={busy||!passkeyAvailable} onClick={()=>unlock()}><KeyRound size={18}/>{tr("Mit Passkey entsperren")}</button>}<button disabled={busy} onClick={()=>setShowRecovery(v=>!v)}>{tr("Wiederherstellungsschlüssel verwenden")}</button>
      {showRecovery&&<form onSubmit={e=>{e.preventDefault();void unlock(true);}}><label>{tr("Wiederherstellungsschlüssel")}<input type="password" autoComplete="off" value={recovery} onChange={e=>setRecovery(e.target.value)} required/></label><button disabled={busy||!recovery.trim()}>{tr("Entsperren")}</button></form>}
    </div> : <>
      <p className="photos-intro">{tr("Automatische Sperre beim Verlassen der Ansicht, beim Wechsel des Browser-Tabs und nach 5 Minuten ohne Eingabe.")}</p>
      <div className="photos-actions"><input ref={fileInput} className="sr-only" type="file" accept="image/jpeg,image/png,image/webp" multiple onChange={e=>void upload(e.target.files)}/><button disabled={busy} onClick={()=>fileInput.current?.click()}><Plus size={18}/>{tr("Geschützte Fotos hinzufügen")}</button>
        <button disabled={busy} onClick={()=>{setTrash(v=>!v);setCursor(null);setHistory([]);}}><Trash2 size={18}/>{tr(trash ? "Geschützte Fotos anzeigen" : "Geschützten Papierkorb öffnen")}</button>
        {trash&&writable&&cards.length>0&&<button disabled={busy} onClick={()=>void askPurge({all:true})}><Trash2 size={18}/>{tr("Papierkorb leeren")}</button>}
        {!embedded&&<button disabled={busy} onClick={()=>{setShowRecovery(v=>!v);setRecovery("");}}>{tr("Passkey ersetzen")}</button>}</div>
      <p className="photo-lock-hint">{tr("JPEG, PNG und WebP. Dateien von deinem Gerät werden verschlüsselt hochgeladen. Bereits in Drive gespeicherte Kopien bleiben dort unverändert.")}</p>
      {showRecovery&&!embedded&&<form className="photo-lock-panel" onSubmit={e=>{e.preventDefault();void run(async(signal,version)=>{const raw=await recover(config.recovery,recovery,config.id);try{const wrapper=await passkey(raw,config.id,signal);const updated=await api<Config>(path,{revision:config.revision,passkey:wrapper},"PATCH",signal);if(version===generation.current){setConfig(updated);setRecovery("");setShowRecovery(false);}}finally{raw.fill(0);}});}}><label>{tr("Wiederherstellungsschlüssel")}<input type="password" autoComplete="off" required value={recovery} onChange={e=>setRecovery(e.target.value)}/></label><button disabled={busy||!recovery}>{tr("Neuen Passkey einrichten")}</button></form>}
      {returning&&<div className="photo-lock-panel" role="group" aria-label={tr("Zurück in Photos")}><strong>{returning.meta.name}</strong><label>{tr("Dateiname in Photos")}<input value={returnName} maxLength={200} disabled={busy||restored.current.has(returning.id)} onChange={e=>setReturnName(e.target.value)}/></label><p>{tr("Das Bild wird entschlüsselt im Photos-Verzeichnis dieses Projekts gespeichert und ist dort für dessen Mitglieder sichtbar. Die geschützte Fassung kommt in den geschützten Papierkorb.")}</p><button disabled={busy||!returnName.trim()} onClick={()=>void moveOut(returning)}>{tr("Jetzt zurück in Photos verschieben")}</button><button disabled={busy} onClick={()=>setReturning(null)}>{tr("Abbrechen")}</button></div>}
      {!busy&&!cards.length&&<p>{tr(trash ? "Der geschützte Papierkorb ist leer." : "Noch keine geschützten Fotos.")}</p>}
      <div className="photos-grid photo-locked-grid">{cards.map(card=><article className="photos-card" key={card.id}><button className="photo-locked-open" disabled={busy} onClick={()=>open(card)}><img src={card.url} alt=""/><strong>{card.meta.name}</strong></button>{!trash&&writable&&<button disabled={busy||!["image/jpeg","image/png"].includes(card.meta.type)} title={tr("Zurück ins eingestellte Photos-Verzeichnis (JPEG oder PNG)")} onClick={()=>{setReturning(card);setReturnName(card.meta.name);setError("");setNotice("");}}>{tr("Zurück in Photos")}</button>}<button disabled={busy} onClick={()=>run(async(signal,version)=>{await api(`${path}/assets/${card.id}`,{trashed:!card.trashed,revision:card.revision},"PATCH",signal);if(version===generation.current)setRevision(n=>n+1);})}>{tr(card.trashed ? "Wiederherstellen" : "In den Papierkorb")}</button>{trash&&writable&&<button disabled={busy} onClick={()=>void askPurge({ids:[card.id]})}>{tr("Endgültig löschen")}</button>}</article>)}</div>
      <div className="photos-actions">{history.length>0&&<button disabled={busy} onClick={()=>{setCursor(history[history.length-1]);setHistory(v=>v.slice(0,-1));}}>{tr("Zurück")}</button>}{next&&<button disabled={busy} onClick={()=>{setHistory(v=>[...v,cursor]);setCursor(next);}}>{tr("Weitere Fotos")}</button>}</div>
    </>}
    {unlocked&&doomed&&<PurgeDialog rows={doomedRows} stays={doomed.stays} busy={busy} cancel={()=>setDoomed(null)} confirm={()=>void purge()}/>}
    {progress&&<p role="status">{progress}</p>}
    {notice&&<p role="status">{notice}</p>}
    {busy&&!progress&&<p role="status">{tr("Wird geladen …")}</p>}{error&&<p className="error" role="alert">{tr(error)}</p>}
    <dialog className="photo-locked-dialog" ref={dialog} onClose={closePhoto} aria-label={opened?.meta.name}><header><h2>{opened?.meta.name}</h2><button onClick={closePhoto} aria-label={tr("Foto schließen")}><X size={20}/></button></header>{opened&&<><img src={opened.url} alt={opened.meta.name}/><a href={opened.url} download={opened.meta.name}>{tr("Entschlüsselte Kopie herunterladen")}</a></>}</dialog>
  </section>;
}
