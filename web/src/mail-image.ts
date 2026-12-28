import { accountFetch } from "./account-request.ts";
import {Node,mergeAttributes} from '@tiptap/core';
import {tr} from './i18n';

const cid=/^cid:([0-9a-f-]{36})@lumen\.invalid$/;
export function mailImage(draft:string,offline=false){return Node.create({
 name:'mailImage',group:'inline',inline:true,atom:true,draggable:true,
 addAttributes(){return {src:{default:null},alt:{default:'Bild'}};},
 parseHTML(){return [{tag:'img[src]',getAttrs:node=>cid.test((node as HTMLElement).getAttribute('src')||'')?null:false}];},
 renderHTML({HTMLAttributes}){return ['img',mergeAttributes(HTMLAttributes)];},
 renderText({node}){return '['+tr('Bild')+': '+node.attrs.alt+']';},
 addNodeView(){return ({node})=>{const image=document.createElement('img'),id=cid.exec(node.attrs.src)?.[1],request=new AbortController();let object:string|null=null;image.alt=node.attrs.alt;
  if(offline)image.alt+=tr(' · offline ohne Bildvorschau');
  if(id&&!offline)void accountFetch('/api/inbox/drafts/'+draft+'/attachments/'+id+'?preview=true',{signal:request.signal}).then(async response=>{if(!response.ok)throw Error();const blob=await response.blob();if(!blob.type.startsWith('image/')||blob.size>10*1024**2)throw Error();if(!request.signal.aborted){object=URL.createObjectURL(blob);image.src=object;}}).catch(()=>{if(!request.signal.aborted)image.alt=node.attrs.alt+tr(' · Vorschau nicht verfügbar');});
  return {dom:image,destroy(){request.abort();if(object)URL.revokeObjectURL(object);}};};},
});}
