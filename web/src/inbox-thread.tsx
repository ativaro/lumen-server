import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react';
import {api} from './api';
import {tr,locale} from './i18n';
import {InboxMailBody} from './inbox-mail-body';
import {PhotoThumbnailCache} from './photo-thumbnail-cache';
import type {InboxMessageCache} from './inbox-cache';
import type {InboxMessage} from './inbox-mail';

type Entry=InboxMessage&{draft_id?:string;state?:string};
function Contribution({entry,choose,disabled,showImages,cache,mailCache,folderName}:{folderName:(id:string)=>string;entry:Entry;choose:(item:InboxMessage)=>void;disabled:boolean;showImages:boolean;cache:PhotoThumbnailCache;mailCache:InboxMessageCache}){
 const date=new Date(entry.sent);
 const dateLabel=Number.isNaN(date.getTime())?entry.sent:date.toLocaleString(locale(),{dateStyle:'medium',timeStyle:'short'});
 const [body,setBody]=useState<InboxMessage|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 async function read(){if(body||busy)return;setBusy(true);setError('');try{
  const cached=mailCache.read(entry.reference_id);
  const value=entry.draft_id?await api('/inbox/drafts/'+entry.draft_id):cached?{...cached,...await api('/inbox/messages/'+entry.reference_id+'/reference')}:await mailCache.provider(()=>api('/inbox/messages/'+entry.reference_id));
  if(!entry.draft_id)mailCache.put(value);
  setBody(entry.draft_id?{...entry,body:value.body,body_html:value.body_html,attachments:value.attachments}:value);
 }catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 return <details className="li-contribution" onToggle={e=>{if(e.currentTarget.open)void read();}}><summary><span>{entry.sender?.replace(/\s*<[^>]+>\s*$/,'')||tr('Nachricht')}<small>{dateLabel} · {entry.draft_id?tr(entry.state==='accepted'?'Vom Mailserver angenommen':'Versand unklar – im Postfach prüfen'):folderName(entry.folder)}</small></span></summary>
  {busy&&<p role="status">{tr('Nachricht wird geladen …')}</p>}{error&&<p role="alert">{error}<button onClick={()=>void read()}>{tr('Erneut versuchen')}</button></p>}
  {body&&<><p className="muted">{tr('An')}: {entry.to}</p><InboxMailBody html={body.body_html} text={body.body} images={body.external_images||[]} message={entry.reference_id} showImages={showImages} cache={cache} collapseQuotes/>
   {entry.draft_id?body.attachments?.map(file=><a className="button" key={file.id} href={'/api/inbox/drafts/'+entry.draft_id+'/attachments/'+file.id} download>{file.name}</a>):<button disabled={disabled} onClick={()=>choose(body)}>{tr('Mit dieser Nachricht arbeiten')}</button>}</>}
 </details>;
}
export function InboxThread({anchor,choose,disabled,showImages,cache,children,mailCache,generation,blocked,folderName}:{folderName:(id:string)=>string;anchor:InboxMessage;choose:(item:InboxMessage)=>void;disabled:boolean;showImages:boolean;cache:PhotoThumbnailCache;children:ReactNode;mailCache:InboxMessageCache;generation:number;blocked:boolean}){
 const current=useRef<HTMLDivElement>(null),restore=useRef<{parent:Element;top:number}|null>(null);
 const [items,setItems]=useState<Entry[]>([]),[error,setError]=useState(''),[limited,setLimited]=useState(false),[hidden,setHidden]=useState(0),[complete,setComplete]=useState(false);
 useEffect(()=>{if(blocked)return;const c=new AbortController();void api<{items:Entry[];truncated:boolean;coverage:string;hidden?:number}>('/inbox/messages/'+anchor.reference_id+'/thread',undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted){if(current.current){let parent:Element|null=current.current.parentElement;while(parent&&!(parent.scrollHeight>parent.clientHeight&&/auto|scroll/.test(getComputedStyle(parent).overflowY)))parent=parent.parentElement;restore.current={parent:parent||document.scrollingElement!,top:current.current.getBoundingClientRect().top};}setItems(value.items);setLimited(value.truncated);setHidden(value.hidden||0);setComplete(value.coverage==='complete');}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[anchor.reference_id,generation,blocked]);
 useLayoutEffect(()=>{if(restore.current&&current.current){restore.current.parent.scrollTop+=current.current.getBoundingClientRect().top-restore.current.top;restore.current=null;}},[items]);
 const timeline=!blocked&&items.some(item=>item.reference_id===anchor.reference_id)?items:[anchor];
 return <section className="li-conversation" aria-label={tr('Gesprächsverlauf')}>
  {!blocked&&items.length>1&&<p className="muted">{items.length} {tr(complete?'Nachrichten im Verlauf':'Nachrichten im bekannten Verlauf')}</p>}
  {!blocked&&hidden>0&&<p className="muted">{tr('Mindestens')} {hidden} {tr('ausgeblendet. Google gibt sie nicht heraus; in Gmail siehst du sie.')}</p>}
  {!blocked&&limited&&<p role="status">{tr('Der Verlauf ist auf 100 Beiträge begrenzt.')}</p>}{error&&<p role="alert">{tr('Verlauf konnte nicht geladen werden.') } {error}</p>}
  {timeline.map(item=>item.reference_id===anchor.reference_id?<div ref={current} className="li-contribution-current" key={item.reference_id}>{children}</div>:<Contribution folderName={folderName} mailCache={mailCache} key={item.reference_id} entry={item} choose={choose} disabled={disabled} showImages={showImages} cache={cache}/>)}
 </section>;
}
