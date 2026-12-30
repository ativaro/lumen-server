import {useEffect,useState} from "react";
import {api} from "./api";
import {tr} from "./i18n";
import type {Photo} from "./photos";
export default function PhotoBulk({photos,trash,done,cancel,lockPhotos,purge,reviewing}:{purge?:()=>void;reviewing?:boolean;lockPhotos?:()=>void;photos:Photo[];trash:boolean;done:()=>void;cancel:()=>void}) {
  const [albums,setAlbums]=useState<{id:string;title:string;can_write:boolean}[]>([]),[album,setAlbum]=useState(""),[after,setAfter]=useState<string|null>(null),[confirm,setConfirm]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState("");
  useEffect(()=>{const c=new AbortController();api<{items:typeof albums;next_cursor:string|null}>(`/photos/albums`,undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted){setAlbums(r.items.filter(a=>a.can_write));setAfter(r.next_cursor);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
  async function act(action:string){if(!photos.length||(!action.startsWith("album-")&&photos.some(p=>!p.can_write))||busy)return;setBusy(true);setError("");try{await api('/photos/organize',{files:photos.map(p=>({id:p.id,revision:p.revision})),action,album_id:action.startsWith('album-')?album:null});done();}catch(e){setError((e as Error).message);}finally{setBusy(false);setConfirm(false);}}
  return <section className="photo-bulk" aria-label={tr("Ausgewählte Fotos")}><p>{photos.length} {tr("Fotos ausgewählt (maximal 100)")}</p><div className="inline-actions">
    {!trash&&<><label>{tr("Album")}<select value={album} onChange={e=>setAlbum(e.target.value)}><option value="">{tr("Album auswählen")}</option>{albums.map(a=><option key={a.id} value={a.id}>{a.title}</option>)}</select></label>{after&&<button disabled={busy} onClick={()=>{setBusy(true);api<{items:typeof albums;next_cursor:string|null}>(`/photos/albums?after=${after}`).then(r=>{setAlbums(a=>[...a,...r.items.filter(a=>a.can_write)]);setAfter(r.next_cursor);}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>{tr("Weitere Alben laden")}</button>}<button disabled={!album||!photos.length||busy} onClick={()=>void act('album-add')}>{tr("Zu Album hinzufügen")}</button><button disabled={!album||!photos.length||busy} onClick={()=>void act('album-remove')}>{tr("Aus Album entfernen")}</button></>}
    {!trash&&lockPhotos&&<button disabled={!photos.length||photos.some(p=>!p.can_write)||busy} onClick={lockPhotos}>{tr("In gesperrten Ordner verschieben")}</button>}
    {trash && purge && <button disabled={busy||reviewing} onClick={purge}>{tr("Endgültig löschen")}</button>}
    <button disabled={!photos.length||photos.some(p=>!p.can_write)||busy||reviewing} onClick={()=>trash?void act('restore'):setConfirm(true)}>{tr(trash?"Wiederherstellen":"In den Papierkorb")}</button><button disabled={busy||reviewing} onClick={cancel}>{tr("Auswahl beenden")}</button></div>
    {confirm&&<div role="group" aria-label={tr("Papierkorb bestätigen")}><p>{tr("Diese ausgewählten Fotos in den Papierkorb verschieben? Du kannst sie dort wiederherstellen.")}</p><button disabled={busy} onClick={()=>void act('trash')}>{tr("Auswahl in den Papierkorb verschieben")}</button><button disabled={busy} onClick={()=>setConfirm(false)}>{tr("Abbrechen")}</button></div>}
    {error&&<p role="alert" className="error">{error}</p>}
  </section>;
}
