import {useEffect,useRef,useState,type ReactNode} from 'react';
import {ChevronLeft,ChevronRight,Download,Maximize2,RotateCcw,ZoomIn,ZoomOut} from 'lucide-react';
import {api} from './api';
import {tr} from './i18n';
import {Calculator, Findings, ReadDialogue, type NotebookContent, type OutputActions} from './project-notebook-tools';
import {Answer} from './answer';
import './project-output.css';

type Citation={kind:'file'|'note'|'conversation';id:string;revision:number;title:string}|{kind:'web';url:string;title:string};
type Sources={sources:number[]};
type Section=Sources&{heading:string;text:string};
type Slide=Sources&{title:string;bullets:string[];narration:string};
type Node=Sources&{id:string;parent:string|null;title:string;text:string};
type Question=Sources&{question:string;options:string[]};
type Detail={node:string;term:string;example:string;source:number;quote:string};
type Content=NotebookContent&{facts?:{label:string;source:number;quote:string}[];language?:string;diagram?:{nodes:Node[]};details?:Detail[];sections?:Section[];blocks?:Section[];nodes?:Node[];slides?:Slide[];scenes?:Slide[];cards?:(Sources&{question:string;answer:string})[];questions?:Question[];columns?:string[];rows?:(Sources&{cells:string[]})[]};
type Document={format:string;title:string;summary:string;citations:Citation[];content:Content};
type Layout={width:number;height:number;nodes:(Sources&{id:string;parent:string|null;x:number;y:number;width:number;height:number;lines:string[];hidden:number})[]};
type Result={settings?:number[][];editions?:string[];adopted?:(string|null)[];previous_output?:string;calculation?:{value?:number;scores?:(number|null)[]};document:Document;layout:Layout|null;artifact_id:string;content_url:string};
type Reference={quote?:string;kind:'file'|'note'|'conversation';id:string;revision:number};

