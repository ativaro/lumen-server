import { accountFetch } from "./account-request.ts";
import { DocumentContent } from "./document-content";
import { SaveToFiles } from "./save-to-files";
import { ContextTranslation } from "./context-translation";
import { Suspense, useEffect, useState } from "react";
import { ArrowLeft, BookOpen, Download, FileText, ZoomIn, ZoomOut } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api } from "./api";
import { tr } from "./i18n";
import { InChat } from "./chat-links";
import { Empty, later } from "./ui";
import { viewKind, TEXT_LIMIT, type ViewFile } from "./file-view";
import "./reader.css";
const PDFReader = later(() => import("./pdf-reader"));

function ImageContent({file,zoom}:{file:ViewFile;zoom:number}) {
  const direct=/^image\/(png|jpeg|webp|gif)$/.test(file.mime);
  const [source,setSource]=useState(""),[error,setError]=useState(""),[retry,setRetry]=useState(0);
  useEffect(()=>{
    const c=new AbortController();let objectUrl="";setSource("");setError("");
    if(direct){setSource(`/api/files/${file.id}/content?preview=true`);return;}
    api<{_image?:{mime_type:string;data:string}}>(`/drive/documents/${file.id}/content?revision=${file.version}&page=1`,undefined,undefined,c.signal)
      .then(value=>{if(c.signal.aborted)return;if(value._image?.mime_type!=="image/jpeg"||!value._image.data)throw Error(tr("Dieses Bild konnte nicht dargestellt werden."));objectUrl=URL.createObjectURL(new Blob([Uint8Array.from(atob(value._image.data),c=>c.charCodeAt(0))],{type:"image/jpeg"}));setSource(objectUrl);})
      .catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>{c.abort();if(objectUrl)URL.revokeObjectURL(objectUrl);};
  },[file.id,file.version,direct,retry]);
  return <div className="lr-image">{error?<div><p role="alert" className="error">{error}</p><button onClick={()=>setRetry(n=>n+1)}>{tr("Erneut versuchen")}</button></div>:source?<img src={source} alt={file.name} style={{width:zoom>1?`${zoom*100}%`:undefined,maxWidth:zoom>1?"none":`${zoom*100}%`}} onError={()=>setError(tr("Dieses Bild konnte nicht dargestellt werden."))}/>:<p role="status">{tr("Bildvorschau wird vorbereitet …")}</p>}</div>;
}

