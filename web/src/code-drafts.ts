import type {Attachment} from './context-picker';
import type {GitDraft} from './code-git';

export type CodeDraft={input:string;model?:string;mode:'build'|'plan';materials:Attachment[];materialDirty:boolean;target:string;files?:Record<string,{text:string;etag:string|null}>;unsaved?:Record<string,string>;session?:string;answers?:Record<string,string[][]>;customAnswers?:Record<string,string[]>;intent?:{signature:string;key:string};git?:GitDraft};
const prefix=(user:string)=>'lumen:code-draft:'+encodeURIComponent(user)+':';
const key=(user:string,entry:string)=>prefix(user)+encodeURIComponent(entry);
declare global {interface Window {lumenTransientCodeDrafts?:boolean}}
// The native host supplies an account-scoped, nonpersistent WebKit data store.
const storage=()=>typeof window!=='undefined'&&window.lumenTransientCodeDrafts?localStorage:sessionStorage;

export function readCodeDraft(user:string,entry:string):CodeDraft|undefined {
  try {
    const saved=JSON.parse(storage().getItem(key(user,entry))||'null');
    if(saved?.version!==1)return;
    const d=saved.draft;
    if(!d||typeof d.input!=='string'||!['plan','build'].includes(d.mode)||!Array.isArray(d.materials))return;
    if(d.materials.some((m:Attachment)=>!m||typeof m.id!=='string'||typeof m.title!=='string'||!['note','file','conversation'].includes(m.kind)||!['copy','reference'].includes(m.mode)||!Number.isInteger(m.revision)||m.revision<1))return;
    if(d.model!==undefined&&typeof d.model!=='string')return;
    if(d.session!==undefined&&typeof d.session!=='string')return;
    if(d.files&&Object.values(d.files).some((v:any)=>!v||typeof v.text!=='string'||v.etag!==null&&typeof v.etag!=='string'))return;
    if(d.unsaved&&Object.values(d.unsaved).some(v=>typeof v!=='string'))return;
    if(d.answers&&Object.values(d.answers).some(v=>!Array.isArray(v)||v.some(r=>!Array.isArray(r)||r.some(s=>typeof s!=='string'))))return;
    if(d.customAnswers&&Object.values(d.customAnswers).some(v=>!Array.isArray(v)||v.some(s=>typeof s!=='string')))return;
    if(d.intent&&(typeof d.intent.signature!=='string'||typeof d.intent.key!=='string'))return;
    if(d.git&&(typeof d.git.branch!=='string'||typeof d.git.base!=='string'))return;
    if(d.git&&['message','remote','prTitle','prBody','provider'].some(k=>d.git[k]!==undefined&&typeof d.git[k]!=='string'))return;
    return d;
  } catch {return;}
}

export function saveCodeDraft(user:string,entry:string,draft:CodeDraft):boolean {
  try {storage().setItem(key(user,entry),JSON.stringify({version:1,draft}));return true;}
  catch {return false;}
}

export function clearCodeDrafts(user:string) {
  try {
    const current=storage();for(const name of Object.keys(current))if(name.startsWith(prefix(user)))current.removeItem(name);
  } catch { /* Unavailable storage contains no accessible drafts. */ }
}