export function ProjectOutput({project,turn,previewSource,actions}:{actions?:OutputActions;project:string;turn:string;previewSource:(s:Reference)=>void}){
 const [result,setResult]=useState<Result|null>(null),[error,setError]=useState(''),[retry,setRetry]=useState(0),[collapsed,setCollapsed]=useState<string[]>([]);
 const path=`/project-collections/${project}/outputs/${turn}`;
 useEffect(()=>{const c=new AbortController();setError('');void api<Result>(path+(collapsed.length?'?collapsed='+encodeURIComponent(collapsed.join(',')):''),undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted)setResult(r);}).catch(e=>{if(!c.signal.aborted){setResult(null);setError(e.message);}});return()=>c.abort();},[path,collapsed,retry]);
 if(error)return <div role="alert"><p>{error}</p><button onClick={()=>setRetry(r=>r+1)}>{tr('Erneut laden')}</button></div>;
 if(!result)return <div className="lpo-loading" role="status" aria-label={tr('Ausarbeitung wird geladen')}><span/><span/><span/></div>;
 const {document:d}=result;
 function sources(indices:number[],quote?:string){return <span className="lpo-citations">{indices.map(i=>{const c=d.citations[i-1];return c&&<button key={i} title={c.title} aria-label={`${tr('Quelle')} ${i}: ${c.title}`} onClick={()=>{if(c.kind==='web')window.open(c.url,'_blank','noopener,noreferrer');else previewSource({...c,quote});}}>[{i}]</button>;})}</span>;}
 const props={sources};
 return <article className="lpo-output" aria-label={tr('Ausarbeitung')}>
  <header><div><p className="eyebrow">{tr('Ausarbeitung')} · <a href={'/?app=projects&project='+project+'&output='+turn}>{tr('Direktlink')}</a></p><h2>{d.title}</h2></div><a className="lpo-download" href={result.content_url} download><Download size={17}/>{tr('Herunterladen')}</a></header>
  <p className="lpo-summary">{d.summary}</p>
  {['debate','debate_audio'].includes(d.format)&&<p className="muted">{tr('Zwei KI-Perspektiven auf die ausgewählten Quellen')}</p>}
  {d.format==='debate'&&<ReadDialogue sections={d.content.sections!} language={d.content.language??'de'}/>}
  {d.format==='living'&&<nav className="lpo-controls" aria-label={tr('Fassungen')}>{!!result.editions?.length&&<label>{tr('Fassung')} <select value={turn} onChange={e=>location.assign('/?app=projects&project='+project+'&output='+e.target.value)}>{result.editions.map((id,i)=><option value={id} key={id}>{i+1}</option>)}</select></label>}{result.previous_output&&<a href={'/?app=projects&project='+project+'&output='+result.previous_output}>{tr('Vorherige Fassung öffnen')}</a>}{actions?.editable&&<button onClick={actions.regenerate}>{tr('Neue Fassung mit aktueller Auswahl')}</button>}</nav>}
  {d.content.findings&&<Findings key={turn} adopted={result.adopted} items={d.content.findings} format={d.format} path={path} sources={sources} actions={actions}/>}
  {['scenario','decision'].includes(d.format)&&<Calculator key={turn} content={d.content} path={path} sources={sources} initial={result.calculation} saved={result.settings} editable={!!actions?.editable}/>}
  {['explainer','mindmap'].includes(d.format)&&result.layout&&<Mindmap followup={d.format==='explainer'&&actions?.editable?actions.followup:undefined} key={turn} details={d.content.details} nodes={d.content.diagram?.nodes??d.content.nodes!} layout={result.layout} collapsed={collapsed} toggle={id=>setCollapsed(old=>old.includes(id)?old.filter(x=>x!==id):[...old,id])} {...props}/>}
  {d.format==='flashcards'&&<Cards key={turn} cards={d.content.cards!} {...props}/>}
  {d.format==='quiz'&&<Quiz key={turn} path={path} questions={d.content.questions!} {...props}/>}
  {d.format==='slides'&&<Slides key={turn} slides={d.content.slides!} {...props}/>}
  {d.format==='infographic'&&<img className="lpo-infographic" src={result.content_url+'?preview=true'} alt={d.title} onError={()=>setError(tr('Die Grafik konnte nicht geladen werden.'))}/>}
  {(['audio','podcast','debate_audio','video'].includes(d.format))&&<div className="lpo-media">
   {d.format!=='video'?<audio controls preload="metadata" src={result.content_url+'?preview=true'} onError={()=>setError(tr('Audio konnte nicht geladen werden. Bitte erneut laden.'))}/>:<video controls playsInline preload="metadata" src={result.content_url+'?preview=true'} onError={()=>setError(tr('Video konnte nicht geladen werden. Bitte erneut laden.'))}/>}
   <details><summary>{tr('Transkript und Quellen')}</summary>{d.content.sections?.map((s,i)=><section key={i}><h3>{s.heading}</h3><p>{s.text}</p>{sources(s.sources)}</section>)}{d.content.scenes?.map((s,i)=><section key={i}><h3>{s.title}</h3><p>{s.narration}</p>{sources(s.sources)}</section>)}</details>
  </div>}
  {!!d.content.facts?.length&&<section><h3>{tr('Befunde aus den Quellen')}</h3><div className="lpo-table" tabIndex={0} aria-label={tr('Befunde aus den Quellen')}><table><thead><tr><th>{tr('Befund')}</th><th>{tr('Belegstelle')}</th><th>{tr('Quelle')}</th></tr></thead><tbody>{d.content.facts.map((f,i)=><tr key={i}><th scope="row">{f.label}</th><td>{f.quote||tr('Bildbeleg')}</td><td>{sources([f.source],f.quote||undefined)}</td></tr>)}</tbody></table></div></section>}
  {(d.content.columns&&d.content.rows)&&<div className="lpo-table" tabIndex={0} aria-label={tr('Ergebnistabelle')}><table><thead><tr>{d.content.columns.map((c,i)=><th key={i}>{c}</th>)}<th>{tr('Quellen')}</th></tr></thead><tbody>{d.content.rows.map((r,i)=><tr key={i}>{r.cells.map((c,j)=><td key={j}>{c}</td>)}<td>{sources(r.sources)}</td></tr>)}</tbody></table></div>}
  {!['audio','podcast','debate_audio','video'].includes(d.format)&&d.content.sections?.map((s,i)=><section key={i}><h3>{s.heading}</h3><Answer text={s.text}/>{sources(s.sources)}</section>)}
  {d.format==='infographic'&&<details><summary>{tr('Textansicht')}</summary>{d.content.blocks?.map((s,i)=><section key={i}><h3>{s.heading}</h3><p>{s.text}</p>{sources(s.sources)}</section>)}</details>}
  <details className="lpo-source-list"><summary>{d.citations.length} {tr('Quellen')}</summary><ol>{d.citations.map((c,i)=><li key={i}>{sources([i+1])} {c.title}{c.kind!=='web'&&<small> · {tr('Version')} {c.revision}</small>}</li>)}</ol></details>
 </article>;
}
type SourceButtons={sources:(indices:number[],quote?:string)=>ReactNode};
function Mindmap({nodes,layout,collapsed,toggle,sources,followup,details}:{details?:Detail[];followup?:(text:string)=>void;nodes:Node[];layout:Layout;collapsed:string[];toggle:(id:string)=>void}&SourceButtons){
 const [selected,setSelected]=useState(nodes.find(n=>!n.parent)!.id),[zoom,setZoom]=useState(1);const viewport=useRef<HTMLDivElement>(null),drag=useRef<{x:number;y:number;left:number;top:number}|null>(null);
 useEffect(()=>{const v=viewport.current,n=layout.nodes.find(n=>n.id===selected)||layout.nodes[0];if(v&&n){v.scrollTop=n.y*zoom-v.clientHeight/2+n.height*zoom/2;}},[layout]);
 const node=nodes.find(n=>n.id===selected)!;
 const detail=details?.find(d=>d.node===selected);
 return <section className="lpo-mindmap" aria-label={tr('Mindmap')}>
  <div className="lpo-controls"><button aria-label={tr('Verkleinern')} disabled={zoom<=.25} onClick={()=>setZoom(z=>Math.max(.25,z-.25))}><ZoomOut size={17}/></button><span>{Math.round(zoom*100)}%</span><button aria-label={tr('Vergrößern')} disabled={zoom>=2} onClick={()=>setZoom(z=>Math.min(2,z+.25))}><ZoomIn size={17}/></button><button onClick={()=>{setZoom(1);const v=viewport.current;if(v){v.scrollLeft=0;v.scrollTop=(layout.nodes[0].y-180);}}}><RotateCcw size={16}/>{tr('Zentrum')}</button><span className="muted">{tr('Zweig wählen · Ziehen zum Bewegen')}</span></div>
  <div className="lpo-map-viewport" ref={viewport} tabIndex={0} aria-label={tr('Grafische Mindmap verschieben')} onPointerDown={e=>{if(e.button!==0||(e.target as Element).closest('[role="button"]'))return;drag.current={x:e.clientX,y:e.clientY,left:e.currentTarget.scrollLeft,top:e.currentTarget.scrollTop};e.currentTarget.setPointerCapture(e.pointerId);}} onPointerMove={e=>{if(drag.current){e.currentTarget.scrollLeft=drag.current.left+drag.current.x-e.clientX;e.currentTarget.scrollTop=drag.current.top+drag.current.y-e.clientY;}}} onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}}>
   <svg width={layout.width*zoom} height={layout.height*zoom} viewBox={`0 0 ${layout.width} ${layout.height}`} role="group" aria-label={tr('Themen und Zusammenhänge')}>
    {layout.nodes.map(n=>{const p=layout.nodes.find(p=>p.id===n.parent);return p&&<path key={'edge-'+n.id} d={`M${p.x+p.width},${p.y+p.height/2} C${p.x+p.width+30},${p.y+p.height/2} ${n.x-30},${n.y+n.height/2} ${n.x},${n.y+n.height/2}`} className="lpo-map-edge"/>;})}
    {layout.nodes.map(n=><g key={n.id} role="button" tabIndex={0} aria-label={nodes.find(x=>x.id===n.id)!.title} aria-pressed={selected===n.id} className={'lpo-map-node'+(selected===n.id?' selected':'')} onClick={()=>setSelected(n.id)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setSelected(n.id);}}}><rect x={n.x} y={n.y} width={n.width} height={n.height} rx={12}/>{n.lines.map((line,i)=><text key={i} x={n.x+16} y={n.y+30+i*22}>{line}</text>)}<text className="lpo-map-meta" x={n.x+16} y={n.y+n.height-12}>{n.sources.map(i=>`[${i}]`).join(' ')}{n.hidden>0?` · +${n.hidden}`:''}</text></g>)}
   </svg>
  </div>
  <div className="lpo-node-detail" aria-live="polite"><h3>{node.title}</h3><p>{node.text}</p>{detail&&<><h4>{tr("Begriff")}</h4><p>{detail.term}</p><h4>{tr("Beispiel")}</h4><p>{detail.example}</p>{detail.quote&&<blockquote>{detail.quote} {sources([detail.source],detail.quote)}</blockquote>}</>}{sources(node.sources)}{followup&&<button onClick={()=>followup(tr("Erkläre mir diesen Zusammenhang genauer.")+" "+node.title)}>{tr("Zu diesem Zusammenhang fragen")}</button>}{nodes.some(n=>n.parent===node.id)&&<button onClick={()=>toggle(node.id)} aria-expanded={!collapsed.includes(node.id)}>{tr(collapsed.includes(node.id)?'Zweig aufklappen':'Zweig zuklappen')}</button>}</div>
  <details><summary>{tr('Alle Themen als Liste')}</summary>{nodes.map(n=><section key={n.id}><h4>{n.title}</h4><p>{n.text}</p>{sources(n.sources)}</section>)}</details>
 </section>;
}
function Cards({cards,sources}:{cards:(Sources&{question:string;answer:string})[]}&SourceButtons){
 const [index,setIndex]=useState(0),[flipped,setFlipped]=useState(false),[known,setKnown]=useState<Record<number,boolean>>({}),[repeat,setRepeat]=useState(false);
 const indices=cards.map((_,i)=>i).filter(i=>!repeat||known[i]!==true),current=indices[Math.min(index,indices.length-1)],card=cards[current];
 const move=(n:number)=>{setIndex(n);setFlipped(false);};
 return <section className="lpo-study" aria-label={tr('Lernkarten')}><div className="lpo-controls"><span role="status">{Object.values(known).filter(Boolean).length}/{cards.length} {tr('gewusst')}</span><button onClick={()=>{setRepeat(r=>!r);move(0);}}>{tr(repeat?'Alle Karten':'Nur wiederholen')}</button><button aria-label={tr('Lernstand zurücksetzen')} onClick={()=>{setKnown({});setRepeat(false);move(0);}}><RotateCcw size={16}/>{tr('Neu starten')}</button></div>
  {card?<><button className="lpo-card" aria-pressed={flipped} onClick={()=>setFlipped(f=>!f)}><small>{tr(flipped?'Antwort':'Frage')} · {Math.min(index+1,indices.length)}/{indices.length}</small><span>{flipped?card.answer:card.question}</span><small>{tr(flipped?'Frage zeigen':'Antwort aufdecken')}</small></button>{flipped&&<div className="lpo-controls">{sources(card.sources)}<button onClick={()=>{setKnown(k=>({...k,[current]:false}));move(Math.min(index+1,indices.length-1));}}>{tr('Wiederholen')}</button><button className="primary" onClick={()=>{setKnown(k=>({...k,[current]:true}));move(repeat?Math.max(0,Math.min(index,indices.length-2)):Math.min(index+1,indices.length-1));}}>{tr('Gewusst')}</button></div>}<Navigation index={index} total={indices.length} move={move}/></>:<p role="status">{tr('Alle Karten gewusst. Gut gemacht!')}</p>}
  <small className="muted">{tr('Der Lernstand gilt für diese Sitzung.')}</small>
 </section>;
}
type Grade={score:number;total:number;results:{correct:number;passed:boolean;explanation:string;sources:number[]}[]};
function Quiz({questions,path,sources}:{questions:Question[];path:string}&SourceButtons){
 const [index,setIndex]=useState(0),[answers,setAnswers]=useState<(number|null)[]>(()=>questions.map(()=>null)),[checked,setChecked]=useState<number[]>([]),[grade,setGrade]=useState<Grade|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');const pending=useRef(false),mounted=useRef(true);useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
 const question=questions[index],feedback=checked.includes(index)?grade?.results[index]:null;
 async function check(){if(pending.current||answers[index]===null)return;pending.current=true;setBusy(true);setError('');try{const g=await api<Grade>(path+'/check',{answers});if(mounted.current){setGrade(g);setChecked(c=>[...new Set([...c,index])]);}}catch(e){if(mounted.current)setError((e as Error).message);}finally{pending.current=false;if(mounted.current)setBusy(false);}}
 return <section className="lpo-study" aria-label={tr('Quiz')}><p className="muted">{tr('Frage')} {index+1}/{questions.length}</p><h3>{question.question}</h3><fieldset disabled={busy||!!feedback}><legend className="sr-only">{tr('Antwort wählen')}</legend>{question.options.map((o,i)=><label className="lpo-option" key={i}><input type="radio" name={'quiz-'+index} checked={answers[index]===i} onChange={()=>setAnswers(a=>a.map((v,j)=>j===index?i:v))}/><span>{o}</span></label>)}</fieldset>
  {!feedback&&<button className="primary" disabled={busy||answers[index]===null} onClick={()=>void check()}>{tr(busy?'Wird geprüft …':'Antwort prüfen')}</button>}
  {feedback&&<aside className="lpo-feedback" role="status"><strong>{tr(feedback.passed?'Richtig':'Noch nicht richtig')}</strong><p>{tr('Richtige Antwort')}: {question.options[feedback.correct]}</p><p>{feedback.explanation}</p>{sources(feedback.sources)}</aside>}
  {error&&<p role="alert" className="error">{error}</p>}<Navigation index={index} total={questions.length} move={setIndex}/>
  {checked.length===questions.length&&grade&&<p role="status"><strong>{grade.score}/{grade.total} {tr('richtig')}</strong></p>}
  <button disabled={busy} onClick={()=>{setIndex(0);setAnswers(questions.map(()=>null));setChecked([]);setGrade(null);setError('');}}><RotateCcw size={16}/>{tr('Quiz neu starten')}</button>
 </section>;
}
function Navigation({index,total,move}:{index:number;total:number;move:(i:number)=>void}){return <nav className="lpo-controls" aria-label={tr('Ergebnisnavigation')}><button aria-label={tr('Zurück')} disabled={index<=0} onClick={()=>move(index-1)}><ChevronLeft size={18}/>{tr('Zurück')}</button><span>{index+1}/{total}</span><button aria-label={tr('Weiter')} disabled={index>=total-1} onClick={()=>move(index+1)}>{tr('Weiter')}<ChevronRight size={18}/></button></nav>;}
function Slides({slides,sources}:{slides:Slide[]}&SourceButtons){const [index,setIndex]=useState(0),[error,setError]=useState('');const root=useRef<HTMLElement>(null),s=slides[index];return <section ref={root} className="lpo-slides" aria-label={tr('Präsentation')} tabIndex={0} onKeyDown={e=>{if(e.target!==e.currentTarget)return;if(e.key==='ArrowRight'){e.preventDefault();setIndex(i=>Math.min(slides.length-1,i+1));}if(e.key==='ArrowLeft'){e.preventDefault();setIndex(i=>Math.max(0,i-1));}}}><div className="lpo-slide"><small>{tr('Folie')} {index+1}/{slides.length}</small><h3>{s.title}</h3><ul>{s.bullets.map((b,i)=><li key={i}>{b}</li>)}</ul>{sources(s.sources)}</div><Navigation index={index} total={slides.length} move={setIndex}/><button onClick={()=>{const p=document.fullscreenElement?document.exitFullscreen():root.current?.requestFullscreen();void p?.catch(()=>setError(tr('Vollbild ist hier nicht verfügbar.')));}}><Maximize2 size={16}/>{tr('Vollbild')}</button>{error&&<p role="status">{error}</p>}<details><summary>{tr('Sprechernotizen')}</summary><p>{s.narration}</p></details><details><summary>{tr('Alle Folien als Text')}</summary>{slides.map((s,i)=><section key={i}><h4>{i+1}. {s.title}</h4><ul>{s.bullets.map((b,j)=><li key={j}>{b}</li>)}</ul><p>{s.narration}</p>{sources(s.sources)}</section>)}</details></section>;}
