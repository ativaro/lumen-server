import {type Attachment} from './context-picker';
import {RECORD_TEXT} from './audio-transcript';

export type AudioImport = {mode:'meeting'|'radio';text:string;attachments:Attachment[];recording?:string};
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
export function audioImport(value:unknown):AudioImport|null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const row=value as Record<string,unknown>;
  if (Object.keys(row).some(key=>!['mode','text','attachments','recording'].includes(key)) ||
      typeof row.mode!=='string' || !['meeting','radio'].includes(row.mode) || typeof row.text!=='string' || row.text.length>RECORD_TEXT ||
      !Array.isArray(row.attachments) || row.attachments.length>20 ||
      row.recording!==undefined && (typeof row.recording!=='string' || !uuid.test(row.recording))) return null;
  const ids=new Set<string>();
  for (const item of row.attachments) {
    if (!item || typeof item!=='object' || Array.isArray(item) ||
        Object.keys(item).sort().join(',')!=='id,kind,mode,revision,title' ||
        typeof item.id!=='string' || !uuid.test(item.id) || !['note','file','conversation'].includes(item.kind) ||
        !Number.isSafeInteger(item.revision) || item.revision<1 || !['reference','copy'].includes(item.mode) ||
        typeof item.title!=='string' || item.title.length>200 || ids.has(item.kind+':'+item.id)) return null;
    ids.add(item.kind+':'+item.id);
  }
  // The host sends a draft, never authority; the existing producer checks every source.
  return structuredClone(row) as AudioImport;
}

declare global {
  interface Window {
    __lumenImportAudio?:(value:unknown)=>Promise<boolean>;
    __lumenAudioMode?:(mode:unknown)=>boolean;
  }
}
