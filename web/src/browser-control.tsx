import {useEffect,useRef,useState} from 'react';
import {Globe,Hand,Play,RefreshCw,Square,X,ArrowRight} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import './browser-control.css';

type Session={id:string;title:string;paused:boolean;revision:number};
type Listing={items:Session[];providers:{id:string;title:string}[];setup_url:string};
type Content={type:string;text?:string;data?:string;mimeType?:string};
type View={tabs:{content:Content[]};image:Content|null};

function BrowserSession({kind,context,disabled=false}:{kind:'conversation'|'code';context:string;disabled?:boolean}){
 const [open,setOpen]=useState(()=>!!new URLSearchParams(location.search).get('browser'));
 const [list,setList]=useState<Listing|null>(null),[id,setId]=useState(''),[target,setTarget]=useState('');
 const [view,setView]=useState<View|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [imageUrl,setImageUrl]=useState<string|null>(null);
 useEffect(()=>{
  const image=view?.image;setImageUrl(null);if(!image?.data)return;
  try{
   if(!['image/jpeg','image/png','image/webp'].includes(image.mimeType||''))throw new Error();
   const url=URL.createObjectURL(new Blob([Uint8Array.from(atob(image.data),c=>c.charCodeAt(0))],{type:image.mimeType}));
   setImageUrl(url);return()=>URL.revokeObjectURL(url);
  }catch{setError(tr('Die Browseransicht konnte nicht angezeigt werden. Bitte aktualisieren.'));}
 },[view?.image?.data,view?.image?.mimeType]);
 const [url,setUrl]=useState(''),[text,setText]=useState('');
 const dialog=useRef<HTMLDialogElement>(null),pending=useRef(false),polling=useRef<Promise<void>|null>(null),live=useRef(true);
 const base='/browsers/'+kind+'/'+context,current=list?.items.find(row=>row.id===id);
 useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
 useEffect(()=>{setList(null);setId('');setView(null);setError('');},[base]);
 useEffect(()=>{if(open)dialog.current?.showModal();else dialog.current?.close();},[open]);
 async function load(){
  const value=await api<Listing>(base);
  if(!live.current)return;
  setList(value);setTarget(old=>value.providers.some(row=>row.id===old)?old:value.providers[0]?.id||'');
  const selected=value.items.find(row=>row.id===id)||value.items[0];setId(selected?.id||'');
  if(selected){const picture=await api<View>(base+'/'+selected.id+'/view');if(live.current)setView(picture);}
  else setView(null);
 }
 async function action(work:()=>Promise<void>){
  if(pending.current)return;pending.current=true;setBusy(true);setError('');
  try{await polling.current?.catch(()=>{});await work();await load();}catch(e){if(live.current)setError((e as Error).message);}finally{pending.current=false;if(live.current)setBusy(false);}
 }
 useEffect(()=>{
  if(!open||disabled)return;let stopped=false,timer:ReturnType<typeof setTimeout>;
  async function poll(){if(!pending.current&&!polling.current&&!document.hidden){polling.current=load();try{await polling.current;}catch(e){if(!stopped)setError((e as Error).message);}finally{polling.current=null;}}if(!stopped)timer=setTimeout(poll,3000);}
  void poll();return()=>{stopped=true;clearTimeout(timer);};
 },[open,base,id,disabled]);
 async function command(name:string,args:Record<string,unknown>){
  const result=await api<{isError?:boolean}>(base+'/'+id+'/call',{id:crypto.randomUUID(),name,arguments:args});
  if(result.isError)throw new Error(tr('Browseraktion nicht abgeschlossen. Prüfe die aktuelle Ansicht, bevor Du sie erneut ausführst.'));
 }
 const tabs=view?.tabs.content.filter(row=>row.type==='text').map(row=>row.text).join('\n')||'';
 return <>
  <button type="button" disabled={disabled} aria-haspopup="dialog" onClick={()=>setOpen(true)}><Globe size={17}/>{tr('Browser')}</button>
  <dialog className="lumen-browser" ref={dialog} onCancel={()=>setOpen(false)} aria-labelledby={'browser-title-'+kind}>
   <header><div><h2 id={'browser-title-'+kind}>{tr('Browser')}</h2><p>{tr(current?(current.paused?'Du steuerst · Ein laufender Schritt kann noch enden':'Lumen kann arbeiten · Du kannst übernehmen'):'Eine eigene Sitzung für dieses Gespräch')}</p></div><button aria-label={tr('Ansicht schließen')} onClick={()=>setOpen(false)}><X size={20}/></button></header>
   {error&&<p className="error" role="alert">{error}</p>}
   {!list?<p role="status">{tr('Browserverbindung wird geprüft …')}</p>:!current?<section className="browser-empty"><Globe size={32}/><h3>{tr('Gemeinsam im Browser arbeiten')}</h3><p>{tr('Lumen öffnet eine getrennte Sitzung. Du siehst jeden Schritt und kannst jederzeit übernehmen.')}</p>{list.providers.length?<><label>{tr('Browserrechner')}<select value={target} onChange={e=>setTarget(e.target.value)}>{list.providers.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label><button className="primary" disabled={busy||!target} onClick={()=>void action(async()=>{const row=await api<Session>(base,{id:crypto.randomUUID(),target});setId(row.id);})}>{tr(busy?'Startet …':'Browser starten')}<ArrowRight size={17}/></button></>:<><p>{tr('Aktiviere die Browsersteuerung in Lumen Desktop unter Serververbindung oder richte einen anderen Browserrechner ein.')}</p><a className="button" href={list.setup_url}>{tr('Browser einrichten')}</a></>}</section>:<>
   <div className="browser-toolbar">
    {list.items.length>1&&<select aria-label={tr('Browsersitzung')} value={id} onChange={e=>{setId(e.target.value);setView(null);}}>{list.items.map((row,i)=><option key={row.id} value={row.id}>{row.title} · {i+1}</option>)}</select>}
    <button className="primary" disabled={busy} onClick={()=>void action(async()=>{await api(base+'/'+id,{revision:current.revision,paused:!current.paused},'PATCH');})}>{current.paused?<Play size={16}/>:<Hand size={16}/>} {tr(current.paused?'An Lumen zurückgeben':'Übernehmen')}</button>
    <button disabled={busy} aria-label={tr('Ansicht aktualisieren')} onClick={()=>void action(async()=>{})}><RefreshCw size={16}/></button>
    <button disabled={busy} onClick={()=>void action(async()=>{await api(base+'/'+id,undefined,'DELETE');setView(null);})}><Square size={16}/>{tr('Beenden')}</button>
   </div>
   {current.paused&&<div className="browser-manual">
    <form onSubmit={e=>{e.preventDefault();void action(()=>command('browser_navigate',{url}));}}><label className="sr-only" htmlFor={'browser-url-'+kind}>{tr('Webadresse')}</label><input id={'browser-url-'+kind} type="url" value={url} onChange={e=>setUrl(e.target.value)} placeholder="https://…" required/><button disabled={busy} aria-label={tr('Webadresse öffnen')}><ArrowRight size={17}/></button></form>
    <form onSubmit={e=>{e.preventDefault();const value=text;setText('');void action(()=>command('browser_type',{target:':focus',text:value}));}}><label className="sr-only" htmlFor={'browser-text-'+kind}>{tr('Text im angeklickten Feld einsetzen')}</label><input id={'browser-text-'+kind} type="password" autoComplete="off" value={text} onChange={e=>setText(e.target.value)} placeholder={tr('Feld im Bild anklicken, dann hier eingeben …')}/><button disabled={busy||!text}>{tr('Einsetzen')}</button></form>
    <div>{['Tab','Enter','Backspace','Escape','ArrowUp','ArrowDown'].map(key=><button key={key} disabled={busy} onClick={()=>void action(()=>command('browser_press_key',{key}))}>{key}</button>)}<button disabled={busy} onClick={()=>void action(()=>command('browser_mouse_wheel',{deltaX:0,deltaY:600}))}>{tr('Weiter scrollen')}</button></div>
   </div>}
   <div className={'browser-screen'+(current.paused?' is-manual':'')} aria-busy={busy}>
    {imageUrl?<img src={imageUrl} alt={tr('Aktuelle Browseransicht')} tabIndex={current.paused?0:undefined} onClick={e=>{if(!current.paused||busy)return;const image=e.currentTarget,box=image.getBoundingClientRect();void action(()=>command('browser_mouse_click_xy',{x:Math.round((e.clientX-box.left)*image.naturalWidth/box.width),y:Math.round((e.clientY-box.top)*image.naturalHeight/box.height)}));}} onKeyDown={e=>{if(current.paused&&['Enter','Backspace','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();void action(()=>command('browser_press_key',{key:e.key}));}}}/>:<p role="status">{tr('Die aktuelle Seite wird geladen …')}</p>}
   </div>
   <footer><details><summary>{tr('Geöffnete Tabs')}</summary><pre>{tabs}</pre></details><p>{tr('Anmeldungen direkt nach Übernehmen eingeben. Beim Beenden wird das getrennte Browserprofil gelöscht.')} <a href="/?app=vault" target="_blank" rel="noreferrer">{tr('Vault öffnen')}</a></p></footer>
   </>}
  </dialog>
 </>;
}

export function BrowserControl(props:{kind:'conversation'|'code';context:string;disabled?:boolean}){return <BrowserSession key={props.kind+props.context} {...props}/>;}
