import {useEffect,useRef,useState} from 'react';
import {Activity,Scale,SlidersHorizontal,ScanSearch,Network,MessagesSquare,ListChecks,ArrowUp,Check,ChevronDown,Link,MessageSquare,Sparkles,X} from 'lucide-react';
import {api,states,type Task} from './api';
import {tr} from './i18n';
import type {Project,ProjectReference,ResourceKind} from './project-collections';
import {ProjectTasks} from './project-tasks';
import {ProjectAttention} from './project-watch';
import {ProjectInitiatives} from './initiatives';
import {ProjectConversation} from './project-conversation';
import {ProjectSources,excludeKey,linkKey,sourceKey,type ChangeSource,type ProjectSource} from './project-sources';
import {isDesktopPresentation} from './app-routes';
import './project-notebook.css';

export type JournalView='journal'|'results'|'tasks'|'initiatives'|'watch';
export const resultKinds=['analysis','research','summary','photo_analyze'];
export type QuestionOptions={sources:Pick<ProjectSource,'id'|'kind'|'revision'>[];selected_sources:boolean;web_links?:string[];excluded?:{kind:string;id:string}[];previous_output?:string;format?:string;length?:'short'|'standard'|'detailed';purpose?:'analysis'|'research'};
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
/** A conversation of the project; `source` says whether Lumen reads it as a source. */
type Conversation=ProjectReference&{source:boolean};
const labels:Record<ResourceKind,string>={file:'Datei',note:'Notiz',conversation:'Gespräch',task:'Auftrag',project_task:'Aufgabe',folder:'Drive-Ordner',url:'Weblink'};

