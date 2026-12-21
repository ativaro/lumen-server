// Adapted from Pictus 9c532102 web/src/components/Lightbox.tsx:
// identity-bound preview decoding, bounded adjacent preloads, rotation and pointer swipe.
// Lumen owns the selected photo, authorized URLs and mutations; the dialog is native.
// Chat shows a picture of a message in it: one picture, without details.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Camera, ChevronLeft, ChevronRight, Info, RotateCcw, RotateCw, X } from "lucide-react";
import { tr } from "./i18n";
import { InChat } from "./chat-links";
import type { Photo } from "./photos";
import PhotoPlayback from "./photo-playback";
import "./photos.css";

export default function PhotoLightbox({ photo, list, source, select, close, details, actions, loading, hasMore, more, label = tr("Photos – Bildansicht"), closeLabel = tr("Foto schließen") }: {
  photo: Photo; list: Photo[]; source: (photo: Photo, kind: string) => string;
  select: (photo: Photo) => void; close: () => void; details?: ReactNode; actions: ReactNode;
  loading: boolean; hasMore: boolean; more: () => void; label?: string; closeLabel?: string;
}) {
  // Without a list there is nothing to step through; Photos always has one.
  const listed = list.length > 0 || hasMore;
  const dialog = useRef<HTMLDialogElement>(null), stageRef = useRef<HTMLDivElement>(null);
  const [info, setInfo] = useState(false), [rot, setRot] = useState(0);
  const [loadedPhotoId, setLoadedPhotoId] = useState<string | null>(null);
  const [displayPhotoId, setDisplayPhotoId] = useState<string | null>(null);
  const [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0);
  const [swipeX, setSwipeX] = useState(0), [swiping, setSwiping] = useState(false);
  const adjacentPreloads = useRef<Map<string, HTMLImageElement>>(new Map());
  const pendingNext = useRef<string | null>(null);
  const identity = `${photo.id}:${photo.processed_at}`, current = useRef(identity); current.current = identity;
  const imgLoaded = loadedPhotoId === identity;
  const photoIndexById = useMemo(() => new Map(list.map((asset, index) => [asset.id, index])), [list]);
  const index = photoIndexById.get(photo.id) ?? -1;
  const clearAdjacentPreloads = useCallback(() => {
    for (const image of adjacentPreloads.current.values()) { image.removeAttribute("src"); image.srcset = ""; }
    adjacentPreloads.current.clear();
  }, []);
  useEffect(() => {
    const node = dialog.current!; node.showModal();
    const overflow = document.body.style.overflow; document.body.style.overflow = "hidden";
    return () => { node.close(); document.body.style.overflow = overflow; };
  }, []);
  useEffect(() => clearAdjacentPreloads, [clearAdjacentPreloads]);
  useEffect(() => {
    const stage = stageRef.current!;
    const measure = () => {
      stage.style.setProperty("--photo-stage-width", `${stage.clientWidth}px`);
      stage.style.setProperty("--photo-stage-height", `${stage.clientHeight}px`);
    };
    const observer = new ResizeObserver(measure); observer.observe(stage); measure();
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    setLoadedPhotoId(null); setFailed(false); setRot(0); setSwipeX(0); setSwiping(false);
    const frame = requestAnimationFrame(() => setDisplayPhotoId(identity));
    return () => cancelAnimationFrame(frame);
  }, [identity, attempt]);
  useEffect(() => {
    if (!imgLoaded || index < 0 || (navigator as Navigator & { connection?: { saveData?: boolean } }).connection?.saveData) {
      clearAdjacentPreloads(); return;
    }
    const neighbors = [list[index - 1], list[index + 1]].filter(asset => asset?.ready && !asset.trashed);
    const wanted = new Set(neighbors.map(asset => source(asset, "preview")));
    for (const [id, image] of adjacentPreloads.current) if (!wanted.has(id)) { image.removeAttribute("src"); adjacentPreloads.current.delete(id); }
    for (const asset of neighbors) {
      const url = source(asset, "preview");
      if (adjacentPreloads.current.has(url)) continue;
      const image = new Image(); image.decoding = "async"; image.fetchPriority = "low"; image.src = url;
      adjacentPreloads.current.set(url, image);
    }
  }, [imgLoaded, list, index, source, clearAdjacentPreloads]);
  const step = useCallback((delta: number) => {
    if (index < 0) return;
    const target = list[index + delta];
    if (target) select(target);
    else if (delta > 0 && hasMore && !loading) { pendingNext.current = photo.id; more(); }
  }, [index, list, select, hasMore, loading, more, photo.id]);
  useEffect(() => {
    if (pendingNext.current !== photo.id) { pendingNext.current = null; return; }
    const next = list[index + 1];
    if (index >= 0 && next) { pendingNext.current = null; select(next); }
    else if (!hasMore) pendingNext.current = null;
  }, [list, index, photo.id, hasMore, select]);
  // A metadata refresh must not tear down an in-progress pointer gesture.
  const stepRef = useRef(step); stepRef.current = step;
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      if (target.closest("input, textarea, select, video, [contenteditable=true]") || target.closest("dialog") !== dialog.current) return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") { event.preventDefault(); step(event.key === "ArrowRight" ? 1 : -1); }
      if (event.key.toLowerCase() === "r") setRot(r => (r + (event.shiftKey ? 270 : 90)) % 360);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [step]);
  useEffect(() => {
    const stage = stageRef.current; if (!stage) return;
    let startX = 0, startY = 0, active = false, lockedAxis: "h" | "v" | null = null;
    const threshold = Math.min(80, stage.clientWidth * .18);
    function onDown(e: PointerEvent) {
      if ((e.target as HTMLElement).closest("button, a, video") || (e.pointerType === "mouse" && e.button !== 0)) return;
      startX = e.clientX; startY = e.clientY; active = true; lockedAxis = null; stage!.setPointerCapture(e.pointerId);
    }
    function onMove(e: PointerEvent) {
      if (!active) return;
      const dx = e.clientX - startX, dy = e.clientY - startY;
      if (!lockedAxis) {
        if (Math.abs(dx) <= 8 && Math.abs(dy) <= 8) return;
        lockedAxis = Math.abs(dx) > Math.abs(dy) ? "h" : "v";
        if (lockedAxis === "h") setSwiping(true);
      }
      if (lockedAxis !== "h") return;
      e.preventDefault(); setSwipeX(dx);
      if (Math.abs(dx) > threshold) { stepRef.current(dx < 0 ? 1 : -1); active = false; setSwiping(false); setSwipeX(0); }
    }
    function onUp(e: PointerEvent) {
      active = false; setSwiping(false); setSwipeX(0);
      if (stage!.hasPointerCapture(e.pointerId)) stage!.releasePointerCapture(e.pointerId);
    }
    stage.addEventListener("pointerdown", onDown); stage.addEventListener("pointermove", onMove);
    stage.addEventListener("pointerup", onUp); stage.addEventListener("pointercancel", onUp);
    return () => {
      stage.removeEventListener("pointerdown", onDown); stage.removeEventListener("pointermove", onMove);
      stage.removeEventListener("pointerup", onUp); stage.removeEventListener("pointercancel", onUp);
    };
  }, [photo.id]);

  return <dialog className="photo-lightbox" ref={dialog} aria-label={label} onCancel={e => { e.preventDefault(); close(); }}>
    <header className="photo-lightbox-header"><button autoFocus onClick={close} aria-label={closeLabel}><X size={21}/></button><strong>{photo.name}</strong>
      <span>{listed && index >= 0 ? `${index + 1} / ${list.length}${hasMore ? "+" : ""}` : ""}</span>{details !== undefined && <button aria-pressed={info} onClick={() => setInfo(v => !v)}><Info size={18}/>{tr("Bilddetails")}</button>}</header>
    <div className={"photo-lightbox-body" + (info ? " with-info" : "")}>
      <div className="photo-lightbox-stage" ref={stageRef}>
        {photo.ready && !photo.trashed ? <>
          {!imgLoaded && <img className="photo-lightbox-thumb" src={source(photo, "thumbnail")} alt="" aria-hidden="true" draggable={false}/>}
          {displayPhotoId === identity && !photo.mime.startsWith("video/") && <img key={identity + attempt} className={"photo-lightbox-image" + (rot % 180 ? " quarter-turn" : "")} src={source(photo, "preview")} alt={photo.name} decoding="async" fetchPriority="high" draggable={false}
            style={{ opacity: imgLoaded ? 1 : 0, transform: `translateX(${swipeX}px) rotate(${rot}deg)`, transition: swiping ? "none" : undefined }}
            onLoad={e => { const image = e.currentTarget; void image.decode().catch(() => {}).then(() => { if (current.current === identity) setLoadedPhotoId(identity); }); }}
            onError={() => { if (current.current === identity) setFailed(true); }}/>}<PhotoPlayback key={photo.id} photo={photo} source={source}/></> : <div className="photo-lightbox-unready"><Camera size={56}/><p>{tr(photo.trashed ? "Foto im Papierkorb" : "Noch keine Vorschau")}</p><button onClick={() => setInfo(true)}>{tr("Bilddetails öffnen")}</button></div>}
        {failed && <div className="photo-lightbox-failure" role="alert"><p>{tr("Die Vorschau ist nicht erreichbar. Prüfe den Dateispeicher und lade neu.")}</p><button onClick={() => setAttempt(n => n + 1)}>{tr("Erneut versuchen")}</button></div>}
        {listed && <><button className="photo-lightbox-prev" disabled={index <= 0} onClick={() => step(-1)} aria-label={tr("Vorheriges Foto")}><ChevronLeft/></button>
        <button className="photo-lightbox-next" disabled={index < 0 || (index === list.length - 1 && (!hasMore || loading))} onClick={() => step(1)} aria-label={tr("Nächstes Foto")}><ChevronRight/></button></>}
        {!photo.mime.startsWith("video/") && <div className="photo-lightbox-rotate"><button onClick={() => setRot(r => (r + 270) % 360)} aria-label={tr("Ansicht nach links drehen")}><RotateCcw size={18}/></button><button onClick={() => setRot(r => (r + 90) % 360)} aria-label={tr("Ansicht nach rechts drehen")}><RotateCw size={18}/></button></div>}
      </div>
      {info && <aside className="photo-lightbox-info">{details}<InChat closed kind="file" id={photo.id} title={photo.name}/></aside>}
    </div>
    <footer className="photo-lightbox-actions">{actions}</footer>
  </dialog>;
}
