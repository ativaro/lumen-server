import { useEffect, useRef, useState } from "react";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import { tr } from "./i18n";

export function InboxImage({ source, alt, width, height, cache }: { source: string; alt: string; width?: number; height?: number; cache: PhotoThumbnailCache }) {
  const anchor = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false), [retry, setRetry] = useState(0), [failed, setFailed] = useState(false);
  const [image, setImage] = useState<{ source: string; cache: PhotoThumbnailCache; url: string }>();
  useEffect(() => {
    if (!anchor.current || typeof IntersectionObserver === "undefined") { setVisible(true); return; }
    const observer = new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); } });
    observer.observe(anchor.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!visible) return;
    const controller = new AbortController(); let url: string | undefined;
    setFailed(false); setImage(undefined);
    const show = (blob: Blob) => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob); setImage({ source, cache, url });
    };
    const cached = cache.read(source);
    if (cached) show(cached);
    else void cache.load(source, controller.signal).then(show).catch(error => {
      if (controller.signal.aborted) return;
      if ([401, 403].includes(error.status)) cache.clear();
      setFailed(true);
    });
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [visible, source, cache, retry]);
  return <span ref={anchor} className="li-mail-image-slot">{failed
    ? <button className="li-mail-image-error" type="button" title={alt} onClick={() => setRetry(value => value + 1)}>{tr("Bild nicht verfügbar – erneut laden")}</button>
    : image?.source === source && image.cache === cache
      ? <img src={image.url} alt={alt} width={width} height={height} onError={() => { cache.remove(source); setFailed(true); }} />
      : <span className="muted">{alt || tr("Bild wird geladen …")}</span>}</span>;
}
