import {useEffect,useRef,useState} from 'react';
import {Activity,Scale,SlidersHorizontal,ScanSearch,Network,MessagesSquare,ListChecks,ArrowUp,BookOpen,Check,ChevronDown,FileText,Link,MessageSquare,Plus,Search,Sparkles,X} from 'lucide-react';
import {api,states,type Task} from './api';
import {tr} from './i18n';
import type {Project,ProjectReference,ResourceKind} from './project-collections';
import {ProjectTasks} from './project-tasks';
import {ProjectAttention} from './project-watch';
import {ProjectConversation} from './project-conversation';
import {isDesktopPresentation} from './app-routes';
import './project-notebook.css';

export type JournalView='journal'|'results'|'tasks'|'watch';
export const resultKinds=['analysis','research','summary','photo_analyze'];
export const projectResourceKinds:ResourceKind[]=['file','note','conversation','folder','url'];
export type ProjectSource={id:string;kind:'file'|'note'|'conversation';revision:number;title:string|null;eligible:boolean;reason:string};
export type QuestionOptions={sources:Pick<ProjectSource,'id'|'kind'|'revision'>[];selected_sources:boolean;previous_output?:string;format?:string;length?:'short'|'standard'|'detailed';purpose?:'analysis'|'research'};
const formats=[
 ['living','Lebende Ausarbeitung','Erkenntnisse und Änderungen verfolgen','Erarbeite den belegten Projektstand und zeige Widersprüche und Entscheidungen, die erneut geprüft werden sollten.'],
 ['decision','Entscheidungshilfe','Optionen nach deinen Prioritäten abwägen','Welche Optionen kommen infrage und welche Anforderungen entscheiden darüber? Vergleiche Vor- und Nachteile mit Belegen.'],
 ['scenario','Was wäre, wenn?','Annahmen verändern und nachrechnen','Leite aus den Quellen ein nachvollziehbares Rechenmodell ab. Zeige Ausgangswerte, Einheiten und Grenzen.'],
 ['gaps','Wissenslücken-Radar','Offene Fragen gezielt klären','Welche fehlenden Angaben könnten das Ergebnis verändern? Formuliere konkrete Rückfragen oder Recherchevorschläge.'],
 ['explainer','Interaktive Erklärseite','Zusammenhänge mit Beispielen erkunden','Erkläre die zentralen Zusammenhänge und Begriffe anhand belegter Beispiele.'],
 ['debate','Quellendebatte','Zwei Perspektiven im Gespräch','Lass zwei Perspektiven die stärksten Aussagen und Gegenargumente aus den ausgewählten Quellen diskutieren.'],
 ['action_plan','Vom Ergebnis zum Vorhaben','Aufgaben und Meilensteine ableiten','Welche Aufgaben, Meilensteine oder Erinnerungen ergeben sich konkret aus den Erkenntnissen? Verknüpfe jeden Vorschlag mit seinem Beleg.'],
 ['summary','Zusammenfassung','Das Wesentliche mit Belegen','Fasse die ausgewählten Quellen zusammen: Kernaussagen, wichtige Fakten und offene Fragen mit Belegen.'],
 ['comparison','Vergleich','Gemeinsamkeiten und Unterschiede','Vergleiche die ausgewählten Quellen anhand gemeinsamer Kriterien. Stelle Gemeinsamkeiten, Unterschiede und Widersprüche mit Belegen gegenüber; kennzeichne fehlende und nicht vergleichbare Angaben.'],
 ['research','Recherche','Öffentliche Quellen prüfen','Welches Thema soll Lumen recherchieren?'],
 ['audio','Audio-Überblick','Anhören, Transkript und Quellen','Erstelle einen verständlichen gesprochenen Überblick über die ausgewählten Quellen mit den wichtigsten Zusammenhängen und offenen Fragen.'],
 ['mindmap','Mindmap','Themen und Zusammenhänge','Ordne die Themen der ausgewählten Quellen als Mindmap und zeige ihre belegten Zusammenhänge.'],
 ['report','Bericht','Erkenntnisse und nächste Schritte','Erstelle einen zusammenhängenden Bericht aus den ausgewählten Quellen: Ausgangslage, belegte Erkenntnisse, Einordnung, Widersprüche, offene Fragen und begründete nächste Schritte. Trenne Fakten von Schlussfolgerungen.'],
 ['table','Tabelle','Fakten übersichtlich ordnen','Ordne die wichtigsten Fakten der ausgewählten Quellen in einer Tabelle mit eindeutigen Spalten, Einheiten und Belegen.'],
 ['flashcards','Lernkarten','Fragen und Antworten','Erstelle Lernkarten zu den zentralen Begriffen und Zusammenhängen der ausgewählten Quellen mit präzisen Fragen und belegten Antworten.'],
 ['quiz','Quiz','Wissen selbst überprüfen','Erstelle ein Quiz zu den ausgewählten Quellen mit plausiblen Antwortmöglichkeiten und einer belegten Erklärung jeder richtigen Antwort.'],
 ['slides','Präsentation','Folien, Sprechernotizen und PowerPoint','Erstelle eine verständliche Präsentation aus den ausgewählten Quellen mit rotem Faden, prägnanten Folien und vollständigen Sprechernotizen.'],
 ['infographic','Infografik','Zusammenhänge als Grafik','Verdichte die wichtigsten belegten Fakten und Zusammenhänge der ausgewählten Quellen zu einer übersichtlichen Infografik.'],
 ['video','Video-Überblick','Vertonte Folien mit Quellen','Erstelle einen vertonten Video-Überblick aus den ausgewählten Quellen mit verständlichem Aufbau, passenden Folien und vollständigem Sprechtext.'],
] as const;
const formatIcons={living:Activity,decision:Scale,scenario:SlidersHorizontal,gaps:ScanSearch,explainer:Network,debate:MessagesSquare,action_plan:ListChecks};
const sourceKey=(s:Pick<ProjectSource,'kind'|'id'|'revision'>)=>s.kind+':'+s.id+'@'+s.revision;
const labels:Record<ResourceKind,string>={file:'Datei',note:'Notiz',conversation:'Gespräch',task:'Auftrag',project_task:'Aufgabe',folder:'Drive-Ordner',url:'Weblink'};

