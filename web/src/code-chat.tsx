import {useEffect,useRef,useState,type ReactNode} from 'react';
import {ArrowDown,Check,Code2,Copy,MessageCircle,Terminal} from 'lucide-react';
import {Shortened,WakeStatus} from './conversations';
import {Answer} from './answer';
import {LumenHalo} from './lumen-halo';
import {locale,tr} from './i18n';
import {states} from './api';

type Part={id:string;type:string;synthetic?:boolean;text?:string;filename?:string;tool?:string;label?:string;state?:{status:string;title?:string;input:unknown;output?:string;error?:unknown;metadata?:Record<string,unknown>}};
export type CodeMessage={info:{id:string;role:string;woken?:boolean;lost?:boolean;parentID?:string;time:{created:number;completed?:number};error?:{name:string;data?:{message:string}}};parts:Part[]};
export type SentMessage={text:string;after:string;created:number};
export type AskedTurn={id:string;state:string;prompt:string;created:string;woken?:boolean;error?:string|null};

/** A run that ended without an answer the engine kept (a refused key, an interruption) has no messages: its question
 *  is shown from the list of turns (newest first), where it was asked, with the reason. „cancelled“ stays out, a
 *  contribution she took back has the same state. `older`: earlier messages are not loaded yet. */
export function withLost(messages:CodeMessage[],turns:AskedTurn[],older:boolean):CodeMessage[]{
 const list=[...messages];
 // Where the next newer question stands: an older one goes before it.
 let before=list.length;
 for(const turn of turns){
  const id='msg_'+turn.id.replaceAll('-',''),found=list.findIndex(m=>m.info.id===id);
  // A loaded page can begin in the middle of a turn: its answer then tells where it stands.
  const at=found>=0?found:list.findIndex(m=>m.info.parentID===id);
  if(at>=0)before=at;
  if(turn.state!=='failed'&&turn.state!=='interrupted'||list.some(m=>m.info.parentID===id&&m.info.error))continue;
  // Before everything loaded: it comes with „Frühere Nachrichten laden“.
  if(found<0&&older&&!before)continue;
  const time={created:Date.parse(turn.created)};
  const reason:CodeMessage={info:{id:id+'-lost',role:'assistant',parentID:id,lost:true,time,error:{name:'',data:{message:turn.error||states[turn.state]}}},parts:[]};
  if(found<0)list.splice(before,0,{info:{id,role:'user',woken:turn.woken,time},parts:[{id:id+'-asked',type:'text',text:turn.prompt}]},reason);
  else list.splice(list.reduce((last,m,i)=>m.info.parentID===id?i:last,found)+1,0,reason);
 }
 return list;
}

function Time({created}:{created:number}){
 const date=new Date(created);
 return Number.isNaN(date.getTime())?null:<time dateTime={date.toISOString()} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(),{hour:'2-digit',minute:'2-digit'})}</time>;
}

