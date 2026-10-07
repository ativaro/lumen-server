export type ViewFile = {
  purpose?: string; id: string; name: string; mime: string; size: number; version: number; workspace_id?: string };
export type ViewKind = "pdf" | "image" | "markdown" | "text" | "audio" | "video" | "download";
export function viewKind(file: Pick<ViewFile, "name" | "mime">): ViewKind {
  if (file.mime === "application/pdf") return "pdf";
  if (/^image\/(png|jpeg|webp|gif)$/.test(file.mime)) return "image";
  if (/^audio\/(mpeg|wav|x-wav|ogg|webm|mp4|flac)$/.test(file.mime)) return "audio";
  if (/^video\/(mp4|webm|ogg)$/.test(file.mime)) return "video";
  if (file.mime === "text/markdown" || /\.(md|markdown)$/i.test(file.name)) return "markdown";
  // HTML/SVG/source files are escaped text, never executable browser documents.
  if (file.mime.startsWith("text/") || ["application/json", "application/xml", "image/svg+xml"].includes(file.mime) || /\.(txt|log|csv|json|yaml|yml|toml|ini|xml|svg)$/i.test(file.name)) return "text";
  return "download";
}
export const TEXT_LIMIT = 2 * 1024 * 1024;
