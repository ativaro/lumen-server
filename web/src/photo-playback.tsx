import { useEffect, useState } from "react";
import { api, type Task } from "./api";
import { tr } from "./i18n";
import type { Photo } from "./photos";

export default function PhotoPlayback({photo, source}: {photo: Photo; source:(photo:Photo, kind:string)=>string}) {
  const movie = photo.mime.startsWith("video/");
  const [live, setLive] = useState(false), [companion, setCompanion] = useState<Photo|null>(null);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => { setLive(false); setCompanion(null); setError(""); }, [photo.id]);
  useEffect(() => {
    if (!live || !photo.live_video_id) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setBusy(true); setError("");
    void (async () => {
      let video = await api<Photo>(`/photos/${photo.live_video_id}`, undefined, undefined, signal);
      // A shared movie exposes its playback route, never the owner's internal variant ID.
      if (!video.shared_folder && !video.metadata?.playback_id) {
        if (!video.can_write) throw Error(tr("Die Wiedergabe muss zuerst von einer berechtigten Person vorbereitet werden."));
        let task = await api<Task>(`/photos/${video.id}/process`, {request_id:crypto.randomUUID()}, undefined, signal);
        for (let attempt=0; attempt<120 && ["queued","running"].includes(task.state); attempt++) {
          await new Promise<void>(resolve => {
            const done = () => { window.clearTimeout(timer); signal.removeEventListener("abort", done); resolve(); };
            const timer = window.setTimeout(done, 2000); signal.addEventListener("abort", done, {once:true});
          });
          if (signal.aborted) return;
          task = await api<Task>(`/tasks/${task.id}`, undefined, undefined, signal);
        }
        if (task.state !== "completed") throw Error(task.error || tr("Die Vorbereitung läuft noch. Bitte später erneut öffnen."));
        video = await api<Photo>(`/photos/${video.id}`, undefined, undefined, signal);
      }
      if (!signal.aborted) setCompanion(video);
    })().catch(e => { if (!signal.aborted) setError((e as Error).message); })
      .finally(() => { if (!signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [live, photo.live_video_id]);
  const video = movie ? photo : companion;
  if (!movie && !photo.live_video_id) return null;
  return <div className={"photo-playback" + (movie || live ? " active" : "")}>
    {(movie || live) && video && <video key={video.id+video.processed_at} controls playsInline preload="metadata"
      autoPlay={!movie} muted={!movie} aria-label={video.name} poster={source(video,"preview")}
      src={source(video,"playback")} onError={() => setError(tr("Die Wiedergabe ist nicht erreichbar. Bitte neu laden oder das Original herunterladen."))}/>}
    {!movie && <button type="button" className="photo-live-toggle" aria-pressed={live} onClick={() => setLive(value=>!value)}>
      {tr(live ? "Foto anzeigen" : "Live Photo abspielen")}</button>}
    {busy && live && <p role="status">{tr("Live Photo wird vorbereitet …")}</p>}
    {error && (movie || live) && <div className="photo-playback-error" role="alert"><p>{tr(error)}</p>
      <a href={`/api/files/${(video?.id ?? photo.live_video_id ?? photo.id)}/content`}>{tr("Original herunterladen")}</a></div>}
  </div>;
}
