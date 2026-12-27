/** Owner tokens live only in the URL fragment and in the current page's memory. */
export function setupToken(hash: string): string {
  const values = new URLSearchParams(hash.replace(/^#/, "")).getAll("setup");
  return values.length === 1 && /^[a-f0-9]{64}$/.test(values[0]) ? values[0] : "";
}
/** The code of a password link (`lumen password-link`), from the URL fragment only. */
export function recoveryCode(hash: string): string {
  const values = new URLSearchParams(hash.replace(/^#/, "")).getAll("recover");
  return values.length === 1 && /^[0-9A-F]{24}$/.test(values[0]) ? values[0] : "";
}
