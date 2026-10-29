type Key=Pick<KeyboardEvent,'key'|'ctrlKey'|'metaKey'|'altKey'|'shiftKey'|'repeat'|'isComposing'|'defaultPrevented'>;
const keys={j:'next',k:'previous',r:'reply',a:'reply_all',f:'forward',e:'archive',s:'star',Delete:'trash',Escape:'back','/':'search','?':'help'} as const;
export function inboxShortcut(event:Key,editing:boolean){
 if(editing||event.defaultPrevented||event.ctrlKey||event.metaKey||event.altKey||event.repeat||event.isComposing||(event.shiftKey&&event.key!=='?'))return null;
 return keys[event.key as keyof typeof keys]||null;
}
export function adjacentMessage<T extends {reference_id:string}>(rows:T[],identity:string,direction:number){
 const index=rows.findIndex(row=>row.reference_id===identity);
 return rows[index<0?(direction>0?0:rows.length-1):index+direction]||null;
}
