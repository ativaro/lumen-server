/** Owner tokens live only in the URL fragment and in the current page's memory. */
export function setupToken(hash: string): string {
  const values = new URLSearchParams(hash.replace(/^#/, "")).getAll("setup");
  return values.length === 1 && /^[a-f0-9]{64}$/.test(values[0]) ? values[0] : "";
}
