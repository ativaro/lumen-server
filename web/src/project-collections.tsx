import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, FolderOpen, Plus, Search, X } from "lucide-react";
import { api, type Task } from "./api";
import { tr, locale } from "./i18n";
import { PageTitle } from "./ui";
import "./projects.css";
import "./project-collections.css";
import { ProjectJournal, projectResourceKinds, type QuestionOptions, type JournalView } from "./project-journal";
import { ProjectMembers } from "./project-members";
import { ProjectTrash } from "./project-trash";
import {isDesktopPresentation} from "./app-routes";

export type Project = { id: string; title: string; notes: string; archived: boolean; revision: number; role: string; updated?: string };
export type ResourceKind = "file" | "note" | "conversation" | "task" | "project_task" | "folder" | "url";
type Resource = { output?:Pick<Resource,"id"|"title"|"kind"|"format"|"state">;id: string; title: string; url?: string; kind?: string; task_kind?: string; format?:string; archived?: boolean; state?: string; done?: boolean; revision?: number };
export type ProjectReference = { created?: string; kind: ResourceKind; resource_id: string; available: boolean; resource: Resource | null };
type Detail = { project: Project; links: ProjectReference[]; next_offset: number | null };
type Page<T> = { items: T[]; next_offset: number | null };
const names: Record<ResourceKind, string> = { file: "Datei", note: "Notiz", conversation: "Gespräch", task: "Auftrag", project_task: "Geplante Aufgabe", folder:"Drive-Ordner", url:"Weblink" };