function toolContext(part:Part){
 const input=part.state?.input;
 const path=input&&typeof input==='object'?((input as Record<string,unknown>).filePath||(input as Record<string,unknown>).path):null;
 return typeof path==='string'?path:part.state?.title||'';
}
function toolErrorText(error:unknown):string{
 const fallback=tr('Werkzeug fehlgeschlagen.');
 const message=error&&typeof error==='object'&&'message' in error?error.message:error;
 // The engine can wrap a tool's JSON error in a message. Read at most one envelope.
 if(typeof message!=='string')return fallback;
 let text:unknown=message;
 if(message.trimStart().startsWith('{')){
  try{text=JSON.parse(message)?.error;}
  catch{return fallback;}
 }
 if(typeof text!=='string'||!text.trim()||/^[{\["]/.test(text.trimStart()))return fallback;
 return text;
}

function WorkSteps({parts,active,status}:{parts:Part[];active:boolean;status:string}){
 const current=active?[...parts].reverse().find(part=>['pending','running'].includes(part.state?.status||'')):undefined;
 const failed=parts.filter(part=>part.state?.status==='error').length;
 const label=(part:Part)=>tr(!active&&['pending','running'].includes(part.state?.status||'')?'Nicht abgeschlossen':({pending:'Wartet',running:'Läuft',completed:'Erledigt',error:'Fehlgeschlagen'} as Record<string,string>)[part.state?.status||'']||part.state?.status||'');
 return <details className="cs-steps"><summary><Terminal size={14} aria-hidden="true"/>{tr('Arbeitsschritte')} · {parts.length}<span className="cs-step-current" role={active?'status':undefined}>{active?(current?tr(current.label||'Serverwerkzeug')+' · '+toolContext(current).split('/').at(-1):status):''}{failed>0&&<> · {tr('Fehlgeschlagen')}: {failed}</>}</span></summary>
  <ol>{parts.map(part=><li key={part.id}><details><summary><span>{tr(part.label||'Serverwerkzeug')}</span><span className="cs-step-target" title={toolContext(part)}>{toolContext(part).split('/').at(-1)}</span><small>{label(part)}</small></summary>{toolContext(part)&&<p className="cs-note">{toolContext(part)}</p>}<details><summary>{tr('Technische Details')}</summary><pre className="cs-code">{JSON.stringify(part.state?.input,null,2)}</pre></details>{part.state?.output&&<pre className="cs-code">{part.state.output}</pre>}{(part.state?.status==='error'||part.state?.error!=null)&&<p role="alert" className="error">{toolErrorText(part.state?.error)}</p>}</details></li>)}</ol>
 </details>;
}

export function CodeChat({messages,sent,working,waiting,children,state,connection,error,approval=false,queued=0,followup,shortened}:{messages:CodeMessage[];sent:SentMessage|null;working:boolean;waiting:boolean;children:ReactNode;state?:string;connection?:string;error?:string|null;approval?:boolean;queued?:number;followup?:(text:string)=>void;shortened?:Set<string>}){
 const view=useRef<HTMLDivElement>(null),content=useRef<HTMLDivElement>(null),following=useRef(true);
 const [below,setBelow]=useState(false),[copied,setCopied]=useState(''),[copyError,setCopyError]=useState(''),[selection,setSelection]=useState<{id:string;text:string}|null>(null);
 function rememberSelection(node:HTMLElement){const selected=window.getSelection();if(selected&&!selected.isCollapsed&&node.contains(selected.anchorNode)&&node.contains(selected.focusNode))setSelection({id:node.dataset.message||'',text:selected.toString()});}

 const lastUser=messages.filter(m=>m.info.role==='user').at(-1);
 const pending=sent&&(!lastUser||lastUser.info.id===sent.after)?sent:null;
 const groups:CodeMessage[][]=[];
 for(const message of messages){
  const group=groups.at(-1),previous=group?.at(-1);
  if(message.info.role==='assistant'&&previous?.info.role==='assistant'&&message.info.parentID===previous.info.parentID)group!.push(message);
  else groups.push([message]);
 }
 function measure(){const node=view.current;setBelow(!!node&&node.scrollHeight-node.scrollTop-node.clientHeight>32);}
 function latest(){following.current=true;const node=view.current;if(node)node.scrollTop=node.scrollHeight;measure();}
 useEffect(()=>{if(pending?.created||following.current)latest();},[lastUser?.info.id,pending?.created]);
 useEffect(()=>{
  const node=view.current,body=content.current;if(!node||!body)return;
  const resize=()=>{if(following.current)node.scrollTop=node.scrollHeight;measure();};
  const observer=new ResizeObserver(resize);observer.observe(body);observer.observe(node);resize();
  return()=>observer.disconnect();
 },[]);
 const runStatus=connection||(waiting?tr(approval?'Wartet auf deine Erlaubnis':'Wartet auf deine Antwort'):tr(state&&state!=='running'?states[state]||state:working?'OpenCode arbeitet …':'Bereit'));
 return <div className="cs-transcript">
  <div className="cs-messages" ref={view} tabIndex={0} role="log" aria-live="off" aria-label={tr('Entwicklungsgespräch')} onScroll={()=>{const node=view.current;if(node)following.current=node.scrollHeight-node.scrollTop-node.clientHeight<=32;measure();}} onWheel={e=>{if(e.deltaY<0)following.current=false;}} onTouchStart={()=>{following.current=false;}} onPointerDown={e=>{if((e.target as HTMLElement).closest('summary,.cs-turn'))following.current=false;}} onKeyDown={e=>{if(['ArrowUp','PageUp','Home'].includes(e.key))following.current=false;}}>
   <div ref={content}>
    {groups.map((group,index)=>{
     const first=group[0],user=first.info.role==='user',parts=group.flatMap(m=>m.parts.filter(p=>!p.synthetic)),text=parts.filter(p=>p.type==='text').map(p=>p.text||'').join('\n\n');
     if(user&&first.info.woken)return <article key={first.info.id} data-message={first.info.id} className="cs-turn"><WakeStatus created={first.info.time.created}/></article>;
     const current=!first.info.lost&&!pending&&index===groups.length-1,active=working&&current,blocks:Part[][]=[];
     for(const part of parts){
      // Reasoning is not public commentary. Keep text and tools in their original order.
      if(part.type!=='tool'&&(part.type!=='text'||!part.text?.trim()))continue;
      const previous=blocks.at(-1);
      if(previous?.[0].type===part.type)previous.push(part);else blocks.push([part]);
     }
     return <article key={first.info.id} data-message={first.info.id} onMouseUp={e=>{if(!(e.target as HTMLElement).closest('button'))rememberSelection(e.currentTarget);}} onKeyUp={e=>rememberSelection(e.currentTarget)} className={user?'cs-turn cs-turn-user':'cs-turn cs-turn-assistant'}>
      {user?<><div className="cs-question">{text}{parts.filter(p=>p.type==='file').map(p=><small key={p.id}>{p.filename||tr('Datei')}</small>)}</div><Time created={first.info.time.created}/></>:<>
       <div className="cs-speaker"><LumenHalo size={20} active={working&&!waiting&&!connection&&state!=='queued'&&current}/><strong>OpenCode</strong><Time created={first.info.time.created}/></div>
       {blocks.map((block,i)=>block[0].type==='tool'?<WorkSteps key={block[0].id} parts={block} active={active&&i===blocks.length-1} status={runStatus}/>:<Answer key={block[0].id} text={block.map(part=>part.text).join('\n\n')}/>)}
       {active&&!blocks.length&&<p className="cs-note" role="status">{runStatus}</p>}
       {!active&&blocks.at(-1)?.[0].type!=='text'&&parts.some(part=>part.type==='tool'||part.type==='reasoning')&&!group.some(message=>message.info.error)&&<p className="cs-no-answer">{tr('Keine abschließende Antwort vorhanden. Bisherige Dateiänderungen bleiben im Projekt sichtbar.')}</p>}
       {group.map(m=>m.info.error&&<p key={m.info.id} role="alert" className="error">{tr(m.info.error.data?.message||m.info.error.name)}</p>)}
       {shortened?.has(first.info.parentID||'')&&<Shortened task={{state:'completed',engine_trace:{shortened:true}}}/>}
      </>}
      {text&&<div className="cs-message-actions"><button type="button" aria-label={tr(copied===first.info.id?'Kopiert':'Nachricht kopieren')} onClick={async()=>{try{await navigator.clipboard.writeText(text);setCopied(first.info.id);setCopyError('');}catch{setCopyError(tr('Kopieren nicht verfügbar. Bitte den Text markieren und kopieren.'));}}}>{copied===first.info.id?<Check size={14}/>:<Copy size={14}/>}</button>{followup&&selection?.id===first.info.id&&<button type="button" onClick={()=>{followup(selection.text);setSelection(null);}}><MessageCircle size={14}/>{tr('Auswahl im Gespräch verwenden')}</button>}</div>}
     </article>;
    })}
    {pending&&<article className="cs-turn cs-turn-user"><div className="cs-question">{pending.text}</div><Time created={pending.created}/></article>}
    {!messages.length&&!pending&&<div className="cs-welcome"><Code2 size={28}/><h2>{tr('Was möchtest du bauen?')}</h2><p>{tr('Beschreibe deine Idee. OpenCode erstellt und bearbeitet die Projektdateien. Für Builds und Tests wählst du ein eigenes Ausführungsziel.')}</p></div>}
    {children}
   </div>
  </div>
  <div className="cs-run-status" role="status">{copyError&&<span>{copyError}</span>}<span>{runStatus}{queued?' · '+queued+' '+tr('vorgemerkt'):''}</span>{error&&error!==messages.at(-1)?.info.error?.data?.message&&<span>{tr(error)}</span>}</div>
  {below&&<button className="cs-latest" onClick={latest}><ArrowDown size={16}/>{tr('Zur neuesten Nachricht')}</button>}
 </div>;
}
