import {useEffect,useId,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {recipientSegment,completeRecipient} from './mail-address';
type Suggestion={name:string;email:string;source:'contact'|'mail'};
export function InboxRecipient({value,change,label,disabled}:{value:string;change:(value:string)=>void;label:string;disabled:boolean}){
  const input=useRef<HTMLInputElement>(null),id=useId(),[caret,setCaret]=useState(value.length),[open,setOpen]=useState(false);
  const [rows,setRows]=useState<Suggestion[]>([]),[active,setActive]=useState(0),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const query=recipientSegment(value,caret).query;
  useEffect(()=>{
    if(!open||disabled)return;
    const c=new AbortController();setRows([]);setActive(0);setBusy(true);setError('');
    const timer=setTimeout(()=>void api<Suggestion[]>('/inbox/recipients?query='+encodeURIComponent(query),undefined,undefined,c.signal)
      .then(items=>{if(!c.signal.aborted)setRows(items);}).catch(()=>{if(!c.signal.aborted)setError(tr('Adressvorschläge sind gerade nicht verfügbar. Du kannst die Adresse direkt eingeben.'));})
      .finally(()=>{if(!c.signal.aborted)setBusy(false);}),180);
    return()=>{clearTimeout(timer);c.abort();};
  },[open,query,disabled]);
  function choose(row:Suggestion){const next=completeRecipient(value,caret,row);change(next.value);setCaret(next.caret);setOpen(false);requestAnimationFrame(()=>{input.current?.focus({preventScroll:true});input.current?.setSelectionRange(next.caret,next.caret);});}
  const visible=open&&!disabled&&(busy||!!rows.length||!!error),list=id+'-list';
  return <div className="li-recipient-field"><input ref={input} role="combobox" aria-autocomplete="list" aria-expanded={visible} aria-controls={list} aria-activedescendant={visible&&rows[active]?id+'-'+active:undefined}
    autoComplete="off" aria-label={label} placeholder={tr('Name oder E-Mail')} maxLength={25500} value={value} disabled={disabled}
    onFocus={e=>{setCaret(e.currentTarget.selectionStart??value.length);setOpen(true);}} onBlur={()=>setOpen(false)} onSelect={e=>setCaret(e.currentTarget.selectionStart??value.length)}
    onChange={e=>{change(e.target.value);setCaret(e.target.selectionStart??e.target.value.length);setOpen(true);}}
    onKeyDown={e=>{if(e.key==='Escape'){setOpen(false);return;}if(!visible||!rows.length)return;if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();setActive(old=>(old+(e.key==='ArrowDown'?1:rows.length-1))%rows.length);}if(e.key==='Enter'){e.preventDefault();choose(rows[active]);}}}/>
    {visible&&<div className="li-recipient-popup">{busy&&<p role="status">{tr('Adressen werden gesucht …')}</p>}{error&&<p role="status">{error}</p>}<ul id={list} role="listbox" aria-label={tr('Adressvorschläge')}>
      {rows.map((row,index)=><li id={id+'-'+index} role="option" aria-selected={active===index} key={row.email} onMouseDown={e=>e.preventDefault()} onMouseMove={()=>setActive(index)} onClick={()=>choose(row)}><span><strong>{row.name||row.email}</strong><small>{row.email}</small></span><small>{tr(row.source==='contact'?'Kontakt':'Bisheriger Absender')}</small></li>)}
    </ul></div>}
  </div>;
}
