/** A deep link selects a reported snapshot; it never grants access or starts a restore. */
export function backupEntry(search: string): { device: string; snapshot: string; preview: boolean } | null {
  const query = new URLSearchParams(search), device = query.get("source"), snapshot = query.get("snapshot");
  if (query.getAll("source").length !== 1 || query.getAll("snapshot").length !== 1 || query.getAll("restore_preview").length > 1) return null;
  if (!device || !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(device) || !snapshot || !/^[a-f0-9]{64}$/.test(snapshot)) return null;
  return { device: device.toLowerCase(), snapshot, preview: query.get("restore_preview") === "1" };
}
