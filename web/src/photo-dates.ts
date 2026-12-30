import type { Photo } from "./photos";
import { uiLanguage } from "./i18n";

export const monthOf = (photo: Photo) => (photo.display_time || photo.created).slice(0, 7);

// Where a photo stands: newest first by its date, the same date by its id, as the server orders.
export const placeOf = (photo: Photo) => `${photo.display_time || photo.created} ${photo.id}`;

// Calendar fields are already local. Formatting in UTC keeps them there even across DST gaps.
function format(value: string, options: Intl.DateTimeFormatOptions) {
  const time = new Date(value + "Z");
  return Number.isNaN(time.getTime()) ? "" : time.toLocaleString(uiLanguage(), {...options, timeZone:"UTC"});
}

export const monthTitle = (month: string) => format(month + "-01T00:00:00", {year:"numeric", month:"long"});

export function captureTitle(value: string, dateOnly: boolean) {
  const clock = value.slice(0,10).replaceAll(":", "-") + "T" + value.slice(11);
  const day = format(clock, {year:"numeric", month:"long", day:"numeric"});
  // An old reader's text without a readable clock stays as it stands rather than showing nothing.
  return !day ? value : dateOnly ? day : day + ", " + format(clock, {hour:"2-digit", minute:"2-digit"});
}