type Props={
 unavailable:(message:string)=>void;project:Project;links:ProjectReference[];hasMore:boolean;busy:boolean;editable:boolean;
 focus:string;setFocus:(value:string)=>void;question:string;setQuestion:(value:string)=>void;ask:(text?:string,options?:QuestionOptions)=>void;edit:()=>void;archive:()=>void;
 view:JournalView;setView:(value:JournalView)=>void;changeSource:ChangeSource;onSourcesDirty:(value:boolean)=>void;
 open:(ref:ProjectReference,output?:boolean)=>void;unlink:(ref:ProjectReference)=>void;relink:(ref:ProjectReference)=>void;more:()=>void;
 createdTask:(id:string)=>void;initialTask?:string;onTasksDirty:(value:boolean)=>void;tasksChanged:()=>void;
 openExternal?:(kind:'inbox'|'calendar'|'inbox_task',id:string)=>void;members:()=>void;
 chat:Task|null;changedChat:(task:Task)=>void;closeChat:()=>void;chatDirty:(value:boolean)=>void;
};
export function ProjectJournal(p:Props){
 const {project,links,busy,editable,question,setQuestion,focus,setFocus,view,setView,chat}=p;
 const [sources,setSources]=useState<ProjectSource[]>([]),[next,setNext]=useState<number|null>(null),[revision,setRevision]=useState(project.revision);
 // `selection` null reads all sources except `excluded`; a list names at most 20 chosen sources.
 const [selection,setSelection]=useState<string[]|null>(null),[excluded,setExcluded]=useState<string[]>([]),[loading,setLoading]=useState(true),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 const [format,setFormat]=useState('summary'),[length,setLength]=useState<'short'|'standard'|'detailed'>('standard'),[extra,setExtra]=useState(false);
 const [audioStyle,setAudioStyle]=useState('podcast');
 const [debateAudio,setDebateAudio]=useState(false);
 const [preview,setPreview]=useState<(Omit<ProjectSource,'link'>&{quote?:string})|null>(null),[content,setContent]=useState<{text:string;truncated?:boolean;content_status?:string}|null>(null),[previewError,setPreviewError]=useState('');
 const [convs,setConvs]=useState<Conversation[]>([]),[convNext,setConvNext]=useState<number|null>(null);
 const dialog=useRef<HTMLDialogElement>(null),sourceRequest=useRef<AbortController|null>(null),convRequest=useRef<AbortController|null>(null),prune=useRef(false);
 useEffect(()=>{const params=new URLSearchParams(location.search);if(params.has('watch_proposal')||params.has('watch'))setView('watch');else if(params.has('initiative'))setView('initiatives');},[project.id]);
 useEffect(()=>{
  const c=new AbortController();sourceRequest.current=c;setLoading(true);setError('');
  void api<{project:Project;items:ProjectSource[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources`,undefined,undefined,c.signal).then(r=>{
   if(c.signal.aborted)return;setSources(r.items);setNext(r.next_offset);setRevision(r.project.revision);
   if(prune.current){prune.current=false;setSelection(old=>old&&old.filter(k=>k.startsWith('url:')||r.items.some(s=>s.eligible&&sourceKey(s)===k)));}
  }).catch(e=>{if(!c.signal.aborted){if([401,403,404].includes(e.status)){setSources([]);p.unavailable(e.message);}else setError(e.message);}}).finally(()=>{if(!c.signal.aborted)setLoading(false);});
  return()=>c.abort();
 },[project.id,project.revision,retry]);
 // The conversation list is kept apart from the sources: removing one as a source keeps it listed.
 useEffect(()=>{
  const c=new AbortController();convRequest.current=c;
  void api<{items:Conversation[];next_offset:number|null}>(`/project-collections/${project.id}/conversations`,undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted){setConvs(r.items);setConvNext(r.next_offset);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
  return()=>c.abort();
 },[project.id,project.revision,retry]);
 async function moreConversations(){
  const c=convRequest.current;if(!c||c.signal.aborted||convNext===null)return;
  try{const r=await api<{items:Conversation[];next_offset:number|null}>(`/project-collections/${project.id}/conversations?offset=${convNext}`,undefined,undefined,c.signal);if(!c.signal.aborted){setConvs(old=>[...old,...r.items]);setConvNext(r.next_offset);}}
  catch(e){if(!c.signal.aborted)setError((e as Error).message);}
 }
 useEffect(()=>{let timer:ReturnType<typeof setTimeout>;const refresh=()=>{if(document.hidden)return;clearTimeout(timer);timer=setTimeout(()=>setRetry(n=>n+1),200);};window.addEventListener('lumen-project-files',refresh);window.addEventListener('focus',refresh);return()=>{clearTimeout(timer);window.removeEventListener('lumen-project-files',refresh);window.removeEventListener('focus',refresh);};},[]);
 useEffect(()=>{
  if(!preview){dialog.current?.close();return;}dialog.current?.showModal();setContent(null);setPreviewError('');
  const c=new AbortController();
  void api<{text:string;truncated?:boolean;content_status?:string}>(`/project-collections/${project.id}/source-preview`,{id:preview.id,kind:preview.kind,revision:preview.revision},undefined,c.signal).then(r=>{if(!c.signal.aborted)setContent(r);}).catch(e=>{if(!c.signal.aborted)setPreviewError(e.message);});
  return()=>c.abort();
 },[preview,project.id,project.revision,retry]);
 const excerpt=preview?.quote??'',at=excerpt&&content?.text?content.text.indexOf(excerpt):-1;
 useEffect(()=>{if(at>=0)dialog.current?.querySelector('mark')?.scrollIntoView({block:'center'});},[content,at]);
 const reads=(key:string)=>selection===null?!excluded.includes(excludeKey(key)):selection.includes(key);
 const chosen=sources.filter(s=>s.eligible&&reads(sourceKey(s)));
 // Web links are read from the page when Lumen needs them; the server keeps no copy.
 const webLinks=links.filter(r=>r.kind==='url'&&r.resource?.readable).map(r=>linkKey(r)),chosenLinks=webLinks.filter(reads),count=chosen.length+chosenLinks.length;
 const invalidSelection=selection!==null&&selection.some(k=>!webLinks.includes(k)&&!sources.some(s=>s.eligible&&sourceKey(s)===k));
 const options:QuestionOptions={sources:selection===null?[]:chosen.map(({id,kind,revision})=>({id,kind,revision})),selected_sources:selection!==null,...(selection!==null&&chosenLinks.length?{web_links:chosenLinks.map(k=>k.slice(4))}:{}),
  ...(selection===null&&excluded.length?{excluded:excluded.map(k=>({kind:k.slice(0,k.indexOf(':')),id:k.slice(k.indexOf(':')+1)}))}:{})};
 const more=next!==null?'+':'',reading=tr('Lumen liest {x} von {y} Quellen').replace('{x}',count+more).replace('{y}',sources.length+links.filter(r=>r.kind==='folder'||r.kind==='url').length+more);
 const conversations=convs.filter(r=>r.available);
 const results=[...convs,...links.filter(r=>r.kind!=='conversation')].map(r=>r.resource?.output?{...r,resource:{...r.resource,...r.resource.output}}:r).filter(r=>r.available&&['conversation','task','project_task'].includes(r.kind)&&resultKinds.includes(r.resource?.kind||''));
 const selectedFormat=formats.find(f=>f[0]===format)!;
 const showingOutput=view==='journal'&&!!chat?.project_context?.format;
 const ready=!busy&&!loading&&!invalidSelection;
 const outputReady=ready&&(format==='research'||count>0||next!==null);
 async function moreSources(){
  const c=sourceRequest.current;if(!c||c.signal.aborted||next===null||loading)return;setLoading(true);setError('');
  try{const r=await api<{project:Project;items:ProjectSource[];next_offset:number|null}>(`/project-collections/${project.id}/question-sources?offset=${next}`,undefined,undefined,c.signal);
   if(c.signal.aborted)return;if(r.project.revision!==revision){setRetry(n=>n+1);throw Error(tr('Quellen wurden geändert. Bitte Auswahl prüfen.'));}
   setSources(old=>[...old,...r.items]);setNext(r.next_offset);
  }catch(e){if(!c.signal.aborted)setError((e as Error).message);}finally{if(!c.signal.aborted)setLoading(false);}
 }
 // Unticking under "Alle" leaves a source out of all of them; there is no limit, Lumen reads only what it needs.
 function toggle(k:string){
  setError('');
  if(selection===null){const x=excludeKey(k);setExcluded(old=>old.includes(x)?old.filter(v=>v!==x):[...old,x]);return;}
  if(!selection.includes(k)&&selection.length>=20){setError(tr('Höchstens 20 Quellen gezielt auswählen. Für mehr „Alle“ wählen und einzelne abwählen.'));return;}
  setSelection(selection.includes(k)?selection.filter(v=>v!==k):[...selection,k]);
 }
 function submit(output=false){
  if(!ready||output&&!outputReady||selection!==null&&count>20)return;
  if(output)p.ask(focus.trim()||tr(selectedFormat[3]),{...options,format:format==='audio'?audioStyle:format==='debate'&&debateAudio?'debate_audio':format,length,purpose:format==='research'?'research':'analysis'});
  else p.ask(undefined,options);
 }
 function resource(ref:ProjectReference|Conversation){const conversation='source' in ref;return <div className="lpn-resource" key={ref.kind+ref.resource_id}><button disabled={busy||!ref.available} onClick={()=>p.open(ref,view==='results')}><MessageSquare size={16}/><span><strong>{ref.resource?.title||tr('Inhalt nicht mehr verfügbar')}</strong><small>{ref.resource?.format&&<>{tr(ref.resource.format==='podcast'?'Podcast':ref.resource.format==='debate_audio'?'Quellendebatte · Audio':formats.find(f=>f[0]===ref.resource?.format)?.[1]||ref.resource.format)} · </>}{tr(ref.resource?.state?states[ref.resource.state]||ref.resource.state:labels[ref.kind])}</small></span></button>
  {conversation?ref.source?<small className="lpn-is-source">{tr('Ist Quelle')}</small>:editable&&<button className="lpn-add-source" disabled={busy||!ref.available} onClick={()=>p.relink(ref)}>{tr('Als Quelle hinzufügen')}</button>
  :editable&&<button title={tr('Nur Zuordnung entfernen; Original behalten')} aria-label={tr('Zuordnung entfernen')} disabled={busy} onClick={()=>p.unlink(ref)}><X size={14}/></button>}</div>;}
 return <>
  <header className="lpc-heading"><div><small className="lpj-eyebrow">{tr('LUMEN PROJEKTE')}</small><h1>{project.title}</h1></div><details className="lpn-project-menu"><summary>{tr('Projekt verwalten')}</summary><div>{project.role==='manager'&&<button disabled={busy} onClick={p.members}>{tr('Projektmitglieder')}</button>}{project.role!=='reader'&&<><button disabled={busy||project.archived} onClick={p.edit}>{tr('Bearbeiten')}</button><button disabled={busy||!!question.trim()} onClick={p.archive}>{tr(project.archived?'Wiederherstellen':'In den Papierkorb')}</button></>}<button onClick={()=>setView('watch')}>{tr('Mitdenken')}</button></div></details></header>
  {project.archived&&<p className="muted">{tr('Im Papierkorb – Originalinhalte bleiben erhalten.')}</p>}
  <div className={view==='initiatives'?'lpn-layout lpi-wide':'lpn-layout'}>
   {view!=='initiatives'&&<ProjectSources sources={sources} links={links} more={next!==null} loading={loading} busy={busy} editable={editable}
    selection={selection} excluded={excluded} all={()=>{setSelection(null);setExcluded([]);}} none={()=>{setSelection([]);setExcluded([]);}} toggle={toggle} reading={reading} error={error} invalid={invalidSelection} onDirty={p.onSourcesDirty}
    change={async(path,body,remove)=>{await p.changeSource(path,body,remove);prune.current=true;}} preview={setPreview} open={p.open}
    loadMore={()=>void moreSources()} retry={()=>setRetry(n=>n+1)} repair={()=>setSelection([...chosen.map(sourceKey),...chosenLinks])}/>}
   <div className="lpn-main"><nav className="lpj-tabs" aria-label={tr('Projektansichten')}>{([['journal','Gespräch'],['results','Ausarbeitungen'],['tasks','Aufgaben'],['initiatives','Vorhaben']] as const).map(([id,title])=><button key={id} aria-current={(showingOutput?'results':view)===id?'page':undefined} onClick={()=>{if(showingOutput&&id!=='tasks')p.closeChat();setView(id);}}>{tr(title)}</button>)}{view==='watch'&&<button aria-current="page">{tr('Mitdenken')}</button>}</nav>
    {view==='initiatives'?<ProjectInitiatives projectId={project.id} projectTitle={project.title} initial={new URLSearchParams(location.search).get('initiative')||undefined}/>:view==='tasks'?<ProjectTasks project={project} initialTask={p.initialTask} onDirty={p.onTasksDirty} changed={p.tasksChanged}/>:view==='watch'?<ProjectAttention plan={text=>p.ask(text,options)} projectId={project.id} disabled={!editable} onDirty={p.onTasksDirty} createdTask={p.createdTask} openExternal={p.openExternal} openFile={id=>p.open({kind:'file',resource_id:id,available:true,resource:{id,title:''}})} openNote={id=>p.open({kind:'note',resource_id:id,available:true,resource:{id,title:''}})} openProjectTask={id=>p.open({kind:'project_task',resource_id:id,available:true,resource:{id,title:'',kind:'manual'}})}/>:view==='results'?<section aria-label={tr('Ausarbeitungen')} className="lpn-studio"><div className="lpn-intro"><small className="lpj-eyebrow">{tr('AUS DEINEN QUELLEN')}</small><h2>{tr('Was möchtest du daraus machen?')}</h2><p>{tr('Zusammenfassen, vergleichen oder neue Zusammenhänge entdecken. Jede Ausarbeitung bleibt mit ihren Quellen im Projekt.')}</p></div>
      <div className="lpn-formats">{formats.filter((_,i)=>extra||i<13).map(([id,title,description])=>{const Icon=formatIcons[id as keyof typeof formatIcons]??Sparkles;return <button key={id} aria-pressed={format===id} onClick={()=>setFormat(id)}><Icon size={19}/><strong>{tr(title)}</strong><small>{tr(description)}</small></button>;})}</div><button className="lpn-more" aria-expanded={extra} onClick={()=>setExtra(!extra)}>{tr(extra?'Weniger Formate':'Weitere Formate')}<ChevronDown size={15}/></button>
      <form className="lpn-output-form" onSubmit={e=>{e.preventDefault();submit(true);}}><label>{tr('Worauf soll Lumen achten?')}<textarea rows={3} required={format==='research'} maxLength={11000} value={focus} onChange={e=>setFocus(e.target.value)} placeholder={tr(selectedFormat[3])}/></label><div>{format==='audio'&&<label>{tr('Ausgabe')}<select value={audioStyle} onChange={e=>setAudioStyle(e.target.value)}><option value="podcast">{tr('Podcast mit zwei Stimmen')}</option><option value="audio">{tr('Überblick mit einer Stimme')}</option></select></label>}{format==='debate'&&<label>{tr('Ausgabe')}<select value={debateAudio?'audio':'text'} onChange={e=>setDebateAudio(e.target.value==='audio')}><option value="text">{tr('Text')}</option><option value="audio">{tr('Audio mit Transkript')}</option></select></label>}<label>{tr('Umfang')}<select value={length} onChange={e=>setLength(e.target.value as typeof length)}><option value="short">{tr('Kurz')}</option><option value="standard">{tr('Ausgewogen')}</option><option value="detailed">{tr('Ausführlich')}</option></select></label><span className="muted">{reading}</span><button className="primary" disabled={!outputReady||!editable}>{tr(busy?'Wird gestartet …':selectedFormat[1]+' erstellen')}</button></div></form>
      {!outputReady&&ready&&<p className="lpn-caption">{tr('Wähle mindestens eine freigegebene Quelle für die Ausarbeitung.')}</p>}
      {(['audio','video'].includes(format)||(format==='debate'&&debateAudio))&&<p className="lpn-caption">{tr('Lumen erstellt eine vertonte Datei auf dem Server. Je nach Umfang kann das mehrere Minuten dauern.')} <a href="/?app=media">{tr('Sprachausgabe in Audio Studio einrichten')}</a></p>}
      <h3>{tr('Im Projekt gespeichert')}</h3>{results.map(resource)}{!results.length&&<p className="muted">{tr('Deine erste Ausarbeitung erscheint hier automatisch.')}</p>}{(p.hasMore||convNext!==null)&&<button disabled={busy} onClick={()=>{if(p.hasMore)p.more();void moreConversations();}}>{tr('Weitere Inhalte')}</button>}
    </section>:<section className="lpn-conversation" aria-label={tr('Mit dem Projekt sprechen')}>
      {chat?<ProjectConversation task={chat} changed={p.changedChat} close={()=>{p.closeChat();if(chat.project_context?.format)setView('results');}} dirty={p.chatDirty} project={project} createdTask={p.createdTask} research={topic=>{p.closeChat();setFormat('research');setFocus(topic);setView('results');}} previewSource={source=>setPreview({...source,title:sources.find(s=>s.id===source.id&&s.kind===source.kind)?.title||tr('Quelle'),eligible:true,reason:''})} regenerate={()=>{if(!ready)return;const output=chat.project_context?.format;p.ask(output?tr("Erstelle diese Ausarbeitung mit dem aktuellen ausgewählten Quellenstand neu."):tr("Prüfe und aktualisiere die bisherige Antwort anhand des aktuellen ausgewählten Quellenstands."),{...options,...(output?{format:output,...(output==='living'?{previous_output:chat.id}:{}),length:chat.project_context?.length,purpose:output==='research'?'research':'analysis'}:{})});}}/>:<><div className="lpn-intro"><small className="lpj-eyebrow">{tr('DEIN PROJEKT VERSTEHEN')}</small><h2>{tr('Was möchtest du herausfinden?')}</h2><p>{project.notes||tr('Frag Lumen nach deinen Quellen. Aussagen bleiben mit ihren Belegen nachvollziehbar.')}</p></div>
      <form className="lpj-composer" onSubmit={e=>{e.preventDefault();submit();}}><label className="sr-only" htmlFor="project-question">{tr('Frage zum Projekt')}</label><textarea id="project-question" rows={3} maxLength={12000} disabled={busy} value={question} onChange={e=>setQuestion(e.target.value)} placeholder={tr('Frag etwas zu deinen Quellen …')} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();submit();}}}/><div><small>{reading}</small><button className="primary" disabled={!ready||!question.trim()} type="submit"><ArrowUp size={16}/>{tr(busy?'Wird gesendet …':'Senden')}</button></div></form>
      <div className="lpn-suggestions">{['Was sind die wichtigsten Erkenntnisse?','Wo widersprechen sich die Quellen?','Welche Fragen bleiben offen?'].map(text=><button key={text} disabled={!ready} onClick={()=>p.ask(tr(text),options)}>{tr(text)}</button>)}</div><h3>{tr('Bisherige Gespräche')}</h3>{conversations.map(resource)}{!conversations.length&&<p className="muted">{tr('Hier beginnt dein erstes Gespräch zu diesem Projekt.')}</p>}{convNext!==null&&<button disabled={busy} onClick={()=>void moreConversations()}>{tr('Weitere Gespräche laden')}</button>}</>}
    </section>}
   </div>
  </div>
  <dialog ref={dialog} className="lp-editor lpn-preview" aria-label={tr('Quelle ansehen')} onCancel={()=>setPreview(null)}><header><h2>{preview?.title}</h2><button aria-label={tr('Schließen')} onClick={()=>setPreview(null)}><X size={18}/></button></header><p className="muted">{preview&&tr(labels[preview.kind])} · {tr('Version')} {preview?.revision}</p>{previewError?<p className="error" role="alert">{previewError}</p>:content?<><pre>{at>=0?<>{content.text.slice(0,at)}<mark>{excerpt}</mark>{content.text.slice(at+excerpt.length)}</>:content.text||tr('Kein Textinhalt. Öffne das Original, um die Datei anzusehen.')}</pre>{content.truncated&&<p>{tr('Die Vorschau zeigt einen Ausschnitt.')}</p>}{content.content_status==='metadata_only'&&<p>{tr('Bisher wurden nur Dateieigenschaften gelesen.')}</p>}</>:<p role="status">{tr('Quelle wird gelesen …')}</p>}{preview&&<button disabled={isDesktopPresentation()&&preview.kind!=='conversation'} title={isDesktopPresentation()?tr('Die Quellenvorschau ist hier verfügbar. Das Original öffnest du in der passenden Lumen-App.'):undefined} onClick={()=>{p.open({kind:preview.kind,resource_id:preview.id,available:true,resource:{id:preview.id,title:preview.title||'',revision:preview.revision}});setPreview(null);}}><Link size={15}/>{tr('Original öffnen')}</button>}<button onClick={()=>setPreview(null)}><Check size={15}/>{tr('Fertig')}</button></dialog>
 </>;
}
