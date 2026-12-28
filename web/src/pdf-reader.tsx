import { accountFetch } from "./account-request.ts";
import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  ChevronLeft,
  ChevronRight,
  Bookmark,
  Trash2,
} from "lucide-react";
import {
  type PDFDocumentProxy,
} from "pdfjs-dist";
import {getDocument} from "./pdf-runtime";
import { api } from "./api";
import { tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
type FileRow = {
  id: string;
  name: string;
  mime: string;
  version: number;
  size: number;
  can_write: boolean;
};
type Mark = { id: string; page: number; quote: string; note: string };
export default function Reader({
  initialId,
  initialPage = 1,
  embedded = false,
  source,
}: {
  initialId?: string;
  initialPage?: number;
  embedded?: boolean;
  source?: { id: string; title: string; url: string };
}) {
  const [files, setFiles] = useState<FileRow[]>([]),
    [selected, setSelected] = useState(initialId ?? ""),
    [doc, setDoc] = useState<PDFDocumentProxy | null>(null),
    [page, setPage] = useState(initialPage),
    [zoom, setZoom] = useState(1),
    [text, setText] = useState(""),
    [quote, setQuote] = useState(""),
    [note, setNote] = useState(""),
    [marks, setMarks] = useState<Mark[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(false);
  const [chosen, setChosen] = useState<FileRow | null>(null);
  useEffect(()=>{if(doc)setPage(Math.min(doc.numPages,initialPage));},[initialPage,doc]);
  const canvas = useRef<HTMLCanvasElement>(null),
    transcript = useRef<HTMLParagraphElement>(null);
  useEffect(() => { setSelected(initialId ?? ""); }, [initialId]);
  useEffect(() => {
    if (source||embedded) return;
    let alive = true;
    api<FileRow[]>("/files")
      .then((rows) => {
        if (alive) {
          setFiles(rows.filter((f) => f.mime === "application/pdf"));
        }
      })
      .catch((e) => alive && setError(e.message));
    return () => {
      alive = false;
    };
  }, [initialId, source?.url,embedded]);
  useEffect(() => {
    setDoc(null);
    setChosen(null);
    setMarks([]);
    setPage(initialPage);
    setQuote("");
    setNote("");
    setText("");
    setError("");
    if (!selected) return;
    let alive = true;
    const controller = new AbortController();
    let loadingTask: ReturnType<typeof getDocument> | undefined;
    setLoading(true);
    (async () => {
      try {
        if (source && !/^\/api\/translate\/pdf\/[a-f0-9-]{36}\/(original|result)$/.test(source.url))
          throw Error(tr("Ungültige PDF-Quelle."));
        const metadata: FileRow = source ? { id: selected, name: source.title, mime: 'application/pdf', version: 1, size: 0, can_write: false }
          : await api<FileRow>("/files/" + selected, undefined, undefined, controller.signal);
        if (!alive) return;
        setChosen(metadata);
        let response = await accountFetch(source?.url ?? "/api/files/" + selected + "/content", {
          signal: controller.signal,
        });
        for (let attempt = 0; source && response.status === 503 && attempt < 2; attempt++) {
          await response.body?.cancel();
          await new Promise(resolve => setTimeout(resolve, (attempt + 1) * 500));
          if (!alive) return;
          response = await accountFetch(source.url, { signal: controller.signal });
        }
        if (!response.ok) throw Error(tr("PDF konnte nicht geladen werden."));
        const bytes = new Uint8Array(await response.arrayBuffer());
        if (
          bytes.length > 64 * 1024 ** 2 ||
          !new TextDecoder("latin1")
            .decode(bytes.slice(0, 1024))
            .includes("%PDF-")
        )
          throw Error(tr("Ungültige PDF-Datei."));
        if (!alive) return;
        loadingTask = getDocument({
          data: bytes,
          enableXfa: false,
          useSystemFonts: false,
          cMapUrl: "/pdfjs/cmaps/",
          cMapPacked: true,
          standardFontDataUrl: "/pdfjs/standard_fonts/",
          wasmUrl: "/pdfjs/wasm/",
          iccUrl: "/pdfjs/iccs/",
        });
        const pdf = await loadingTask.promise;
        if (pdf.numPages > 2000)
          throw Error(tr("Maximal 2.000 Seiten pro PDF."));
        if (alive) { setDoc(pdf); setPage(Math.min(pdf.numPages, initialPage)); }
        if (!source) {
          const saved = await api<Mark[]>("/files/" + selected + "/marks");
          if (alive) setMarks(saved);
        }
      } catch (e: any) {
        if (alive)
          setError(
            e.name === "PasswordException"
              ? tr(
                  "Passwortgeschützte PDFs bitte lokal entsperren und erneut hochladen.",
                )
              : e.message,
          );
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
      controller.abort();
      if (loadingTask) void loadingTask.destroy().catch(() => {});
    };
  }, [selected, source?.url]);
  useEffect(() => {
    if (!doc || !canvas.current) return;
    let alive = true;
    let render:
      | ReturnType<Awaited<ReturnType<PDFDocumentProxy["getPage"]>>["render"]>
      | undefined;
    setText("");
    setQuote("");
    (async () => {
      try {
        const pdfPage = await doc.getPage(page);
        if (!alive) return;
        const base = pdfPage.getViewport({ scale: 1 });
        const scale = Math.min(
          zoom * 1.5,
          Math.sqrt(8000000 / (base.width * base.height)),
          4096 / Math.max(base.width, base.height),
        );
        const viewport = pdfPage.getViewport({ scale });
        const target = canvas.current!;
        target.width = Math.ceil(viewport.width);
        target.height = Math.ceil(viewport.height);
        render = pdfPage.render({
          canvas: target,
          viewport,
          annotationMode: 0,
        });
        await render.promise;
        const content = await pdfPage.getTextContent();
        if (alive)
          setText(
            content.items
              .map((item) =>
                "str" in item
                  ? item.str + ("hasEOL" in item && item.hasEOL ? "\n" : " ")
                  : "",
              )
              .join("")
              .slice(0, 100000),
          );
      } catch (e: any) {
        if (alive && e.name !== "RenderingCancelledException")
          setError(tr("Diese PDF-Seite konnte nicht dargestellt werden."));
      }
    })();
    return () => {
      alive = false;
      render?.cancel();
    };
  }, [doc, page, zoom]);
  async function save() {
    setBusy(true);
    setError("");
    try {
      const saved = await api<Mark>("/files/" + selected + "/marks", {
        id: crypto.randomUUID(),
        page,
        quote,
        note,
      });
      setMarks((current) => [...current, saved]);
      setQuote("");
      setNote("");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      {!embedded && <PageTitle eyebrow={tr("LESEN & FESTHALTEN")} title="Lumen Reader" />}
      <section className="panel reader-toolbar">
        {!embedded && <label>
          {tr("Dokument")}
          <select
            disabled={busy}
            aria-label={tr("Dokument")}
            value={selected}
            onChange={(e) => setSelected(e.target.value)}
          >
            <option value="">{tr("PDF auswählen")}</option>
            {files.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name} · {tr("Version")} {f.version}
              </option>
            ))}
          </select>
        </label>}
        {doc && (
          <>
            <button
              aria-label={tr("Vorherige Seite")}
              disabled={page <= 1}
              onClick={() => setPage(page - 1)}
            >
              <ChevronLeft size={18} />
            </button>
            <label>
              {tr("Seite")}
              <input
                type="number"
                min={1}
                max={doc.numPages}
                value={page}
                onChange={(e) =>
                  setPage(
                    Math.max(
                      1,
                      Math.min(doc.numPages, Number(e.target.value) || 1),
                    ),
                  )
                }
              />
            </label>
            <span>/ {doc.numPages}</span>
            <button
              aria-label={tr("Nächste Seite")}
              disabled={page >= doc.numPages}
              onClick={() => setPage(page + 1)}
            >
              <ChevronRight size={18} />
            </button>
            <label>
              {tr("Zoom")}
              <select
                value={zoom}
                onChange={(e) => setZoom(Number(e.target.value))}
              >
                {[0.75, 1, 1.5, 2].map((z) => (
                  <option key={z} value={z}>
                    {z * 100}%
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
      </section>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {loading && <p role="status">{tr("PDF wird geladen …")}</p>}
      {!selected ? (
        <Empty
          icon={BookOpen}
          title={tr("Deine Dokumente in Ruhe lesen")}
          text={tr(
            "Lade PDFs in Drive hoch. Markierungen bleiben an der jeweiligen Dateiversion.",
          )}
        />
      ) : (
        <div className={source ? "reader-layout reader-preview" : "reader-layout"}>
          <section className="panel reader-document">
            <canvas
              ref={canvas}
              aria-label={tr("PDF-Seite") + " " + page}
              style={{
                maxWidth: zoom > 1 ? "none" : "100%",
                width: zoom > 1 ? `${zoom * 100}%` : "100%",
              }}
            />
            {doc && (
              <details>
                <summary>{tr(source ? "Seitentext lesen" : "Seitentext lesen und markieren")}</summary>
                <p
                  ref={transcript}
                  className="preserve-lines reader-transcript"
                  tabIndex={0}
                >
                  {text || tr("Kein auslesbarer Text auf dieser Seite.")}
                </p>
                {chosen?.can_write === true && (
                  <button
                    onClick={() => {
                      const selection = window.getSelection();
                      if (
                        selection &&
                        transcript.current?.contains(selection.anchorNode) &&
                        transcript.current?.contains(selection.focusNode)
                      )
                        setQuote(selection.toString().slice(0, 4000));
                    }}
                  >
                    {tr("Ausgewählten Text merken")}
                  </button>
                )}
              </details>
            )}
          </section>
          {!source && <aside className="panel reader-notes">
            <h2>
              <Bookmark size={20} /> {tr("Markierungen")}
            </h2>
            <p className="muted">
              {chosen?.name} · {tr("Version")} {chosen?.version}
            </p>
            {doc && chosen?.can_write === true && (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  void save();
                }}
              >
                <label>
                  {tr("Textauszug")}
                  <textarea
                    maxLength={4000}
                    value={quote}
                    onChange={(e) => setQuote(e.target.value)}
                  />
                </label>
                <label>
                  {tr("Deine Notiz")}
                  <textarea
                    maxLength={4000}
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                  />
                </label>
                <button className="primary" disabled={busy}>
                  <Bookmark size={16} />
                  {tr("Seite merken")}
                </button>
              </form>
            )}
            {marks.map((mark) => (
              <article key={mark.id} className="reader-mark">
                <button
                  className="link-button"
                  onClick={() =>
                    setPage(Math.min(doc?.numPages ?? 1, mark.page))
                  }
                >
                  {tr("Seite")} {mark.page}
                </button>
                {mark.quote && <blockquote>{mark.quote}</blockquote>}
                {mark.note && <p className="preserve-lines">{mark.note}</p>}
                {chosen?.can_write === true && (
                  <button
                    aria-label={tr("Markierung entfernen")}
                    onClick={async () => {
                      try {
                        await api(
                          "/files/" + selected + "/marks/" + mark.id,
                          undefined,
                          "DELETE",
                        );
                        setMarks((rows) =>
                          rows.filter((row) => row.id !== mark.id),
                        );
                      } catch (e: any) {
                        setError(e.message);
                      }
                    }}
                  >
                    <Trash2 size={16} />
                  </button>
                )}
              </article>
            ))}
          </aside>}
        </div>
      )}
    </>
  );
}
