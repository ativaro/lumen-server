import { useLayoutEffect, useRef, useState } from "react";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";

export default function PhotoThumbnail({ source, cache, denied }: {
  source: string; cache: PhotoThumbnailCache; denied: () => void;
}) {
  const [image, setImage] = useState<{ source: string; cache: PhotoThumbnailCache; url: string }>();
  const anchor = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false);
  useLayoutEffect(() => {
    const tile = anchor.current?.parentElement;
    if (!tile) return;
    if (typeof IntersectionObserver === "undefined") { setVisible(true); return; }
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); }
    });
    observer.observe(tile);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    if (!visible) return;
    const request = new AbortController();
    let url: string | undefined;
    const show = (blob: Blob) => {
      if (request.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setImage({ source, cache, url });
    };
    const cached = cache.read(source);
    if (cached) show(cached);
    else void cache.load(source, request.signal).then(show).catch(error => {
      if (!request.signal.aborted && [401, 403].includes(error.status)) denied();
    });
    return () => {
      request.abort();
      if (url) URL.revokeObjectURL(url);
    };
    // The gallery owns access revocation; a new callback must not restart image downloads.
  }, [source, cache, visible]);
  return <><span ref={anchor} hidden/>{image?.source === source && image.cache === cache
    ? <img src={image.url} alt="" onError={e => { e.currentTarget.hidden = true; }}/>
    : null}</>;
}
