import type { LucideIcon } from "lucide-react";

// A video can belong to a place or a year before it has a thumbnail.
export function PhotoCover({file, icon: Icon}: {file?: string | null; icon: LucideIcon}) {
  return <span className="photos-tile">
    <Icon size={30} aria-hidden/>
    {file && <img key={file} src={`/api/photos/${file}/thumbnail`} alt="" loading="lazy"
      onError={event => { event.currentTarget.hidden = true; }}/>}
  </span>;
}
