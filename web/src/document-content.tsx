import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Block = {start:number;end:number;method:string;location:Record<string,string|number>};
type Portion = {text:string;next_offset:number|null;blocks:Block[];coverage:{pages?:number;pages_without_text?:number[]}};
export function DocumentContent({id,revision,initialOffset=0}:{id:string;revision:number;initialOffset?:number}) {
  const [offset,setOffset]=useState(initialOffset),[history,setHistory]=useState<number[]>([]);
  const [value,setValue]=useState<Portion|null>(null),[error,setError]=useState("");
  useEffect(()=>{setOffset(initialOffset);setHistory([]);},[id,revision,initialOffset]);
  useEffect(()=>{const c=new AbortController();setValue(null);setError("");
    api<Portion>(`/drive/documents/${id}/content?revision=${revision}&offset=${offset}`,undefined,undefined,c.signal)
      .then(v=>{if(!c.signal.aborted)setValue(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return ()=>c.abort();
  },[id,revision,offset]);
  return <section className="lr-document" aria-label={tr("Dokumentinhalt")}>
    <header><strong>{tr("Inhalt & Fundstellen")}</strong><span>{tr("Abschnitt ab Zeichen")} {offset+1}</span></header>
    {error&&<p role="alert" className="error">{error}</p>}
    {!value&&!error&&<p role="status">{tr("Dokument wird lokal gelesen …")}</p>}
    {value&&<>{value.coverage.pages_without_text?.length ? <p role="status">{tr("Ohne erkannten Text:")} {value.coverage.pages_without_text.join(", ")}</p>:null}
      {(value.blocks.length?value.blocks:[{start:offset,end:offset+value.text.length,location:{},method:"text"}]).map((b,i)=><article key={i}>
        <h3>{Object.entries(b.location).map(([k,v])=>(k==="page"?tr("Seite"):k==="sheet"?tr("Blatt"):k==="part"?tr("Dokumentteil"):tr(k))+" "+v).join(" · ")||tr("Text")}{b.method==="ocr"&&<small> · OCR</small>}</h3>
        <pre>{value.text.slice(Math.max(0,b.start-offset),Math.max(0,b.end-offset)).split("\n").map(line=>b.location.part&&line.startsWith(b.location.part+" · ")?line.slice(String(b.location.part).length+3):line).join("\n")}</pre>
      </article>)}
      <footer><button disabled={!history.length} onClick={()=>{setOffset(history[history.length-1]);setHistory(h=>h.slice(0,-1));}}>{tr("Voriger Abschnitt")}</button><span role="status">{tr(value.next_offset===null?"Ende des Dokuments":"Weiterer Inhalt verfügbar")}</span><button disabled={value.next_offset===null} onClick={()=>{setHistory(h=>[...h,offset]);setOffset(value.next_offset!);}}>{tr("Weiterlesen")}</button></footer>
    </>}
  </section>;
}