type Props={
 unavailable:(message:string)=>void;project:Project;links:ProjectReference[];hasMore:boolean;busy:boolean;editable:boolean;
 focus:string;setFocus:(value:string)=>void;question:string;setQuestion:(value:string)=>void;ask:(text?:string,options?:QuestionOptions)=>void;edit:()=>void;archive:()=>void;
 view:JournalView;setView:(value:JournalView)=>void;pick:(kind?:ResourceKind)=>void;
 open:(ref:ProjectReference,output?:boolean)=>void;unlink:(ref:ProjectReference)=>void;more:()=>void;
 createdTask:(id:string)=>void;initialTask?:string;onTasksDirty:(value:boolean)=>void;tasksChanged:()=>void;
 openExternal?:(kind:'inbox'|'calendar'|'inbox_task',id:string)=>void;members:()=>void;
 chat:Task|null;changedChat:(task:Task)=>void;closeChat:()=>void;chatDirty:(value:boolean)=>void;
};
export function ProjectJournal(p:Props){
 const {project,links,busy,editable,question,setQuestion,focus,setFocus,view,setView,chat}=p;
 const [sources,setSources]=useState<ProjectSource[]>([]),[next,setNext]=useState<number|null>(null),[revision,setRevision]=useState(project.revision);
 const [selection,setSelection]=useState<string[]|null>(null),[loading,setLoading]=useState(true),[error,setError]=useState(''),[retry,setRetry]=useState(0),[search,setSearch]=useState('');
 const [format,setFormat]=useState('summary'),[length,setLength]=useState<'short'|'standard'|'detailed'>('standard'),[extra,setExtra]=useState(false);
 const [audioStyle,setAudioStyle]=useState('podcast');
 const [debateAudio,setDebateAudio]=useState(false);
 const [preview,setPreview]=useState<(ProjectSource&{quote?:string})|null>(null),[content,setContent]=useState<{text:string;truncated?:boolean;content_status?:string}|null>(null),[previewError,setPreviewError]=useState('');
 const [sourceOpen,setSourceOpen]=useState(()=>matchMedia('(min-width:651px)').matches);
 const dialog=useRef<HTMLDialogElement>(null),sourceRequest=useRef<AbortController|null>(null);
 useEffect(()=>{const wide=matchMedia('(min-width:651px)');const resize=()=>setSourceOpen(wide.matches);wide.addEventListener('change',resize);return()=>wide.removeEventListener('change',resize);},[]);
 useEffect(()=>{const params=new URLSearchParams(location.search);if(params.has('watch_proposal')||params.has('watch'))setView('watch');},[project.id]);
 useEffect(()=>{
  const c=new AbortController();sourceRequest.current=c;setLoading(true);setError('');
  void api<{project:Project;items:ProjectSource[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources`,undefined,undefined,c.signal).then(r=>{
   if(c.signal.aborted)return;setSources(r.items);setNext(r.next_offset);setRevision(r.project.revision);
  }).catch(e=>{if(!c.signal.aborted){if([401,403,404].includes(e.status)){setSources([]);p.unavailable(e.message);}else setError(e.message);}}).finally(()=>{if(!c.signal.aborted)setLoading(false);});
  return()=>c.abort();
 },[project.id,project.revision,retry]);
 useEffect(()=>{let timer:ReturnType<typeof setTimeout>;const refresh=()=>{if(document.hidden)return;clearTimeout(timer);timer=setTimeout(()=>setRetry(n=>n+1),200);};window.addEventListener('lumen-project-files',refresh);window.addEventListener('focus',refresh);return()=>{clearTimeout(timer);window.removeEventListener('lumen-project-files',refresh);window.removeEventListener('focus',refresh);};},[]);
 useEffect(()=>{
  if(!preview){dialog.current?.close();return;}dialog.current?.showModal();setContent(null);setPreviewError('');
  const c=new AbortController();
  void api<{text:string;truncated?:boolean;content_status?:string}>(`/project-collections/${project.id}/source-preview`,{id:preview.id,kind:preview.kind,revision:preview.revision},undefined,c.signal).then(r=>{if(!c.signal.aborted)setContent(r);}).catch(e=>{if(!c.signal.aborted)setPreviewError(e.message);});
  return()=>c.abort();
 },[preview,project.id,project.revision,retry]);
 const excerpt=preview?.quote??'',at=excerpt&&content?.text?content.text.indexOf(excerpt):-1;
 useEffect(()=>{if(at>=0)dialog.current?.querySelector('mark')?.scrollIntoView({block:'center'});},[content,at]);
 const chosen=sources.filter(s=>s.eligible&&(selection===null||selection.includes(sourceKey(s))));
 const invalidSelection=selection!==null&&selection.some(k=>!sources.some(s=>s.eligible&&sourceKey(s)===k));
 const options:QuestionOptions={sources:selection===null?[]:chosen.map(({id,kind,revision})=>({id,kind,revision})),selected_sources:selection!==null};
 const conversations=links.filter(r=>r.available&&r.kind==='conversation');
 const results=links.map(r=>r.resource?.output?{...r,resource:{...r.resource,...r.resource.output}}:r).filter(r=>r.available&&['conversation','task','project_task'].includes(r.kind)&&resultKinds.includes(r.resource?.kind||''));
 const selectedFormat=formats.find(f=>f[0]===format)!;
 const showingOutput=view==='journal'&&!!chat?.project_context?.format;
 const ready=!busy&&!loading&&!invalidSelection;
 const outputReady=ready&&(format==='research'||chosen.length>0||next!==null);
 async function moreSources(){
  const c=sourceRequest.current;if(!c||c.signal.aborted||next===null||loading)return;setLoading(true);setError('');
  try{const r=await api<{project:Project;items:ProjectSource[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources?offset=${next}`,undefined,undefined,c.signal);
   if(c.signal.aborted)return;if(r.project.revision!==revision){setRetry(n=>n+1);throw Error(tr('Quellen wurden geändert. Bitte Auswahl prüfen.'));}
   setSources(old=>[...old,...r.items]);setNext(r.next_offset);
  }catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted)setLoading(false);}
 }
 function toggle(s:ProjectSource){
  if(selection===null&&chosen.length>20){setError(tr('Bitte zuerst die Gesamtauswahl aufheben und dann bis zu 20 Quellen markieren.'));return;}
  const k=sourceKey(s),current=selection??chosen.map(sourceKey);
  if(!current.includes(k)&&current.length>=20){setError(tr('Bitte höchstens 20 Quellen gezielt auswählen.'));return;}
  setSelection(current.includes(k)?current.filter(v=>v!==k):[...current,k]);
 }
 function submit(output=false){
  if(!ready||output&&!outputReady||selection!==null&&chosen.length>20)return;
  if(output)p.ask(focus.trim()||tr(selectedFormat[3]),{...options,format:format==='audio'?audioStyle:format==='debate'&&debateAudio?'debate_audio':format,length,purpose:format==='research'?'research':'analysis'});
  else p.ask(undefined,options);
 }
 function resource(ref:ProjectReference){return <div className="lpn-resource" key={ref.kind+ref.resource_id}><button disabled={busy||!ref.available} onClick={()=>p.open(ref,view==='results')}><MessageSquare size={16}/><span><strong>{ref.resource?.title||tr('Inhalt nicht mehr verfügbar')}</strong><small>{ref.resource?.format&&<>{tr(ref.resource.format==='podcast'?'Podcast':ref.resource.format==='debate_audio'?'Quellendebatte · Audio':formats.find(f=>f[0]===ref.resource?.format)?.[1]||ref.resource.format)} · </>}{tr(ref.resource?.state?states[ref.resource.state]||ref.resource.state:labels[ref.kind])}</small></span></button>{editable&&<button title={tr('Nur Zuordnung entfernen; Original behalten')} aria-label={tr('Zuordnung entfernen')} disabled={busy} onClick={()=>p.unlink(ref)}><X size={14}/></button>}</div>;}
 return <>
  <header className="lpc-heading"><div><small className="lpj-eyebrow">{tr('LUMEN PROJEKTE')}</small><h1>{project.title}</h1></div><details className="lpn-project-menu"><summary>{tr('Projekt verwalten')}</summary><div>{project.role==='manager'&&<button disabled={busy} onClick={p.members}>{tr('Projektmitglieder')}</button>}{project.role!=='reader'&&<><button disabled={busy||project.archived} onClick={p.edit}>{tr('Bearbeiten')}</button><button disabled={busy||!!question.trim()} onClick={p.archive}>{tr(project.archived?'Wiederherstellen':'In den Papierkorb')}</button></>}<button onClick={()=>setView('watch')}>{tr('Mitdenken')}</button></div></details></header>
  {project.archived&&<p className="muted">{tr('Im Papierkorb – Originalinhalte bleiben erhalten.')}</p>}
  <div className="lpn-layout">
   <aside className="lpn-sources" aria-label={tr('Projektquellen')}><details open={sourceOpen} onToggle={e=>setSourceOpen(e.currentTarget.open)}><summary><BookOpen size={17}/><strong>{tr('Quellen')}</strong><span>{sources.length}{next!==null?'+':''}</span></summary><div className="lpn-source-content">
    {editable&&<details className="lpn-add"><summary><Plus size={16}/>{tr('Quelle hinzufügen')}</summary><div>{(['file','note','conversation','folder','url'] as const).map(kind=><button key={kind} disabled={busy} onClick={event=>{event.currentTarget.closest('details')!.open=false;p.pick(kind);}}>{tr(labels[kind])}</button>)}</div></details>}
    <label className="lpn-search"><Search size={15}/><input type="search" aria-label={tr('Quellen filtern')} placeholder={tr('Quellen suchen …')} value={search} onChange={e=>setSearch(e.target.value)}/></label>
    <label className="lpn-source-all"><input type="checkbox" checked={selection===null} onChange={e=>setSelection(e.target.checked?null:[])}/>{tr('Alle freigegebenen Quellen')}</label>
    <p className="lpn-caption">{tr(selection===null?'Lumen kann passende Quellen lesen.':'Nur markierte Quellen für neue Antworten verwenden.')}</p>
    {sources.filter(s=>!search||s.title?.toLocaleLowerCase().includes(search.toLocaleLowerCase())).map(s=><div className="lpn-source" key={sourceKey(s)}><input type="checkbox" aria-label={tr('Für Antworten verwenden')+': '+(s.title||tr('Quelle'))} disabled={!s.eligible||loading} checked={s.eligible&&(selection===null||selection.includes(sourceKey(s)))} onChange={()=>toggle(s)}/><button disabled={!s.eligible} onClick={()=>setPreview(s)}><FileText size={16}/><span><strong>{s.title||tr('Inhalt nicht mehr verfügbar')}</strong><small>{tr(labels[s.kind])}{s.revision!=null?' · '+tr('Version')+' '+s.revision:''}</small>{!s.eligible&&<small>{tr(s.reason)}</small>}</span></button></div>)}
    {loading&&<div className="lpn-skeleton" role="status" aria-label={tr('Quellen werden geladen …')}><span/><span/><span/></div>}
    {!loading&&!sources.length&&<p className="muted">{tr('Füge eine Datei, Notiz oder ein Gespräch hinzu.')}</p>}
    {next!==null&&<button disabled={loading} onClick={()=>void moreSources()}>{tr('Weitere Quellen')}</button>}
    {error&&<p className="error" role="alert">{error}<button onClick={()=>setRetry(n=>n+1)}>{tr('Erneut laden')}</button></p>}
    {invalidSelection&&<p role="alert">{tr('Eine gewählte Quelle fehlt oder ist gesperrt. Bitte Auswahl prüfen.')}<button onClick={()=>setSelection(chosen.map(sourceKey))}>{tr('Auswahl aktualisieren')}</button></p>}
    {links.filter(r=>['folder','url'].includes(r.kind)).map(r=><div key={r.kind+r.resource_id} className="lpn-reference"><button disabled={!r.available||busy} onClick={()=>p.open(r)}>{r.resource?.title||tr('Nicht verfügbar')}<small>{tr(r.kind==='url'?'Weblink · noch nicht als Text eingelesen':'Drive-Ordner · Dateien als Quellen')}</small></button>{editable&&<button aria-label={tr('Zuordnung entfernen')} disabled={busy} onClick={()=>p.unlink(r)}><X size={14}/></button>}</div>)}
   </div></details></aside>
   <div className="lpn-main"><nav className="lpj-tabs" aria-label={tr('Projektansichten')}>{([['journal','Gespräch'],['results','Ausarbeitungen'],['tasks','Aufgaben']] as const).map(([id,title])=><button key={id} aria-current={(showingOutput?'results':view)===id?'page':undefined} onClick={()=>{if(showingOutput&&id!=='tasks')p.closeChat();setView(id);}}>{tr(title)}</button>)}{view==='watch'&&<button aria-current="page">{tr('Mitdenken')}</button>}</nav>
    {view==='tasks'?<ProjectTasks project={project} initialTask={p.initialTask} onDirty={p.onTasksDirty} changed={p.tasksChanged}/>:view==='watch'?<ProjectAttention plan={text=>p.ask(text,options)} projectId={project.id} disabled={!editable} onDirty={p.onTasksDirty} createdTask={p.createdTask} openExternal={p.openExternal} openFile={id=>p.open({kind:'file',resource_id:id,available:true,resource:{id,title:''}})} openNote={id=>p.open({kind:'note',resource_id:id,available:true,resource:{id,title:''}})} openProjectTask={id=>p.open({kind:'project_task',resource_id:id,available:true,resource:{id,title:'',kind:'manual'}})}/>:view==='results'?<section aria-label={tr('Ausarbeitungen')} className="lpn-studio"><div className="lpn-intro"><small className="lpj-eyebrow">{tr('AUS DEINEN QUELLEN')}</small><h2>{tr('Was möchtest du daraus machen?')}</h2><p>{tr('Zusammenfassen, vergleichen oder neue Zusammenhänge entdecken. Jede Ausarbeitung bleibt mit ihren Quellen im Projekt.')}</p></div>
      <div className="lpn-formats">{formats.filter((_,i)=>extra||i<13).map(([id,title,description])=>{const Icon=formatIcons[id as keyof typeof formatIcons]??Sparkles;return <button key={id} aria-pressed={format===id} onClick={()=>setFormat(id)}><Icon size={19}/><strong>{tr(title)}</strong><small>{tr(description)}</small></button>;})}</div><button className="lpn-more" aria-expanded={extra} onClick={()=>setExtra(!extra)}>{tr(extra?'Weniger Formate':'Weitere Formate')}<ChevronDown size={15}/></button>
      <form className="lpn-output-form" onSubmit={e=>{e.preventDefault();submit(true);}}><label>{tr('Worauf soll Lumen achten?')}<textarea rows={3} required={format==='research'} maxLength={11000} value={focus} onChange={e=>setFocus(e.target.value)} placeholder={tr(selectedFormat[3])}/></label><div>{format==='audio'&&<label>{tr('Ausgabe')}<select value={audioStyle} onChange={e=>setAudioStyle(e.target.value)}><option value="podcast">{tr('Podcast mit zwei Stimmen')}</option><option value="audio">{tr('Überblick mit einer Stimme')}</option></select></label>}{format==='debate'&&<label>{tr('Ausgabe')}<select value={debateAudio?'audio':'text'} onChange={e=>setDebateAudio(e.target.value==='audio')}><option value="text">{tr('Text')}</option><option value="audio">{tr('Audio mit Transkript')}</option></select></label>}<label>{tr('Umfang')}<select value={length} onChange={e=>setLength(e.target.value as typeof length)}><option value="short">{tr('Kurz')}</option><option value="standard">{tr('Ausgewogen')}</option><option value="detailed">{tr('Ausführlich')}</option></select></label><span className="muted">{selection===null?tr('Alle freigegebenen Quellen'):chosen.length+' '+tr('Quellen ausgewählt')}</span><button className="primary" disabled={!outputReady||!editable}>{tr(busy?'Wird gestartet …':selectedFormat[1]+' erstellen')}</button></div></form>
      {!outputReady&&ready&&<p className="lpn-caption">{tr('Wähle mindestens eine freigegebene Quelle für die Ausarbeitung.')}</p>}
      {(['audio','video'].includes(format)||(format==='debate'&&debateAudio))&&<p className="lpn-caption">{tr('Lumen erstellt eine vertonte Datei auf dem Server. Je nach Umfang kann das mehrere Minuten dauern.')} <a href="/?app=media">{tr('Sprachausgabe in Audio Studio einrichten')}</a></p>}
      <h3>{tr('Im Projekt gespeichert')}</h3>{results.map(resource)}{!results.length&&<p className="muted">{tr('Deine erste Ausarbeitung erscheint hier automatisch.')}</p>}{p.hasMore&&<button disabled={busy} onClick={p.more}>{tr('Weitere Inhalte')}</button>}
    </section>:<section className="lpn-conversation" aria-label={tr('Mit dem Projekt sprechen')}>
      {chat?<ProjectConversation task={chat} changed={p.changedChat} close={()=>{p.closeChat();if(chat.project_context?.format)setView('results');}} dirty={p.chatDirty} project={project} createdTask={p.createdTask} research={topic=>{p.closeChat();setFormat('research');setFocus(topic);setView('results');}} previewSource={source=>setPreview({...source,title:sources.find(s=>s.id===source.id&&s.kind===source.kind)?.title||tr('Quelle'),eligible:true,reason:''})} regenerate={()=>{if(!ready)return;const output=chat.project_context?.format;p.ask(output?tr("Erstelle diese Ausarbeitung mit dem aktuellen ausgewählten Quellenstand neu."):tr("Prüfe und aktualisiere die bisherige Antwort anhand des aktuellen ausgewählten Quellenstands."),{...options,...(output?{format:output,...(output==='living'?{previous_output:chat.id}:{}),length:chat.project_context?.length,purpose:output==='research'?'research':'analysis'}:{})});}}/>:<><div className="lpn-intro"><small className="lpj-eyebrow">{tr('DEIN PROJEKT VERSTEHEN')}</small><h2>{tr('Was möchtest du herausfinden?')}</h2><p>{project.notes||tr('Frag Lumen nach deinen Quellen. Aussagen bleiben mit ihren Belegen nachvollziehbar.')}</p></div><div className="lpn-suggestions">{['Was sind die wichtigsten Erkenntnisse?','Wo widersprechen sich die Quellen?','Welche Fragen bleiben offen?'].map(text=><button key={text} disabled={!ready} onClick={()=>p.ask(tr(text),options)}>{tr(text)}</button>)}</div><h3>{tr('Bisherige Gespräche')}</h3>{conversations.map(resource)}{!conversations.length&&<p className="muted">{tr('Hier beginnt dein erstes Gespräch zu diesem Projekt.')}</p>}{p.hasMore&&<button disabled={busy} onClick={p.more}>{tr('Weitere Inhalte')}</button>}
      <form className="lpj-composer" onSubmit={e=>{e.preventDefault();submit();}}><label className="sr-only" htmlFor="project-question">{tr('Frage zum Projekt')}</label><textarea id="project-question" rows={4} maxLength={12000} disabled={busy} value={question} onChange={e=>setQuestion(e.target.value)} placeholder={tr('Frag etwas zu deinen Quellen …')} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();submit();}}}/><div><small>{selection===null?tr('Alle freigegebenen Quellen'):chosen.length+' '+tr('Quellen ausgewählt')}</small><button disabled={!ready||!question.trim()} type="submit"><ArrowUp size={16}/>{tr(busy?'Wird gesendet …':'Senden')}</button></div></form></>}
    </section>}
   </div>
  </div>
  <dialog ref={dialog} className="lp-editor lpn-preview" aria-label={tr('Quelle ansehen')} onCancel={()=>setPreview(null)}><header><h2>{preview?.title}</h2><button aria-label={tr('Schließen')} onClick={()=>setPreview(null)}><X size={18}/></button></header><p className="muted">{preview&&tr(labels[preview.kind])} · {tr('Version')} {preview?.revision}</p>{previewError?<p className="error" role="alert">{previewError}</p>:content?<><pre>{at>=0?<>{content.text.slice(0,at)}<mark>{excerpt}</mark>{content.text.slice(at+excerpt.length)}</>:content.text||tr('Kein Textinhalt. Öffne das Original, um die Datei anzusehen.')}</pre>{content.truncated&&<p>{tr('Die Vorschau zeigt einen Ausschnitt.')}</p>}{content.content_status==='metadata_only'&&<p>{tr('Bisher wurden nur Dateieigenschaften gelesen.')}</p>}</>:<p role="status">{tr('Quelle wird gelesen …')}</p>}{preview&&<button disabled={isDesktopPresentation()&&preview.kind!=='conversation'} title={isDesktopPresentation()?tr('Die Quellenvorschau ist hier verfügbar. Das Original öffnest du in der passenden Lumen-App.'):undefined} onClick={()=>{p.open({kind:preview.kind,resource_id:preview.id,available:true,resource:{id:preview.id,title:preview.title||'',revision:preview.revision}});setPreview(null);}}><Link size={15}/>{tr('Original öffnen')}</button>}<button onClick={()=>setPreview(null)}><Check size={15}/>{tr('Fertig')}</button></dialog>
 </>;
}
