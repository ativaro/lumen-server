import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Block = {start:number;end:number;method:string;location:Record<string,string|number>};
type Portion = {text:string;next_offset:number|null;blocks:Block[];coverage:{pages?:number;pages_without_text?:number[];pages_unreadable?:number[]};reading?:{format:string}};

function locationName(location:Block["location"]) {
  return Object.entries(location).map(([k,v])=>{
    if(k==="part") return String(v)==="word/document.xml"?tr("Dokument"):String(v).includes("header")?tr("Kopfzeile"):String(v).includes("footer")?tr("Fußzeile"):tr("Dokumentteil");
    return (k==="page"?tr("Seite"):k==="sheet"?tr("Tabellenblatt"):k==="slide"?tr("Folie"):tr(k))+" "+v;
  }).join(" · ")||tr("Text");
}

function blockText(text:string,block:Block) {
  return text.split("\n").map(line=>{
    if(block.location.part&&line.startsWith(block.location.part+" · ")) return line.slice(String(block.location.part).length+3).replace(/^Paragraph \d+: /, "");
    if(block.location.slide&&line===`Slide ${block.location.slide}`) return "";
    return line;
  }).join("\n").trim();
}

function ReadingBlock({text,block}:{text:string;block:Block}) {
  const content=blockText(text,block);
  if(block.location.sheet) return <div className="lr-table"><table><thead><tr><th>{tr("Zelle")}</th><th>{tr("Gespeicherter Inhalt")}</th></tr></thead><tbody>{content.split("\n").filter(Boolean).map((line,i)=>{
    const prefix=String(block.location.sheet)+"!",cell=line.startsWith(prefix)?line.slice(prefix.length):line,at=cell.indexOf(": ");
    return <tr key={i}><th scope="row">{at<0?"":cell.slice(0,at)}</th><td>{at<0?cell:cell.slice(at+2)}</td></tr>;
  })}</tbody></table></div>;
  return <div className="lr-reading-text">{content.split(/\n\s*\n|\n(?=[^\n])/).filter(Boolean).map((paragraph,i)=><p key={i}>{paragraph}</p>)}</div>;
}
export function DocumentContent({id,revision,initialOffset=0}:{id:string;revision:number;initialOffset?:number}) {
  const [offset,setOffset]=useState(initialOffset),[history,setHistory]=useState<number[]>([]);
  const [value,setValue]=useState<Portion|null>(null),[error,setError]=useState(""),[retry,setRetry]=useState(0);
  useEffect(()=>{setOffset(initialOffset);setHistory([]);},[id,revision,initialOffset]);
  useEffect(()=>{const c=new AbortController();setValue(null);setError("");
    api<Portion>(`/drive/documents/${id}/content?revision=${revision}&offset=${offset}`,undefined,undefined,c.signal)
      .then(v=>{if(!c.signal.aborted)setValue(v);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return ()=>c.abort();
  },[id,revision,offset,retry]);
  const characters=Array.from(value?.text??"");
  return <section className="lr-document" aria-label={tr("Dokumentinhalt")}>
    <header><strong>{tr("Inhaltsansicht")}</strong><span>{value?.reading&&value.reading.format.toUpperCase()+" · "}{tr("Abschnitt ab Zeichen")} {offset+1}</span></header>
    {error&&<div><p role="alert" className="error">{error}</p><button className="secondary" onClick={()=>setRetry(n=>n+1)}>{tr("Erneut versuchen")}</button></div>}
    {!value&&!error&&<p role="status">{tr("Dokument wird auf dem Server gelesen …")}</p>}
    {value&&<>{value.coverage.pages_without_text?.length ? <p role="status">{tr("Ohne erkannten Text:")} {value.coverage.pages_without_text.join(", ")}</p>:null}
      {value.coverage.pages_unreadable?.length ? <p role="status">{tr("Nicht gelesen, Seite:")} {value.coverage.pages_unreadable.join(", ")}</p>:null}
      {value.blocks.some(b=>b.method==="office")&&<p className="lr-reading-note">{tr("Lesefassung des gespeicherten Inhalts. Layout, Diagramme und Formeln werden nicht neu berechnet; Makros werden nicht ausgeführt.")}</p>}
      {(value.blocks.length?value.blocks:[{start:offset,end:offset+characters.length,location:{},method:"text"}]).map((b,i)=><article key={i}>
        <h3>{locationName(b.location)}{b.method==="ocr"&&<small> · OCR</small>}</h3>
        {b.method==="office"?<ReadingBlock text={characters.slice(Math.max(0,b.start-offset),Math.max(0,b.end-offset)).join("")} block={b}/>:<pre>{characters.slice(Math.max(0,b.start-offset),Math.max(0,b.end-offset)).join("")}</pre>}
      </article>)}
    </>}
    {/* The way back stays where a section did not load. */}
    {(value||history.length>0)&&<footer><button disabled={!history.length} onClick={()=>{setOffset(history[history.length-1]);setHistory(h=>h.slice(0,-1));}}>{tr("Voriger Abschnitt")}</button><span role="status">{value&&tr(value.next_offset===null?"Ende des Dokuments":"Weiterer Inhalt verfügbar")}</span><button disabled={value?.next_offset==null} onClick={()=>{setHistory(h=>[...h,offset]);setOffset(value!.next_offset!);}}>{tr("Weiterlesen")}</button></footer>}
  </section>;
}
