import { accountFetch } from "./account-request.ts";
import { useEffect, useRef, useState } from "react";
import type {PDFDocumentProxy} from "pdfjs-dist";
import { getDocument } from "./pdf-runtime";
import { presentationLink } from "./app-routes";
import { api } from "./api";
import { tr } from "./i18n";
import { ArrowDown, ArrowUp, RotateCw, Trash2, X, ShieldCheck } from "lucide-react";

type File={id:string;name:string;revision:number;size:number};
type Page={key:string;source:number;page:number;rotation:number;boxes:number[][]};
export default function PDFWorkshop({files,initial,close,saved}:{files:File[];initial:File[];close:()=>void;saved:()=>Promise<void>}){
  const dialog=useRef<HTMLDialogElement>(null),canvas=useRef<HTMLCanvasElement>(null),previewArea=useRef<HTMLDivElement>(null);
  const [zoom,setZoom]=useState(1),[area,setArea]=useState({width:700,height:450});
  useEffect(()=>{const node=previewArea.current!;const observer=new ResizeObserver(()=>setArea({width:node.clientWidth-32,height:node.clientHeight-32}));observer.observe(node);return()=>observer.disconnect();},[]);
  const loadingTasks=useRef(new Set<ReturnType<typeof getDocument>>()),loader=useRef(new AbortController());
  const documents=useRef(new Map<string,PDFDocumentProxy>()),controller=useRef<AbortController|null>(null);
  const [sources,setSources]=useState<File[]>([]),[pages,setPages]=useState<Page[]>([]),[selected,setSelected]=useState("");
  const [sourceChoice,setSourceChoice]=useState(""),[name,setName]=useState(tr("Bearbeitet.pdf"));
  const [ocr,setOcr]=useState(false),[dpi,setDpi]=useState(200),[redact,setRedact]=useState(false);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[loading,setLoading]=useState(false),[done,setDone]=useState("");
  const [box,setBox]=useState([10,10,20,10]);
  const validBox=box.every(v=>Number.isFinite(v)&&v>=0&&v<=100)&&box[2]>0&&box[3]>0&&box[0]+box[2]<=100&&box[1]+box[3]<=100;
  const [drag,setDrag]=useState<number[]|null>(null),start=useRef<number[]|null>(null);
  const [preview,setPreview]=useState({width:600,height:800});
  const receipt=useRef<{plan:string;id:string}|null>(null);
  useEffect(()=>setDone(""),[name,ocr,dpi]);
  const current=pages.find(p=>p.key===selected),position=pages.findIndex(p=>p.key===selected);
  async function add(choices:File[]){const signal=loader.current.signal;setLoading(true);setError("");try{
    const nextSources=[...sources],added:Page[]=[];
    if(choices.length+sources.length>20||choices.reduce((n,f)=>n+f.size,0)+sources.reduce((n,f)=>n+f.size,0)>64*1024**2)throw Error(tr("Bitte bis zu 20 PDFs mit insgesamt 64 MiB auswählen."));
    for(const f of choices){if(nextSources.some(s=>s.id===f.id))continue;
      const metadata=await api<File>("/files/"+f.id,undefined,undefined,signal);if(metadata.revision!==f.revision)throw Error(tr("Die Quelldatei wurde geändert. Bitte neu auswählen."));
      const response=await accountFetch(`/api/files/${f.id}/content`,{signal});if(!response.ok)throw Error(tr("PDF konnte nicht geladen werden."));
      const bytes=await response.arrayBuffer();if(bytes.byteLength>64*1024**2)throw Error(tr("Die PDF ist zu groß."));
      const task=getDocument({data:bytes,enableXfa:false,useSystemFonts:false,cMapUrl:"/pdfjs/cmaps/",cMapPacked:true,standardFontDataUrl:"/pdfjs/standard_fonts/"});loadingTasks.current.add(task);const doc=await task.promise;
      if(doc.numPages+pages.length+added.length>2000){await task.destroy();throw Error(tr("Maximal 2.000 Ausgabeseiten."));}
      documents.current.set(f.id,doc);const source=nextSources.length;nextSources.push(f);
      for(let page=1;page<=doc.numPages;page++)added.push({key:crypto.randomUUID(),source,page,rotation:0,boxes:[]});
    }
    if(signal.aborted)return;
    setSources(nextSources);setPages(p=>[...p,...added]);if(!selected&&added.length)setSelected(added[0].key);setDone("");
  }catch(e){if(!signal.aborted)setError((e as Error).message);}finally{if(!signal.aborted)setLoading(false);}}
  useEffect(()=>{loader.current=new AbortController();dialog.current?.showModal();void add(initial);return()=>{controller.current?.abort();loader.current.abort();for(const task of loadingTasks.current)void task.destroy();};},[]);
  useEffect(()=>{if(!current)return;let alive=true;let task:{cancel:()=>void}|null=null;setError("");
    void(async()=>{const doc=documents.current.get(sources[current.source]?.id);if(!doc)return;
      const page=await doc.getPage(current.page);if(!alive)return;
      const natural=page.getViewport({scale:1,rotation:(page.rotate+current.rotation)%360});
      const viewport=page.getViewport({scale:Math.min(2,1600/Math.max(natural.width,natural.height)),rotation:(page.rotate+current.rotation)%360});
      const node=canvas.current!;node.width=viewport.width;node.height=viewport.height;setPreview({width:viewport.width,height:viewport.height});
      const render=page.render({canvas:node,viewport});task=render;await render.promise;
    })().catch(e=>{if(alive)setError(e.message);});return()=>{alive=false;task?.cancel();};
  },[current?.key,current?.rotation,sources]);
  function update(fn:(p:Page)=>Page){setPages(rows=>rows.map(p=>p.key===selected?fn(p):p));setDone("");}
  function point(e:React.PointerEvent){const r=e.currentTarget.getBoundingClientRect();return[Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)),Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))];}
  function move(delta:number){if(position+delta<0||position+delta>=pages.length)return;setPages(rows=>{const next=[...rows];[next[position],next[position+delta]]=[next[position+delta],next[position]];return next;});setDone("");}
  async function exportPDF(){setBusy(true);setError("");setDone("");const c=new AbortController();controller.current=c;
    const plan={name,sources:sources.map(f=>({id:f.id,revision:f.revision})),pages:pages.map(({key,...p})=>p),ocr,dpi};
    const canonical=JSON.stringify(plan);if(receipt.current?.plan!==canonical)receipt.current={plan:canonical,id:crypto.randomUUID()};
    try{const result=await api<{file:{id:string};report:{redacted:boolean;ocr:boolean}}>("/drive/documents/export",{...plan,operation_id:receipt.current.id},undefined,c.signal);setDone(result.file.id);await saved();}
    catch(e){setError(c.signal.aborted?tr("Export abgebrochen. Das Original bleibt unverändert."):(e as Error).message);}
    finally{controller.current=null;setBusy(false);}
  }
  const boxes=[...(current?.boxes??[]),...(drag?[drag]:[])];
  return <dialog ref={dialog} className="lf-dialog pdf-workshop" aria-labelledby="pdf-workshop-title" onClose={close} onCancel={e=>{if(busy||loading)e.preventDefault();}}>
    <header><div><span className="eyebrow">LUMEN DRIVE</span><h2 id="pdf-workshop-title">{tr("PDF-Werkstatt")}</h2><p>{tr("Seiten auswählen, ordnen und als neue PDF speichern.")}</p></div><button disabled={busy||loading} onClick={close} aria-label={tr("Schließen")}><X size={20}/></button></header>
    {error&&<p role="alert" className="error">{error}</p>}{loading&&<p role="status">{tr("Seiten werden vorbereitet …")}</p>}
    <div className="pdf-workshop-layout"><aside><label>{tr("PDF ergänzen")}<select value={sourceChoice} disabled={busy||loading} onChange={e=>setSourceChoice(e.target.value)}><option value="">{tr("Datei auswählen")}</option>{files.filter(f=>!sources.some(s=>s.id===f.id)).map(f=><option key={f.id} value={f.id}>{f.name}</option>)}</select></label><button disabled={!sourceChoice||loading||busy} onClick={()=>void add(files.filter(f=>f.id===sourceChoice))}>{tr("Seiten hinzufügen")}</button>
      <p>{pages.length} {tr("Seiten im Ergebnis")}</p><nav aria-label={tr("Ausgabeseiten")}>{pages.map((p,i)=><button key={p.key} disabled={busy} aria-pressed={p.key===selected} onClick={()=>{setSelected(p.key);setDrag(null);}}><strong>{i+1}</strong><span>{sources[p.source]?.name}<small>{tr("Seite")} {p.page}{p.rotation?` · ${p.rotation}°`:""}{p.boxes.length?" · "+tr("geschwärzt"):""}</small></span></button>)}</nav></aside>
      <div className="pdf-workshop-main"><div className="inline-actions"><button disabled={busy||position<=0} onClick={()=>move(-1)} aria-label={tr("Seite nach oben")}><ArrowUp size={17}/></button><button disabled={busy||position<0||position===pages.length-1} onClick={()=>move(1)} aria-label={tr("Seite nach unten")}><ArrowDown size={17}/></button><button disabled={busy||!current} onClick={()=>update(p=>({...p,rotation:(p.rotation+90)%360,boxes:p.boxes.map(b=>[1-b[3],b[0],1-b[1],b[2]])}))}><RotateCw size={17}/>{tr("Drehen")}</button><button disabled={busy||!current} onClick={()=>{setPages(p=>p.filter(v=>v.key!==selected));setSelected(pages[position+1]?.key??pages[position-1]?.key??"");}}><Trash2 size={17}/>{tr("Seite entfernen")}</button><button aria-pressed={redact} disabled={busy||!current} onClick={()=>setRedact(v=>!v)}><ShieldCheck size={17}/>{tr("Schwärzen")}</button><button disabled={busy||!current?.boxes.length} onClick={()=>update(p=>({...p,boxes:p.boxes.slice(0,-1)}))}>{tr("Schwärzung zurücknehmen")}</button></div>
      {redact&&<p>{tr("Ziehe einen Bereich auf der Seite auf. Schwärzungen werden im neuen Dokument dauerhaft entfernt.")}</p>}
      {redact&&<details><summary>{tr("Bereich mit Tastatur festlegen")}</summary><div className="pdf-workshop-coordinates">{["Links (%)","Oben (%)","Breite (%)","Höhe (%)"].map((label,i)=><label key={label}>{tr(label)}<input type="number" min="0" max="100" step="0.5" disabled={busy} value={box[i]} onChange={e=>setBox(values=>values.map((v,n)=>n===i?Number(e.target.value):v))}/></label>)}<button disabled={busy||!current||!validBox} onClick={()=>update(p=>({...p,boxes:[...p.boxes,[box[0]/100,box[1]/100,(box[0]+box[2])/100,(box[1]+box[3])/100]]}))}>{tr("Bereich schwärzen")}</button></div></details>}
      <label className="pdf-workshop-zoom">{tr("Vorschaugröße")}<select value={zoom} onChange={e=>setZoom(Number(e.target.value))}>{[1,1.5,2,3].map(v=><option key={v} value={v}>{v===1?tr("Ganze Seite"):Math.round(v*100)+"%"}</option>)}</select></label>
      <div ref={previewArea} className="pdf-workshop-scroll"><div className={"pdf-workshop-page"+(redact?" redacting":"")} style={{aspectRatio:`${preview.width}/${preview.height}`,width:Math.max(1,Math.min(area.width,area.height*preview.width/preview.height))*zoom}}
        onPointerDown={e=>{if(!redact||busy||!current)return;e.currentTarget.setPointerCapture(e.pointerId);const p=point(e);start.current=p;setDrag([...p,...p]);}}
        onPointerMove={e=>{if(!start.current)return;const p=point(e);setDrag([Math.min(p[0],start.current[0]),Math.min(p[1],start.current[1]),Math.max(p[0],start.current[0]),Math.max(p[1],start.current[1])]);}}
        onPointerUp={()=>{if(drag&&drag[2]-drag[0]>.003&&drag[3]-drag[1]>.003)update(p=>({...p,boxes:[...p.boxes,drag]}));start.current=null;setDrag(null);}}
        onPointerCancel={()=>{start.current=null;setDrag(null);}}>
        <canvas ref={canvas}/><svg viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">{boxes.map((b,i)=><rect key={i} x={b[0]} y={b[1]} width={b[2]-b[0]} height={b[3]-b[1]}/>)}</svg>
      </div></div></div></div>
    <footer><label>{tr("Neuer Dateiname")}<input value={name} disabled={busy} onChange={e=>setName(e.target.value)} maxLength={200}/></label><label><input type="checkbox" checked={ocr} disabled={busy} onChange={e=>setOcr(e.target.checked)}/>{tr("Mit lokaler OCR durchsuchbar machen")}</label>{(ocr||pages.some(p=>p.boxes.length>0))&&<label>{tr("Qualität")}<select value={dpi} disabled={busy} onChange={e=>setDpi(Number(e.target.value))}>{[150,200,300].map(v=><option key={v} value={v}>{v} dpi</option>)}</select></label>}
      <p>{tr("Originale bleiben unverändert. Bei Schwärzungen werden alle Seiten neu aufgebaut; alte Texte, Metadaten und Anhänge werden nicht übernommen.")}</p>
      {done?<a className="primary" href={presentationLink(`/?app=reader&file=${done}`)}>{tr("Ergebnis öffnen")}</a>:<button className="primary" disabled={busy||loading||!pages.length||!name.toLowerCase().endsWith(".pdf")} onClick={()=>void exportPDF()}>{tr(busy?"PDF wird erstellt …":"Neue PDF in Drive speichern")}</button>}{busy&&<button onClick={()=>controller.current?.abort()}>{tr("Abbrechen")}</button>}
    </footer>
  </dialog>;
}