export function ProjectCollections({ initialId, initialTask, onSelect, onDirty, openResource }: {
  initialId?: string; initialTask?:string; onSelect: (id: string) => void; onDirty: (dirty: boolean) => void;
  openResource: (kind: ResourceKind|"inbox"|"calendar"|"inbox_task", id: string) => Promise<void>;
}) {
  const embedded=isDesktopPresentation();
  const [chat,setChat]=useState<Task|null>(null),[chatDirty,setChatDirty]=useState(false);
  const updateChat=useCallback((next:Task)=>setChat(current=>current?.id===next.id&&current.revision>next.revision?current:next),[]);
  const questionRequest = useRef<{project:string;question:string;id:string}|null>(null);
  const [trash, setTrash] = useState<Project | null>(null);
  const [question,setQuestion] = useState(""),[outputFocus,setOutputFocus]=useState("");
  const [view,setView] = useState<JournalView>(initialTask?"tasks":"journal");
  const [taskFocus,setTaskFocus]=useState(initialTask),[tasksDirty,setTasksDirty]=useState(false);
  const [members,setMembers] = useState(false),[membersDirty,setMembersDirty] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]), [next, setNext] = useState<number | null>(null);
  const [selected, setSelected] = useState(initialId || ""), [data, setData] = useState<Detail | null>(null);
  const [query, setQuery] = useState(""), [archived, setArchived] = useState(false);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [refresh, setRefresh] = useState(0);
  const [draft, setDraft] = useState<Project | null>(null), [creating, setCreating] = useState(false);
  const [picking, setPicking] = useState(false), [kind, setKind] = useState<ResourceKind>("file"), [term, setTerm] = useState("");
  const [webLink,setWebLink] = useState({id:crypto.randomUUID(),title:"",url:""});
  const [folder,setFolder] = useState<Resource|null>(null),[folderFiles,setFolderFiles] = useState<{id:string;title:string;revision:number;reason:string}[]>([]),[folderNext,setFolderNext] = useState<number|null>(null);
  const folderDialog=useRef<HTMLDialogElement>(null),folderRequest=useRef<AbortController|null>(null);
  const [resources, setResources] = useState<Resource[]>([]), [resourceNext, setResourceNext] = useState<number | null>(null);
  const editor = useRef<HTMLDialogElement>(null), picker = useRef<HTMLDialogElement>(null);
  const listRequest = useRef<AbortController | null>(null), detailRequest = useRef<AbortController | null>(null), resourceRequest = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(true), [searching, setSearching] = useState(false);
  const writable = !!data && data.project.role !== "reader";
  const editable = writable && !data?.project.archived;
  const unavailable=useCallback((message:string)=>{setData(null);setChat(null);setMembers(false);setPicking(false);setTrash(null);setProjects(rows=>rows.filter(row=>row.id!==selected));setError(message);},[selected]);

  useEffect(() => { setSelected(initialId || ""); }, [initialId]);
  useEffect(() => { onDirty(Boolean(draft || tasksDirty || chatDirty || question.trim() || outputFocus.trim() || membersDirty || picking&&kind==="url"&&(webLink.title||webLink.url))); return () => onDirty(false); }, [draft, tasksDirty, chatDirty, question, outputFocus, membersDirty, picking, kind, webLink, onDirty]);
  useEffect(() => { setQuestion(""); setOutputFocus(""); setChat(null); setView(initialTask?"tasks":"journal"); setTaskFocus(initialTask); setTrash(null); setFolder(null); setPicking(false); setWebLink({id:crypto.randomUUID(),title:"",url:""}); }, [selected,initialTask]);
  useEffect(()=>{
    const params=new URLSearchParams(location.search),output=params.get('output');
    if(!selected || selected!==params.get('project') || !output)return;
    const request=new AbortController();
    void api<Task>('/tasks/'+encodeURIComponent(output),undefined,undefined,request.signal).then(turn=>{
      if(!request.signal.aborted && turn.project_context?.id===selected && turn.project_context.format){setChat(turn);setView('journal');}
    }).catch(e=>{if(!request.signal.aborted)setError(e.message);});
    return()=>request.abort();
  },[selected]);
  useEffect(()=>{
    if(!folder){folderDialog.current?.close();return;}
    folderDialog.current?.showModal();setFolderFiles([]);setFolderNext(null);
    const controller=new AbortController();folderRequest.current=controller;
    void api<{items:typeof folderFiles;next_offset:number|null}>(`/context/folders/${folder.id}/sources?revision=${folder.revision}`,undefined,undefined,controller.signal).then(value=>{if(!controller.signal.aborted){setFolderFiles(value.items);setFolderNext(value.next_offset);}}).catch(error=>{if(!controller.signal.aborted)setError(error.message);});
    return()=>controller.abort();
  },[folder]);
  useEffect(() => { if (draft) editor.current?.showModal(); else editor.current?.close(); }, [Boolean(draft)]);
  useEffect(() => { if (picking) picker.current?.showModal(); else picker.current?.close(); }, [picking]);
  useEffect(() => {
    const controller = new AbortController(); listRequest.current = controller; setLoading(true); setNext(null);
    const timer = setTimeout(() => { void api<Page<Project>>("/project-collections?query=" + encodeURIComponent(query), undefined, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) { setProjects(result.items); setNext(result.next_offset); }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); }).finally(() => { if (!controller.signal.aborted) setLoading(false); }); }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [query, refresh]);
  useEffect(() => {
    setData(current=>current?.project.id===selected?current:null); if (!selected) return;
    const controller = new AbortController(); detailRequest.current = controller;
    void api<Detail>("/project-collections/" + selected, undefined, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) setData(result);
    }).catch(e => { if (!controller.signal.aborted) {if([401,403,404].includes(e.status))unavailable(e.message);else setError(e.message);} });
    return () => controller.abort();
  }, [selected, refresh, unavailable]);
  useEffect(() => {
    if (!picking) return;
    const controller = new AbortController(); resourceRequest.current = controller; setSearching(true); setResources([]); setResourceNext(null);
    const timer = setTimeout(() => { void api<Page<Resource>>(`/project-collections/resources/search?kind=${kind}&category=all&query=${encodeURIComponent(term)}`, undefined, undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) { setResources(result.items); setResourceNext(result.next_offset); }
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); }).finally(() => { if (!controller.signal.aborted) setSearching(false); }); }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [picking, kind, term]);

  async function action(fn: () => Promise<void>) {
    if (busy) return; setBusy(true); setError("");
    try { await fn(); } catch (e) { if ((e as Error).name !== "AbortError") setError((e as Error).message); } finally { setBusy(false); }
  }
  async function moreProjects() {
    const request = listRequest.current;
    if (!request || request.signal.aborted || next === null) return;
    const result = await api<Page<Project>>(`/project-collections?query=${encodeURIComponent(query)}&offset=${next}`, undefined, undefined, request.signal);
    if (!request.signal.aborted) { setProjects(old => [...old, ...result.items]); setNext(result.next_offset); }
  }
  async function moreLinks() {
    const request = detailRequest.current;
    if (!request || request.signal.aborted || !data || data.next_offset === null) return;
    const result = await api<Detail>(`/project-collections/${selected}?offset=${data.next_offset}`, undefined, undefined, request.signal);
    if (request.signal.aborted) return;
    if (result.project.revision !== data.project.revision) { setRefresh(x => x + 1); return; }
    setData(old => old?.project.id === result.project.id ? { ...result, links: [...old.links, ...result.links] } : old);
  }
  async function moreResources() {
    const request = resourceRequest.current;
    if (!request || request.signal.aborted || resourceNext === null) return;
    const result = await api<Page<Resource>>(`/project-collections/resources/search?kind=${kind}&category=all&query=${encodeURIComponent(term)}&offset=${resourceNext}`, undefined, undefined, request.signal);
    if (!request.signal.aborted) { setResources(old => [...old, ...result.items]); setResourceNext(result.next_offset); }
  }
  function refreshTasks() {
    if(!data)return;
    const request=detailRequest.current;
    void api<Detail>("/project-collections/"+data.project.id).then(fresh=>{
      if(request===detailRequest.current&&!request?.signal.aborted)setData(fresh);
    }).catch(e=>{if(request===detailRequest.current&&!request?.signal.aborted)setError(e.message);});
  }
  async function sendQuestion(override?:string,options?:QuestionOptions) {
    if(!data||busy||!(override??question).trim())return;
    const request=detailRequest.current, project=data.project, text=(override??question).trim();
    const signature=JSON.stringify({text,options});
    let submission=questionRequest.current;
    if(!submission||submission.project!==project.id||submission.question!==signature) {
      submission={project:project.id,question:signature,id:crypto.randomUUID()};questionRequest.current=submission;
    }
    setBusy(true);setError("");
    try {
      const result=await api<{task:Task;linked:boolean}>(`/project-collections/${project.id}/questions`,{request_id:submission.id,revision:project.revision,question:text,project_chat:true,sources:[],...options});
      if(request!==detailRequest.current||request?.signal.aborted)return;
      if(result.task.project_context)setData(current=>current?.project.id===project.id?{...current,project:{...current.project,revision:result.task.project_context!.revision}}:current);
      refreshTasks();
      setQuestion("");if(options?.format)setOutputFocus("");questionRequest.current=null;setChat(result.task);setView("journal");
    }catch(error){if(request===detailRequest.current&&!request?.signal.aborted)setError((error as Error).message);}
    finally{setBusy(false);}
  }
  async function save() {
    if (!draft) return;
    const saved = await api<Project>("/project-collections" + (creating ? "" : "/" + draft.id), creating
      ? { id: draft.id, title: draft.title, notes: draft.notes }
      : { revision: draft.revision, title: draft.title, notes: draft.notes, archived: draft.archived }, creating ? "POST" : "PUT");
    setSelected(saved.id); onSelect(saved.id); setDraft(null); setRefresh(x => x + 1);
  }
  async function archiveProject() {
    if (!trash) return;
    const request = detailRequest.current;
    try {
      await api<Project>("/project-collections/" + trash.id, {
        revision: trash.revision, title: trash.title, notes: trash.notes, archived: !trash.archived,
      }, "PUT");
    } catch (error) {
      if (request === detailRequest.current && !request?.signal.aborted) throw error;
      return;
    }
    if (request !== detailRequest.current || request?.signal.aborted) return;
    setTrash(null); setRefresh(x => x + 1);
  }
  async function changeLink(ref: Pick<ProjectReference, "kind" | "resource_id">, remove = false) {
    if (!data) return;
    if (!remove && (!picking || !editable || !projectResourceKinds.includes(ref.kind) ||
      !resources.some(r => r.id === ref.resource_id && r.kind === ref.kind))) return;
    await api(`/project-collections/${data.project.id}/links`, { revision: data.project.revision, kind: ref.kind, resource_id: ref.resource_id }, remove ? "DELETE" : "POST");
    setPicking(false); setRefresh(x => x + 1);
  }
  function openReference(ref: ProjectReference,output=false) {
    if((tasksDirty||chatDirty)&&!confirm(tr("Ungespeicherte Änderungen verwerfen?")))return;
    if(ref.kind==="project_task"&&ref.resource?.kind==="manual"){setTaskFocus(ref.resource_id);setView("tasks");return;}
    if (!ref.available || !ref.resource || embedded&&!["project_task","conversation","folder"].includes(ref.kind)) return;
    if(ref.kind==="conversation") { void action(async()=>{setChat(await api<Task>(output&&ref.resource?.output?"/tasks/"+ref.resource.output.id:"/conversations/"+ref.resource_id));setView("journal");}); }
    else if (ref.kind === "folder") setFolder(ref.resource);
    else if(ref.kind === "url" && /^https?:\/\//.test(ref.resource.url||""))window.open(ref.resource.url,"_blank","noopener,noreferrer");
    else if (ref.kind !== "url") {
      const id = ref.kind === "file" ? ref.resource.id : ref.resource_id;
      void action(() => openResource(ref.kind, id));
    }
  }
  async function addWebLink() {
    if(!data)return;
    const request=detailRequest.current;
    try { await api(`/project-collections/${data.project.id}/web-links`,{...webLink,revision:data.project.revision}); }
    catch(error){if(request===detailRequest.current&&!request?.signal.aborted)throw error;return;}
    if(request!==detailRequest.current||request?.signal.aborted)return;
    setWebLink({id:crypto.randomUUID(),title:"",url:""});setPicking(false);setRefresh(value=>value+1);
  }
  async function moreFolderFiles(){
    const request=folderRequest.current;if(!folder||folderNext===null||!request||request.signal.aborted)return;
    const value=await api<{items:typeof folderFiles;next_offset:number|null}>(`/context/folders/${folder.id}/sources?revision=${folder.revision}&offset=${folderNext}`,undefined,undefined,request.signal);
    if(!request.signal.aborted){setFolderFiles(old=>[...old,...value.items]);setFolderNext(value.next_offset);}
  }
  function closeEditor() { if (!busy && confirm(tr("Ungespeicherte Änderungen verwerfen?"))) setDraft(null); }

  function selectProject(id: string) {
    if ((question.trim()||outputFocus.trim()||chatDirty||tasksDirty) && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    setSelected(id); onSelect(id); setError("");
  }
  const visible = projects.filter(p => p.archived === archived);
  const updated = (value?: string) => value && Number.isFinite(Date.parse(value))
    ? new Date(value).toLocaleDateString(locale(), { day:"2-digit", month:"2-digit", year:"numeric" }) : "";

  return <div className="lp-page lpc-page">
    {!selected&&<><PageTitle title={tr("Lumen Projekte")} eyebrow={tr("ALLES, WAS ZUSAMMENGEHÖRT")}>
      <button className="primary" disabled={busy||tasksDirty} onClick={() => { setCreating(true); setDraft({ id: crypto.randomUUID(), title: "", notes: "", revision: 1, archived: false, role: "manager" }); }}><Plus size={17}/>{tr("Neues Projekt")}</button>
    </PageTitle>
    <p className="lp-subtitle">{tr("Ein Ort für deine Quellen, Gespräche und nächsten Schritte.")}</p></>}
    {error && <p role="alert" className="error">{error}<button onClick={() => { setError(""); setRefresh(x => x + 1); }}>{tr("Erneut laden")}</button></p>}
    {!selected ? <section className="lpc-overview" aria-label={tr("Projektübersicht")}>
      <div className="lpc-toolbar">
        <label className="lp-search"><Search size={18}/><input type="search" aria-label={tr("Projekte suchen")} placeholder={tr("Projekte suchen …")} value={query} onChange={e => setQuery(e.target.value)}/></label>
        <div className="lpc-filters" aria-label={tr("Projektfilter")}>
          <button aria-pressed={!archived} onClick={() => setArchived(false)}>{tr("Aktiv")}</button>
          <button aria-pressed={archived} onClick={() => setArchived(true)}>{tr("Papierkorb")}</button>
        </div>
      </div>
      {loading && <p className="muted" role="status">{tr("Projekte werden geladen …")}</p>}
      <nav className="lpc-cards" aria-label={tr("Projekt auswählen")}>
        {visible.map(p => <button key={p.id} className="lpc-project-card" aria-label={p.title} onClick={() => selectProject(p.id)}>
          <span className="lpc-card-top"><span className="lpc-project-icon"><FolderOpen size={21}/></span><time dateTime={p.updated}>{updated(p.updated)}</time></span>
          <strong>{p.title}</strong><span className="lpc-card-description">{p.notes || tr("Quellen, Gespräche und Aufgaben an einem Ort sammeln.")}</span>
          <span className="lpc-card-footer"><span>{tr(p.archived ? "Im Papierkorb" : "Projekt öffnen")}</span><ArrowRight size={17}/></span>
        </button>)}
      </nav>
      {!loading && !visible.length && <p className="lpc-empty">{tr(archived ? "Der Projektpapierkorb ist leer." : query ? "Keine passenden Projekte gefunden." : "Lege dein erstes Projekt an und sammle alles, was dazugehört.")}</p>}
      {next !== null && <button disabled={busy || loading} onClick={() => void action(moreProjects)}>{tr("Weitere Projekte")}</button>}
      {!!visible.length && <section className="lpc-recent" aria-label={tr("Zuletzt bearbeitet")}>
        <header><h2>{tr("Zuletzt bearbeitet")}</h2><span>{tr("Deine Projekte im Blick")}</span></header>
        {visible.slice(0,3).map(p => <button key={p.id} onClick={() => selectProject(p.id)}><FolderOpen size={18}/><span><strong>{p.title}</strong><small>{tr("Projekt öffnen")}</small></span><time dateTime={p.updated}>{updated(p.updated)}</time><ArrowRight size={16}/></button>)}
      </section>}
    </section> : <div className="lpc-detail">
      <button className="lpc-back" onClick={() => selectProject("")}><ArrowLeft size={17}/>{tr("Alle Projekte")}</button>
      <article aria-label={tr("Projektinhalt")}>
        {!data ? <p className="muted">{tr(error ? "Projekt konnte nicht geladen werden." : "Projekt wird geladen …")}</p> : <>
          {<ProjectJournal key={data.project.id} project={data.project} unavailable={unavailable} links={data.links} hasMore={data.next_offset !== null}
            busy={busy||tasksDirty} editable={editable} question={question} setQuestion={setQuestion} focus={outputFocus} setFocus={setOutputFocus} view={view} setView={next=>{if((tasksDirty||chatDirty)&&!confirm(tr("Ungespeicherte Änderungen verwerfen?")))return;setView(next);}}
            createdTask={id=>{setTasksDirty(false);setTaskFocus(id);setView("tasks");refreshTasks();}} members={()=>setMembers(true)} initialTask={taskFocus} onTasksDirty={setTasksDirty} tasksChanged={refreshTasks}
            ask={(text,options) => void sendQuestion(text,options)}
            chat={chat} changedChat={updateChat} chatDirty={setChatDirty} closeChat={()=>{setChat(null);setRefresh(value=>value+1);}}
            edit={() => { setCreating(false); setDraft({...data.project}); }}
            archive={() => { setError(""); setTrash({...data.project}); }}
            pick={nextKind => { resourceRequest.current?.abort(); setResources([]); setResourceNext(null); setKind(nextKind ?? "file"); setTerm(""); setSearching(true); setPicking(true); }}
            openExternal={(kind,id)=>{if(!tasksDirty||confirm(tr("Ungespeicherte Änderungen verwerfen?")))void action(()=>openResource(kind,id));}}
            open={openReference}
            unlink={ref => void action(() => changeLink(ref,true))} more={() => void action(moreLinks)}/>}

        </>}
      </article>
    </div>}
    {members && <ProjectMembers projectId={selected} close={()=>setMembers(false)} changed={()=>setRefresh(x=>x+1)} onDirty={setMembersDirty}/>}
    <dialog ref={editor} className="lp-editor" aria-label={tr(creating ? "Neues Projekt" : "Projekt bearbeiten")} onCancel={e => { e.preventDefault(); closeEditor(); }}>
      {draft && <form onSubmit={e => { e.preventDefault(); void action(save); }}><header><h2>{tr(creating ? "Neues Projekt" : "Projekt bearbeiten")}</h2></header>
        <label>{tr("Name")}<input autoFocus required maxLength={160} value={draft.title} disabled={busy} onChange={e => setDraft({ ...draft, title:e.target.value })}/></label>
        <label>{tr("Notizen")}<textarea rows={8} maxLength={12000} value={draft.notes} disabled={busy} onChange={e => setDraft({ ...draft, notes:e.target.value })}/></label>
        {error && <p role="alert" className="error">{error}{!creating && <button type="button" disabled={busy} onClick={() => {
          if (confirm(tr("Ungespeicherte Änderungen verwerfen?"))) void action(async () => {
            const latest = await api<Detail>("/project-collections/" + draft.id); setDraft(latest.project); setRefresh(x => x + 1);
          });
        }}>{tr("Aktuelle Fassung laden")}</button>}</p>}
        <footer className="lp-editor-actions"><button type="button" disabled={busy} onClick={closeEditor}>{tr("Abbrechen")}</button><button disabled={busy || !draft.title.trim()}>{tr("Speichern")}</button></footer>
      </form>}
    </dialog>
    <ProjectTrash open={!!trash} restoring={!!trash?.archived} title={trash?.title || ""} busy={busy} error={error}
      cancel={() => setTrash(null)} submit={() => void action(archiveProject)}/>
    <dialog ref={picker} className="lp-editor" aria-label={tr("Inhalt zuordnen")} onCancel={e => { if (busy) e.preventDefault(); else setPicking(false); }}>
      <div className="lp-detail-body"><header className="lpc-heading"><h2>{tr("Inhalt zuordnen")}</h2><button disabled={busy} aria-label={tr("Schließen")} onClick={() => setPicking(false)}><X size={18}/></button></header>
        <label>{tr("Art")}<select value={kind} disabled={busy} onChange={e => { resourceRequest.current?.abort(); setResources([]); setResourceNext(null); setSearching(true); setKind(e.target.value as ResourceKind); }}>{projectResourceKinds.map(key => <option key={key} value={key}>{tr(names[key])}</option>)}</select></label>
        {kind==="url"&&<form onSubmit={event=>{event.preventDefault();void action(addWebLink);}}>
          <label>{tr("Titel")}<input required maxLength={200} value={webLink.title} onChange={event=>setWebLink(old=>({...old,title:event.target.value}))}/></label>
          <label>URL<input type="url" required maxLength={4096} value={webLink.url} onChange={event=>setWebLink(old=>({...old,url:event.target.value}))}/></label>
          <p className="muted">{tr("Der Link wird gespeichert. Sein Inhalt wird dabei nicht geladen oder als KI-Quelle gelesen.")}</p>
          <button disabled={busy||!webLink.title.trim()||!webLink.url} type="submit">{tr("Weblink hinzufügen")}</button>
        </form>}
        <input type="search" aria-label={tr("Inhalte suchen")} placeholder={tr("Inhalte suchen …")} value={term} onChange={e => setTerm(e.target.value)}/>
        {error && <p role="alert" className="error">{error}</p>}
        {resources.filter(r => r.kind === kind).map(resource => <button className="lp-resource" key={resource.id} disabled={busy || data?.links.some(ref => ref.kind === kind && (ref.kind === "file" ? ref.resource?.id : ref.resource_id) === resource.id)} onClick={() => void action(() => changeLink({kind, resource_id:resource.id}))}><Plus size={16}/><span>{resource.title}</span></button>)}
        {searching && <p className="muted" role="status">{tr("Inhalte werden gesucht …")}</p>}
        {!searching && !resources.length && <p className="muted">{tr("Keine passenden Inhalte gefunden.")}</p>}
        {resourceNext !== null && <button disabled={busy || searching} onClick={() => void action(moreResources)}>{tr("Weitere Inhalte")}</button>}
      </div>
    </dialog>
    <dialog ref={folderDialog} className="lp-editor" aria-label={tr("Verknüpfter Drive-Ordner")} onCancel={()=>setFolder(null)}>
      <form onSubmit={event=>event.preventDefault()}>
      <h2>{folder?.title}</h2><p>{tr("Der Ordner bleibt verknüpft. Neue Dateien erscheinen bei der nächsten Quellenwahl; für jede Frage wählst du die Dateien ausdrücklich aus.")}</p>
      {error&&<p className="error" role="alert">{error}</p>}
      {folderFiles.map(file=><button type="button" className="lp-resource" key={file.id} onClick={()=>void action(()=>openResource("file",file.id))}><span>{file.title}<small>{tr(file.reason||"Als Quelle verfügbar")}</small></span></button>)}
      {folderNext!==null&&<button type="button" disabled={busy} onClick={()=>void action(moreFolderFiles)}>{tr("Weitere Inhalte")}</button>}
      <footer className="lp-editor-actions"><button type="button" onClick={()=>setFolder(null)}>{tr("Schließen")}</button></footer>
      </form>
    </dialog>
  </div>;
}
