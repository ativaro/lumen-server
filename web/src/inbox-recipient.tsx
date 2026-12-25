import {useEffect,useId,useRef,useState} from 'react';
import {X} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {recipientSegment,completeRecipient,recipientParts,recipientEmail,completeGroup} from './mail-address';
type Suggestion={name:string;email:string;source:'contact'|'mail'|'group'|'google';emails?:string[]};
type Live={items:Suggestion[];sign_in?:string};
// Searches are not free at Google: one is under way at a time, and a text typed over while waiting is never sent.
let last:Promise<unknown>=Promise.resolve();
function askConnection(query:string,signal:AbortSignal):Promise<Live|null>{
  const next=last.then(()=>signal.aborted?null:api<Live>('/inbox/recipients/connected?query='+encodeURIComponent(query)));
  last=next.catch(()=>null);
  return next;
}
export function InboxRecipient({value,change,label,disabled,suggestions=true}:{value:string;change:(value:string)=>void;label:string;disabled:boolean;suggestions?:boolean}){
  const input=useRef<HTMLInputElement>(null),id=useId(),[caret,setCaret]=useState(value.length),[open,setOpen]=useState(false);
  const [rows,setRows]=useState<Suggestion[]>([]),[active,setActive]=useState(0),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [live,setLive]=useState<Live|null>(null),[problem,setProblem]=useState('');
  const tokens=recipientParts(value);
  const query=recipientSegment(value,Math.max(tokens.offset,caret)).query;
  useEffect(()=>{
    if(!open||disabled||!suggestions)return;
    const c=new AbortController();setRows([]);setActive(0);setBusy(true);setError('');setLive(null);setProblem('');
    const timer=setTimeout(()=>void api<Suggestion[]>('/inbox/recipients?query='+encodeURIComponent(query),undefined,undefined,c.signal)
      .then(items=>{if(!c.signal.aborted)setRows(items);}).catch(()=>{if(!c.signal.aborted)setError(tr('Adressvorschläge sind gerade nicht verfügbar. Du kannst die Adresse direkt eingeben.'));})
      .finally(()=>{if(!c.signal.aborted)setBusy(false);}),180);
    // The connection she chose for contacts: from three characters, once her typing pauses. Not for a finished address:
    // Enter takes the first row, and one the service matched loosely would replace what she typed.
    const later=query.trim().length<3||recipientEmail(query)?undefined:setTimeout(()=>void askConnection(query,c.signal)
      .then(found=>{if(found&&!c.signal.aborted)setLive(found);}).catch(e=>{if(!c.signal.aborted)setProblem((e as Error).message);}),400);
    return()=>{clearTimeout(timer);clearTimeout(later);c.abort();};
  },[open,query,disabled,suggestions]);
  // What the connection adds stands behind the rows already there, so that none moves under her hand.
  const known=new Set(rows.map(row=>row.email.toLowerCase()));
  const found=busy?[]:[...rows,...(live?.items||[]).filter(row=>!known.has(row.email.toLowerCase()))];
  function choose(row:Suggestion){const position=Math.max(tokens.offset,caret),next=row.source==='group'?completeGroup(value,position,row.emails||[]):completeRecipient(value,position,row);change(next.value);setCaret(next.caret);setOpen(false);requestAnimationFrame(()=>{input.current?.focus({preventScroll:true});input.current?.setSelectionRange(next.caret-recipientParts(next.value).offset,next.caret-recipientParts(next.value).offset);});}
  const visible=suggestions&&open&&!disabled&&(busy||!!found.length||!!error||!!live?.sign_in||!!problem),list=id+'-list';
  return <div className="li-recipient-field"><div className="li-recipient-chips">{tokens.parts.map(part=><span className="li-recipient-chip" title={part.email} key={part.start}><span>{part.text.replace(/\s*<[^>]+>$/,'').replace(/^"|"$/g,'')}</span><button type="button" disabled={disabled} aria-label={tr('Empfänger entfernen')+': '+part.email} onMouseDown={e=>e.preventDefault()} onClick={()=>change(value.slice(0,part.start)+value.slice(part.end))}><X size={13}/></button></span>)}<input ref={input} role="combobox" aria-autocomplete="list" aria-expanded={visible} aria-controls={list} aria-activedescendant={visible&&found[active]?id+'-'+active:undefined}
    autoComplete="off" aria-label={label} placeholder={tr('Name oder E-Mail')} maxLength={25500} value={tokens.tail} disabled={disabled}
    onFocus={e=>{setCaret(tokens.offset+(e.currentTarget.selectionStart??tokens.tail.length));setOpen(true);}} onBlur={()=>{setOpen(false);if(recipientEmail(tokens.tail))change(value+', ');}} onSelect={e=>setCaret(tokens.offset+(e.currentTarget.selectionStart??tokens.tail.length))}
    onChange={e=>{change(value.slice(0,tokens.offset)+e.target.value);setCaret(tokens.offset+(e.target.selectionStart??e.target.value.length));setOpen(true);}}
    onKeyDown={e=>{if((e.key==='Enter'||e.key==='Tab')&&recipientEmail(tokens.tail)&&(!visible||!found.length)){if(e.key==='Enter')e.preventDefault();change(value+', ');setOpen(false);return;}if(e.key==='Backspace'&&!tokens.tail&&tokens.parts.length){e.preventDefault();change(value.slice(0,tokens.parts.at(-1)!.start));return;}if(e.key==='Escape'){setOpen(false);return;}if(!visible||!found.length)return;if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();setActive(old=>(old+(e.key==='ArrowDown'?1:found.length-1))%found.length);}if(e.key==='Enter'){e.preventDefault();choose(found[active]);}}}/></div>
    {visible&&<div className="li-recipient-popup">{busy&&<p role="status">{tr('Adressen werden gesucht …')}</p>}{error&&<p role="status">{error}</p>}<ul id={list} role="listbox" aria-label={tr('Adressvorschläge')}>
      {found.map((row,index)=><li id={id+'-'+index} role="option" aria-selected={active===index} key={row.source+':'+(row.email||row.name)} onMouseDown={e=>e.preventDefault()} onMouseMove={()=>setActive(index)} onClick={()=>choose(row)}><span><strong>{row.name||row.email}</strong><small>{row.source==='group'?row.emails?.length+' '+tr('Adressen'):row.email}</small></span><small>{tr(row.source==='contact'?'Kontakt':row.source==='group'?'Gruppe':row.source==='google'?'Google-Kontakt':'Bisherige Korrespondenz')}</small></li>)}
    </ul>{live?.sign_in&&<p role="status">{tr('Deine Google-Kontakte brauchen eine neue Anmeldung')} · <a href={'/?app=settings&section=connections&connection='+live.sign_in} onMouseDown={e=>e.preventDefault()}>{tr('Neu anmelden')}</a></p>}{problem&&<p role="status">{problem}</p>}</div>}
  </div>;
}
