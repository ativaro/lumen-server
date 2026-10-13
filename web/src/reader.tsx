import { SaveToFiles } from "./save-to-files";
import { ContextTranslation } from "./context-translation";
import { lazy, Suspense, useEffect, useState } from "react";
import { ArrowLeft, BookOpen, Download, FileText, ZoomIn, ZoomOut } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, type Space } from "./api";
import { tr } from "./i18n";
import { Empty } from "./ui";
import { viewKind, TEXT_LIMIT, type ViewFile } from "./file-view";
import "./reader.css";
const PDFReader = lazy(() => import("./pdf-reader"));

export default function Reader({ space, initialId, back }: {
  space: Space; initialId?: string; back: (id?: string) => void;
}) {
  const [files, setFiles] = useState<ViewFile[]>([]), [selected, setSelected] = useState(initialId ?? "");
  const [chosen, setChosen] = useState<ViewFile | null>(null), [content, setContent] = useState("");
  const [error, setError] = useState(""), [loading, setLoading] = useState(false), [zoom, setZoom] = useState(1);
  const kind = chosen ? viewKind(chosen) : null;
  const contentUrl = chosen ? "/api/files/" + chosen.id + "/content" : "";
  useEffect(() => { setSelected(initialId ?? ""); }, [initialId]);
  useEffect(() => {
    const c = new AbortController();
    api<ViewFile[]>("/files?workspace=" + space.id, undefined, undefined, c.signal)
      .then(setFiles).catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, [space.id]);
  useEffect(() => {
    const c = new AbortController(); setChosen(null); setContent(""); setError(""); setZoom(1);
    if (!selected) { setLoading(false); return; }
    setLoading(true);
    (async () => {
      try {
        const file = await api<ViewFile>("/files/" + selected, undefined, undefined, c.signal);
        if (file.workspace_id !== space.id) throw Error(tr("Die Datei gehört zu einem anderen Projekt."));
        if (c.signal.aborted) return;
        setChosen(file);
        if (["text", "markdown"].includes(viewKind(file))) {
          if (file.size > TEXT_LIMIT) throw Error(tr("Die Textvorschau ist auf 2 MB begrenzt. Du kannst die Datei herunterladen."));
          const response = await fetch("/api/files/" + selected + "/content", { signal: c.signal });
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
  }, [selected, space.id]);
  const options = chosen && !files.some(f => f.id === chosen.id) ? [chosen, ...files] : files;
  return <section className="lr-shell" aria-label="Lumen Reader">
    <header className="lr-header"><button className="secondary" onClick={() => back(selected || undefined)}><ArrowLeft size={17}/>{tr("Zurück zu Drive")}</button><div><span className="eyebrow">{tr("LESEN & ANSCHAUEN")}</span><h1><BookOpen size={24}/>Lumen Reader</h1></div>{chosen && <a className="secondary" href={contentUrl}><Download size={16}/>{tr("Herunterladen")}</a>}</header>
    <div className="lr-toolbar"><label>{tr("Datei")}<select aria-label={tr("Datei im Reader")} value={selected} onChange={e => setSelected(e.target.value)}><option value="">{tr("Datei auswählen")}</option>{options.map(f => <option key={f.id} value={f.id}>{f.name} · {tr("Version")} {f.version}</option>)}</select></label>{kind === "image" && <div className="lr-zoom"><button aria-label={tr("Verkleinern")} disabled={zoom <= 0.5} onClick={() => setZoom(z => z - 0.25)}><ZoomOut size={18}/></button><span>{Math.round(zoom * 100)}%</span><button aria-label={tr("Vergrößern")} disabled={zoom >= 3} onClick={() => setZoom(z => z + 0.25)}><ZoomIn size={18}/></button></div>}</div>
    {chosen && chosen.purpose && chosen.purpose !== "user" && <div className="lr-toolbar"><p>{tr("Diese Datei gehört zu einer Lumen-App. Eine gespeicherte Kopie kannst du in Drive unabhängig bearbeiten.")}</p><SaveToFiles key={chosen.id} file={chosen.id} writable={space.role !== "reader"}/></div>}
    {error && <p className="error" role="alert">{error}</p>}{loading && <p role="status">{tr("Datei wird geladen …")}</p>}
    {!selected && <Empty icon={BookOpen} title={tr("Deine Dateien in Ruhe ansehen")} text={tr("PDF, Bilder, Text, Markdown, Audio und Video direkt aus Lumen Drive öffnen.")}/>}
    {chosen && !loading && !error && <ContextTranslation key={chosen.id} space={space} source={chosen.name}>
      {kind === "pdf" && <Suspense fallback={<p role="status">{tr("PDF wird geladen …")}</p>}><PDFReader key={chosen.id} space={space} initialId={chosen.id} embedded/></Suspense>}
      {kind === "markdown" && <article className="lr-paper"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{ img: ({alt}) => <span className="lr-image-note">[{tr("Bild")}: {alt}]</span>, a: ({href, children}) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> }}>{content || tr("Diese Datei ist leer.")}</ReactMarkdown></article>}
      {kind === "text" && <pre className="lr-text">{content || tr("Diese Datei ist leer.")}</pre>}
      {kind === "image" && <div className="lr-image"><img src={contentUrl + "?preview=true"} alt={chosen.name} style={{width:zoom > 1 ? `${zoom * 100}%` : undefined,maxWidth:zoom > 1 ? "none" : `${zoom * 100}%`}} onError={() => setError(tr("Dieses Bild konnte nicht dargestellt werden."))}/></div>}
      {kind === "audio" && <div className="lr-media"><FileText size={42}/><h2>{chosen.name}</h2><audio controls preload="metadata" src={contentUrl + "?preview=true"} onError={() => setError(tr("Dieses Medienformat kann der Browser nicht abspielen."))}/></div>}
      {kind === "video" && <div className="lr-media"><video controls preload="metadata" src={contentUrl + "?preview=true"} onError={() => setError(tr("Dieses Medienformat kann der Browser nicht abspielen."))}/></div>}
      {kind === "download" && <Empty icon={FileText} title={tr("Für dieses Format gibt es noch keine Vorschau")} text={tr("Du kannst die Datei herunterladen und in einer passenden Anwendung öffnen. Office-Dateien werden hier noch nicht gerendert.")}/>}
    </ContextTranslation>}
  </section>;
}
