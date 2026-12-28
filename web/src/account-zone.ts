// The server learns the browser's zone on the first visit. A later choice belongs to the account.
let zone: string | undefined;
export function setAccountZone(value?: string) { zone = value; }
export function accountZone() {
  return zone || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}
export function accountDate() {
  // The date input needs a Gregorian ISO value even in regions that order the fields differently.
  const parts = new Intl.DateTimeFormat("en", {
    timeZone: accountZone(), year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date());
  return ["year", "month", "day"].map(field => parts.find(p => p.type === field)?.value).join("-");
}
