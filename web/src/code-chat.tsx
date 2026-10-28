import {useEffect,useRef,useState,type ReactNode} from 'react';
import {ArrowDown,Code2,Terminal} from 'lucide-react';
import {Answer} from './answer';
import {LumenHalo} from './lumen-halo';
import {locale,tr} from './i18n';
import {states} from './api';

type Part={id:string;type:string;synthetic?:boolean;text?:string;filename?:string;tool?:string;state?:{status:string;input:unknown;output?:string;error?:string;metadata?:Record<string,unknown>}};
export type CodeMessage={info:{id:string;role:string;parentID?:string;time:{created:number;completed?:number};error?:{name:string;data?:{message:string}}};parts:Part[]};
export type SentMessage={text:string;after:string;created:number};

function Time({created}:{created:number}){
 const date=new Date(created);
 return Number.isNaN(date.getTime())?null:<time dateTime={date.toISOString()} title={date.toLocaleString(locale())}>{date.toLocaleTimeString(locale(),{hour:'2-digit',minute:'2-digit'})}</time>;
}

export function CodeChat({messages,sent,working,waiting,children,state,connection,error,approval=false,queued=0}:{messages:CodeMessage[];sent:SentMessage|null;working:boolean;waiting:boolean;children:ReactNode;state?:string;connection?:string;error?:string|null;approval?:boolean;queued?:number}){
 const view=useRef<HTMLDivElement>(null),content=useRef<HTMLDivElement>(null),following=useRef(true);
 const [below,setBelow]=useState(false);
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
 const runStatus=connection||(waiting?tr(approval?'Wartet auf deine Freigabe':'Wartet auf deine Antwort'):tr(working?'OpenCode arbeitet …':states[state||'']||'Bereit'));
 return <div className="cs-transcript">
  <div className="cs-messages" ref={view} tabIndex={0} role="log" aria-live="off" aria-label={tr('Entwicklungsgespräch')} onScroll={()=>{const node=view.current;if(node)following.current=node.scrollHeight-node.scrollTop-node.clientHeight<=32;measure();}} onWheel={e=>{if(e.deltaY<0)following.current=false;}} onTouchStart={()=>{following.current=false;}} onPointerDown={e=>{if((e.target as HTMLElement).closest('summary'))following.current=false;}} onKeyDown={e=>{if(['ArrowUp','PageUp','Home'].includes(e.key))following.current=false;}}>
   <div ref={content}>
    {groups.map((group,index)=>{
     const first=group[0],user=first.info.role==='user',parts=group.flatMap(m=>m.parts.filter(p=>!p.synthetic)),text=parts.filter(p=>p.type==='text').map(p=>p.text||'').join('\n\n'),steps=parts.filter(p=>p.type==='tool'||p.type==='reasoning');
     return <article key={first.info.id} className={user?'cs-turn cs-turn-user':'cs-turn cs-turn-assistant'}>
      {user?<><div className="cs-question">{text}{parts.filter(p=>p.type==='file').map(p=><small key={p.id}>{p.filename||tr('Datei')}</small>)}</div><Time created={first.info.time.created}/></>:<>
       <div className="cs-speaker"><LumenHalo size={20} active={working&&!waiting&&!pending&&index===groups.length-1}/><strong>OpenCode</strong><Time created={first.info.time.created}/></div>
       {!!steps.length&&<details className="cs-steps"><summary>{tr('Arbeitsschritte')} · {steps.length}</summary>{steps.map(part=>part.type==='reasoning'?<details key={part.id}><summary>{tr('Überlegungen')}</summary><Answer text={part.text||''}/></details>:<details key={part.id}><summary><Terminal size={13}/>{part.tool} · {tr(({pending:'Wartet',running:'Läuft',completed:'Erledigt',error:'Fehlgeschlagen'} as Record<string,string>)[part.state?.status||'']||part.state?.status||'')}</summary><pre className="cs-code">{JSON.stringify(part.state?.input,null,2)}</pre>{part.state?.output&&<pre className="cs-code">{part.state.output}</pre>}{part.state?.error&&<p role="alert" className="error">{part.state.error}</p>}</details>)}</details>}
       {text&&<Answer text={text}/>}
       {group.map(m=>m.info.error&&<p key={m.info.id} role="alert" className="error">{m.info.error.data?.message||m.info.error.name}</p>)}
      </>}
     </article>;
    })}
    {pending&&<article className="cs-turn cs-turn-user"><div className="cs-question">{pending.text}</div><Time created={pending.created}/></article>}
    {!messages.length&&!pending&&<div className="cs-welcome"><Code2 size={28}/><h2>{tr('Was möchtest du bauen?')}</h2><p>{tr('Beschreibe deine Idee. OpenCode erstellt und bearbeitet die Projektdateien. Für Builds und Tests wählst du ein eigenes Ausführungsziel.')}</p></div>}
    {children}
   </div>
  </div>
  <div className="cs-run-status" role="status"><span>{runStatus}{queued?' · '+queued+' '+tr('vorgemerkt'):''}</span>{error&&<span>{error}</span>}</div>
  {below&&<button className="cs-latest" onClick={latest}><ArrowDown size={16}/>{tr('Zur neuesten Nachricht')}</button>}
 </div>;
}
