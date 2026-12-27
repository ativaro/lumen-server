// Files that come from the device into a chat: chosen, pasted or dragged in, one or several. They wait below the input
// until sent, and each then goes as a message of its own.
import type { Waiting } from "./chat";

/** The time of day as part of a file name, so that two sendings never collide in the Drive. */
export const moment = (at = new Date()) => at.toLocaleString("sv-SE").replaceAll(":", ".");

/** What one message holds (`rust/src/chat.rs`, `TEXT`); beyond it words go with it as a text file. */
export const MESSAGE = 8000;
export const textFile = (words: string) => new File([words], `Text ${moment()}.txt`, { type: "text/plain" });
/** The words of a paste or a drop that do not fit into this field any more, else nothing: the browser would cut them
 *  without a word. */
export function overflow(field: HTMLTextAreaElement | HTMLInputElement, data: DataTransfer) {
  const words = data.getData("text/plain").replace(/\r\n?/g, "\n");
  return field.value.length - (field.selectionEnd! - field.selectionStart!) + words.length > field.maxLength ? words : "";
}

/** What waits, one by one. */
export const each = (waiting: Waiting): Waiting[] => [{ ...waiting, more: undefined }, ...(waiting.more ?? []).map(file => ({ file }))];
/** All of these as what waits, or nothing. */
export const together = ([first, ...rest]: Waiting[]): Waiting | null => first ? { ...first, more: rest.map(row => row.file) } : null;
/** What waits already, and these files after it. */
export const added = (waiting: Waiting | null | undefined, files: File[]) => together([...waiting ? each(waiting) : [], ...files.map(file => ({ file }))]);

/** The files of a paste: a screenshot, a copied picture, copied files. Words copied out of a document or a page stay
 *  words, also where the program laid a picture of them beside them. */
export function pasted(data: DataTransfer, picture: string): File[] {
  if (data.types.includes("text/plain") && data.types.includes("text/html")) return [];
  // Every picture from the clipboard is called "image.png": in the Drive it gets a name that says when it came.
  return Array.from(data.files, (file, at) => /^image\.\w+$/.test(file.name)
    ? new File([file], `${picture} ${moment()}${at ? ` ${at + 1}` : ""}${file.name.slice(5)}`, { type: file.type }) : file);
}

/** The files of a drop. A folder is no file and stays out. */
export const dropped = (data: DataTransfer): File[] => Array.from(data.items).flatMap(item => {
  const file = item.kind === "file" && !item.webkitGetAsEntry?.()?.isDirectory ? item.getAsFile() : null;
  return file ? [file] : [];
});
