import { accountFetch } from "./account-request.ts";
import { useEffect, useRef, useState, type PointerEvent } from "react";
import { maskPixels } from "./photo-mask-pixels";
import { tr } from "./i18n";

export type MaskMark = {x:number;y:number;radius:number;visible:boolean};
type Source = {file_id:string;source_id:string;recipe:{operation?:string}};

export default function PhotoMask({variant,save,close,busy,saveError}:{variant:Source;save:(marks:MaskMark[])=>void;close:()=>void;busy:boolean;saveError:string}) {
  const dialog=useRef<HTMLDialogElement>(null),canvas=useRef<HTMLCanvasElement>(null);
  const pixels=useRef<{base:ImageData;current:ImageData;rendered:MaskMark[];width:number;height:number}|null>(null);
  const drawing=useRef(false),last=useRef<{x:number;y:number}|null>(null);
  const [marks,setMarks]=useState<MaskMark[]>([]),[visible,setVisible]=useState(false),[radius,setRadius]=useState(2),[ready,setReady]=useState(false),[error,setError]=useState("");
  const [cursor,setCursor]=useState({x:50,y:50});
  useEffect(()=>{const node=dialog.current!;node.showModal();return()=>node.close();},[]);
  useEffect(()=>{
    let cancelled=false;const controller=new AbortController();
    void(async()=>{
      const response=await accountFetch(`/api/files/${variant.file_id}/content?preview=true`,{signal:controller.signal,credentials:'same-origin'});
      if(!response.ok)throw new Error(tr("Die Ausgangsvariante ist nicht mehr verfügbar."));
      const reader=response.body!.getReader(),parts:Uint8Array[]=[];let size=0;
      try{for(;;){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>64*1024**2)throw new Error(tr("Die Bildgröße passt nicht zur Freistellmaske."));parts.push(value);}}finally{await reader.cancel();}
      const bytes=new Uint8Array(size);let offset=0;for(const part of parts){bytes.set(part,offset);offset+=part.length;}
      const decoded=await maskPixels(bytes);if(cancelled)return;
      const node=canvas.current!,ctx=node.getContext('2d')!;node.width=decoded.width;node.height=decoded.height;
      const base=new ImageData(new Uint8ClampedArray(decoded.data),node.width,node.height);
      pixels.current={base,current:new ImageData(new Uint8ClampedArray(base.data),node.width,node.height),rendered:[],width:node.width,height:node.height};ctx.putImageData(base,0,0);setReady(true);
    })().catch(e=>{if(!cancelled)setError(e.message);});
    return()=>{cancelled=true;controller.abort();pixels.current=null;};
  },[variant]);
  useEffect(()=>{
    const p=pixels.current,node=canvas.current;if(!p||!node)return;
    if(marks.length<p.rendered.length||p.rendered.some((m,i)=>m!==marks[i])){p.current.data.set(p.base.data);p.rendered=[];}
    for(const mark of marks.slice(p.rendered.length)){
      const cx=mark.x*node.width/100,cy=mark.y*node.height/100,r=mark.radius*Math.min(node.width,node.height)/100;
      for(let y=Math.max(0,Math.floor(cy-r));y<Math.min(node.height,Math.ceil(cy+r));y++)for(let x=Math.max(0,Math.floor(cx-r));x<Math.min(node.width,Math.ceil(cx+r));x++)if(Math.hypot(x+.5-cx,y+.5-cy)<=r)p.current.data[(y*node.width+x)*4+3]=mark.visible?255:0;
    }
    p.rendered=marks;node.getContext('2d')!.putImageData(p.current,0,0);
  },[marks]);
  function add(points:{x:number;y:number}[]){
    if(!ready||busy)return;
    setMarks(old=>{const next=[...old,...points.map(point=>({...point,radius,visible}))],p=pixels.current!;
      const work=next.reduce((n,m)=>n+4*(m.radius*Math.min(p.width,p.height)/100+1)**2,0);
      if(next.length>1000||work>200000000){setError(tr("Pinselgrenze erreicht. Speichere diese Variante und bearbeite danach weiter."));return old;}return next;
    });
  }
  function point(e:PointerEvent<HTMLCanvasElement>){const r=e.currentTarget.getBoundingClientRect();return {x:Math.max(0,Math.min(100,(e.clientX-r.left)/r.width*100)),y:Math.max(0,Math.min(100,(e.clientY-r.top)/r.height*100))};}
  function move(e:PointerEvent<HTMLCanvasElement>){const at=point(e);setCursor(at);if(!drawing.current)return;const prev=last.current??at;const p=pixels.current!;const distance=Math.hypot((at.x-prev.x)*p.width,(at.y-prev.y)*p.height)/Math.min(p.width,p.height);const count=Math.min(1000,Math.max(1,Math.ceil(distance/(radius/2))));add(Array.from({length:count},(_,i)=>({x:prev.x+(at.x-prev.x)*(i+1)/count,y:prev.y+(at.y-prev.y)*(i+1)/count})));last.current=at;}
  return <dialog ref={dialog} className="photo-mask-dialog" aria-label={tr("Photos – Maske korrigieren")} onCancel={e=>{e.preventDefault();if(!busy)close();}}><header><h2>{tr("Maske korrigieren")}</h2><button disabled={busy} onClick={close}>{tr("Schließen")}</button></header>
    <p>{tr("Übermale Stellen, die sichtbar oder transparent werden sollen. Pfeiltasten bewegen den Pinsel; Leertaste setzt eine Markierung.")}</p>
    <fieldset disabled={!ready||busy}><label>{tr("Pinsel")}<select value={visible?'show':'hide'} onChange={e=>setVisible(e.target.value==='show')}><option value="hide">{tr("Entfernen")}</option><option value="show">{tr("Wieder sichtbar machen")}</option></select></label><label>{tr("Pinselradius in Prozent")}<input type="range" min="0.1" max="10" step="0.1" value={radius} onChange={e=>setRadius(Number(e.target.value))}/><output>{radius}%</output></label><button disabled={!marks.length} onClick={()=>setMarks(v=>v.slice(0,-1))}>{tr("Letzte Markierung zurücknehmen")}</button><button disabled={!marks.length} onClick={()=>setMarks([])}>{tr("Änderungen verwerfen")}</button></fieldset>
    <div className="photo-mask-stage"><canvas ref={canvas} tabIndex={ready?0:-1} aria-label={tr("Freistellmaske mit Pinsel bearbeiten")} onPointerDown={e=>{if(!ready||busy||e.button!==0)return;e.currentTarget.setPointerCapture(e.pointerId);drawing.current=true;const at=point(e);last.current=at;setCursor(at);add([at]);}} onPointerMove={e=>{if(ready)move(e);}} onPointerUp={()=>{drawing.current=false;last.current=null;}} onPointerCancel={()=>{drawing.current=false;last.current=null;}} onKeyDown={e=>{if(!ready||busy)return;if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown',' '].includes(e.key)){e.preventDefault();e.stopPropagation();if(e.key===' ')add([cursor]);else setCursor(c=>({x:Math.max(0,Math.min(100,c.x+(e.key==='ArrowRight'?1:e.key==='ArrowLeft'?-1:0))),y:Math.max(0,Math.min(100,c.y+(e.key==='ArrowDown'?1:e.key==='ArrowUp'?-1:0)))}));}}}/>{ready&&<span aria-hidden="true" className="photo-mask-cursor" style={{left:`${cursor.x}%`,top:`${cursor.y}%`,width:`${radius*2*Math.min(pixels.current?.width??1,pixels.current?.height??1)/(pixels.current?.width??1)}%`,aspectRatio:'1'}}/>}</div>
    <p>{tr("Vorschau und Speicherung verwenden dieselben Bildpunkte. Original und bisherige Varianten bleiben erhalten.")}</p>{(error||saveError)&&<p role="alert" className="error">{error||saveError}</p>}<footer><button disabled={!ready||busy||!marks.length} onClick={()=>save(marks)}>{tr("Korrigierte Variante speichern")}</button></footer>
  </dialog>;
}
