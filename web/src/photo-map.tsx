import { useState } from "react";
import { decimal, tr } from "./i18n";

export type PhotoPlace = { id: string; latitude: number; longitude: number; count: number; locality?: {name: string; country: string; distance_km: number} | null };

export function placeTitle(place: PhotoPlace) {
  return place.locality ? `${tr("Nahe")} ${place.locality.name} (${place.locality.country})` : `${decimal(place.latitude, 3)}, ${decimal(place.longitude, 3)}`;
}

// Pictus' same-origin Natural Earth atlas. No external tiles or location requests.
export default function PhotoMap<T extends PhotoPlace>({ places, select }: { places: T[]; select: (place: T) => void }) {
  const [zoom, setZoom] = useState(1);
  return <section className="photo-map" aria-label={tr("Fotokarte")}>
    <div className="photo-map-controls"><button disabled={zoom === 1} onClick={() => setZoom(n => n / 2)} aria-label={tr("Karte verkleinern")}>−</button><span>{zoom}×</span><button disabled={zoom === 8} onClick={() => setZoom(n => n * 2)} aria-label={tr("Karte vergrößern")}>+</button><small>{tr("Karte verschieben: scrollen oder wischen.")}</small></div>
    <div className="photo-map-scroll" tabIndex={0} aria-label={tr("Weltkarte mit Fotoorten")}>
      <div className="photo-map-world" style={{ width: `${zoom * 100}%` }}>
        <img src="/photos-world.svg" alt="" draggable={false}/>
        {places.map(place => <button key={place.id} style={{ left: `${(place.longitude + 180) / 3.6}%`, top: `${(90 - place.latitude) / 1.8}%` }} onClick={() => select(place)} aria-label={`${place.count} ${tr("Fotos")}: ${placeTitle(place)}`}>{place.count}</button>)}
      </div>
    </div><small className="photo-map-credit">Natural Earth · {tr("Offline-Karte")} · <a href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a> (<a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>) · {tr("Ortsnamen sind ungefähre Angaben zum nächstgelegenen Ort, keine Adressen.")}</small>
  </section>;
}