export default function Reader({ canCreate, initialId, back, backLabel, fixed=false }: {
  backLabel?: string; fixed?:boolean;
  canCreate: boolean; initialId?: string; back?: (id?: string) => void;
}) {
  const [files, setFiles] = useState<ViewFile[]>([]), [selected, setSelected] = useState(initialId ?? "");
  const [chosen, setChosen] = useState<ViewFile | null>(null), [content, setContent] = useState("");
  const [error, setError] = useState(""), [loading, setLoading] = useState(false), [zoom, setZoom] = useState(1);
  const [extracted,setExtracted]=useState(false);
  const kind = chosen ? viewKind(chosen) : null;
  const contentUrl = chosen ? "/api/files/" + chosen.id + "/content" : "";
  useEffect(() => { setSelected(initialId ?? ""); }, [initialId]);
  useEffect(() => {
    if(fixed)return;
    const c = new AbortController();
    api<ViewFile[]>("/files", undefined, undefined, c.signal)
      .then(setFiles).catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, [fixed]);
  useEffect(() => {
    const c = new AbortController(); setChosen(null); setContent(""); setError(""); setZoom(1); setExtracted(false);
    if (!selected) { setLoading(false); return; }
    setLoading(true);
    (async () => {
      try {
        const file = await api<ViewFile>("/files/" + selected, undefined, undefined, c.signal);
        if (c.signal.aborted) return;
        setChosen(file);
        if (viewKind(file) === "markdown") {
          if (file.size > TEXT_LIMIT) throw Error(tr("Die Textvorschau ist auf 2 MB begrenzt. Du kannst die Datei herunterladen."));
          const response = await accountFetch("/api/files/" + selected + "/content", { signal: c.signal });
          if (!response.ok) throw Error(tr("Datei konnte nicht geladen werden."));
          const buffer = await response.arrayBuffer();
          if (buffer.byteLength > TEXT_LIMIT) throw Error(tr("Die Textvorschau ist auf 2 MB begrenzt. Du kannst die Datei herunterladen."));
          let text: string;
          try { text = new TextDecoder("utf-8", { fatal: true }).decode(buffer); }
          catch { throw Error(tr("Diese Textkodierung wird nicht unterstützt. Bitte die Datei herunterladen.")); }
          if (!c.signal.aborted) setContent(text);
        }
      } catch (e) { if (!c.signal.aborted) setError((e as Error).message); }
      finally { if (!c.signal.aborted) setLoading(false); }
    })();
    return () => c.abort();
  }, [selected]);
  const position=new URLSearchParams(location.search);
  const sourceOffset=position.get("file")===chosen?.id ? Math.max(0,Number(position.get("offset"))||0):0;
  const sourcePage=position.get("file")===chosen?.id ? Math.max(1,Number(position.get("page"))||1):1;
  const options = chosen && !files.some(f => f.id === chosen.id) ? [chosen, ...files] : files;
  return <section className="lr-shell" aria-label="Lumen Reader">
    <header className="lr-header">{back && <button className="secondary" onClick={() => back(selected || undefined)}><ArrowLeft size={17}/>{backLabel || tr("Zurück zum Gespräch")}</button>}<div><span className="eyebrow">{tr("LESEN & ANSCHAUEN")}</span><h1><BookOpen size={24}/>Lumen Reader</h1></div>{chosen && <a className="secondary" href={contentUrl}><Download size={16}/>{tr("Herunterladen")}</a>}</header>
    <div className="lr-toolbar"><label>{tr("Datei")}<select aria-label={tr("Datei im Reader")} value={selected} onChange={e => setSelected(e.target.value)}><option value="">{tr("Datei auswählen")}</option>{options.map(f => <option key={f.id} value={f.id}>{f.name} · {tr("Version")} {f.version}</option>)}</select></label>{kind === "image" && <div className="lr-zoom"><button aria-label={tr("Verkleinern")} disabled={zoom <= 0.5} onClick={() => setZoom(z => z - 0.25)}><ZoomOut size={18}/></button><span>{Math.round(zoom * 100)}%</span><button aria-label={tr("Vergrößern")} disabled={zoom >= 3} onClick={() => setZoom(z => z + 0.25)}><ZoomIn size={18}/></button></div>}</div>
    {chosen?.inbox_source&&<p className="lr-toolbar"><a href={"/?app=inbox&mail="+chosen.inbox_source}>{tr("Originalmail in Lumen Inbox öffnen")}</a></p>}
    {chosen && chosen.purpose && chosen.purpose !== "user" && <div className="lr-toolbar"><p>{tr("Diese Datei gehört zu einer Lumen-App. Eine gespeicherte Kopie kannst du in Drive unabhängig bearbeiten.")}</p><SaveToFiles key={chosen.id} file={chosen.id} writable={canCreate}/></div>}
    {chosen && (!chosen.purpose || chosen.purpose === "user") && <InChat closed kind="file" id={chosen.id} title={chosen.name}/>}
    {error && <p className="error" role="alert">{error}</p>}{loading && <p role="status">{tr("Datei wird geladen …")}</p>}
    {!selected && <Empty icon={BookOpen} title={tr("Deine Dateien in Ruhe ansehen")} text={tr("PDF, Word, Excel, PowerPoint, OpenDocument, Bilder, Text, Markdown, Audio und Video aus Lumen Drive öffnen.")}/>}
    {chosen && !loading && !error && <ContextTranslation key={chosen.id} canCreate={canCreate} source={chosen.name}>
      {kind === "pdf" && <Suspense fallback={<p role="status">{tr("PDF wird geladen …")}</p>}><PDFReader key={chosen.id} initialId={chosen.id} initialPage={sourcePage} embedded/></Suspense>}
      {kind === "markdown" && <article className="lr-paper"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{ img: ({alt}) => <span className="lr-image-note">[{tr("Bild")}: {alt}]</span>, a: ({href, children}) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> }}>{content || tr("Diese Datei ist leer.")}</ReactMarkdown></article>}
      {["text","document"].includes(kind!) && <DocumentContent key={chosen.id} id={chosen.id} revision={chosen.version} initialOffset={sourceOffset}/>}
      {kind === "image" && <ImageContent key={chosen.id} file={chosen} zoom={zoom}/>}
      {kind === "audio" && <div className="lr-media"><FileText size={42}/><h2>{chosen.name}</h2><audio controls preload="metadata" src={contentUrl + "?preview=true"} onError={() => setError(tr("Dieses Medienformat kann der Browser nicht abspielen."))}/></div>}
      {kind === "video" && <div className="lr-media"><video controls preload="metadata" src={contentUrl + "?preview=true"} onError={() => setError(tr("Dieses Medienformat kann der Browser nicht abspielen."))}/></div>}
      {kind === "download" && <DocumentContent key={chosen.id} id={chosen.id} revision={chosen.version} initialOffset={sourceOffset}/>}
      {["pdf","image"].includes(kind!) && <details className="lr-extracted" onToggle={e=>setExtracted(e.currentTarget.open)}><summary>{tr("Text & OCR ansehen")}</summary>{extracted&&<DocumentContent key={chosen.id} id={chosen.id} revision={chosen.version} initialOffset={sourceOffset}/>}</details>}
    </ContextTranslation>}
  </section>;
}
