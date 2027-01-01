import { accountFetch } from "./account-request.ts";
import { useEffect, useState, useRef } from "react";
import { Headphones, Upload, RefreshCw, Plus, Save, Trash2, RotateCcw, Mic, SlidersHorizontal, FileText, ArrowRight, ArrowLeft, Check, X } from "lucide-react";
import { api, csrf, states, type Task, needsAI } from "./api";
import { ConnectAI, ProviderNote } from "./conversations";
import { ContextPicker, type Attachment } from "./context-picker";
import { Recorder } from "./recorder";
import { locale, uiLanguage, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import { CodeTaskDetails } from "./code-task-details";
import { audioImport } from "./media-import";
import { AudioTranscript, audioSegments, RECORD_TEXT, type AudioClock } from "./audio-transcript";
import { uploadDrive } from "./drive-upload";
import { AudioPlayer } from "./audio-player";
import { AudioProcessing, type Processing } from "./media-processing";
import { Answer } from "./answer";
import { AudioLinks } from "./audio-links";
import { InChat } from "./chat-links";
import { AudioVoices } from "./audio-voices";
import {usePurge} from "./purge";
import "./media.css";

type Recording = { id: string; name: string; mime: string; size: number; created?:string };
type AudioRecord = {id:string;title:string;mode:"meeting"|"radio";revision:number;archived:boolean;text:string;attachments:Attachment[];recording:string|null;updated?:string};
const ended=(task:Task)=>["completed","failed","cancelled","interrupted"].includes(task.state);
const stem=(name:string)=>name.replace(/\.[^.]+$/,"").slice(0,200);
const day=(value?:string)=>value&&<time>{new Date(value).toLocaleDateString(locale(),{day:"2-digit",month:"2-digit"})}</time>;
/** The longest text the voice reads in one go, as the server takes it (`audio.rs`). */
const SPOKEN = 18000;

export function Media({
  canCreate,
  admin,
  onDirty,
  openTask,
  embedded = false,
  account,
  initialRecord,
  initialSeek,
}: {
  account: string;
  canCreate: boolean;
  admin: boolean;
  onDirty: (dirty: boolean) => void;
  openTask: (task: Task) => void;
  embedded?: boolean;
  initialRecord?: string;
  /** Seconds into the recording, from a time mark in a note. */
  initialSeek?: number;
}) {
  const [tab, setTab] = useState("meeting"),
    [files, setFiles] = useState<Recording[]>([]),
    [jobs, setJobs] = useState<Task[]>([]);
  const [attachments, setAttachments] = useState<Attachment[]>([]),
    [text, setText] = useState(""),
    [language, setLanguage] = useState(""),
    [minutes, setMinutes] = useState(5);
  const [file, setFile] = useState<Recording | null>(null),
    [audio, setAudio] = useState(""),
    [ready, setReady] = useState(false),
    [voice, setVoice] = useState<{ ready: boolean; resources: boolean; lacks?: string | null; setting?: string | null }>({
      ready: false,
      resources: false,
    }),
    [voiceLanguage, setVoiceLanguage] = useState<string>(uiLanguage),
    [busy, setBusy] = useState(false),
    [sent, setSent] = useState<number | null>(null),
    [error, setError] = useState("");
  const [records, setRecords] = useState<AudioRecord[]>([]), [record, setRecord] = useState<AudioRecord | null>(null);
  const [recordTitle, setRecordTitle] = useState(""), [trash, setTrash] = useState(false), [heard, setHeard] = useState("");
  const visibleRecords = record && record.archived === trash && !records.some(row => row.id === record.id && row.revision >= record.revision) ? [record, ...records.filter(row => row.id !== record.id)] : records;
  const newId = useRef(crypto.randomUUID()), savedDraft = useRef(""), baseTitle = useRef("");
  // The task that turns the open recording into text, and whether its result is taken over without a further click.
  const [fileJob, setFileJob] = useState(""), [adopt, setAdopt] = useState("");
  const recordRequest = useRef<AbortController | null>(null), requestedRecord = useRef<string | undefined>(undefined);
  useEffect(() => () => { recordRequest.current?.abort(); requestedRecord.current = undefined; }, []);
  const [selectedTask, setSelectedTask] = useState<Task | null>(null);
  const uploadAttempt = useRef<{blob: Blob; name: string; key: string} | null>(null);
  const contentPath = (id: string) => embedded ? "/api/media/recordings/" + id + "/content" : "/api/files/" + id + "/content";
  function showTask(task: Task) { setSelectedTask(task); setTaskReload(value=>value+1); setDetail("result"); }
  const [detail,setDetail]=useState("transcript"),[recordingOpen,setRecordingOpen]=useState(false),[settingsOpen,setSettingsOpen]=useState(false);
  const [model,setModel]=useState(""),[processing,setProcessing]=useState<Processing|null>(null),[instruction,setInstruction]=useState("");
  const [taskDetails,setTaskDetails]=useState(false),[taskReload,setTaskReload]=useState(0),[libraryQuery,setLibraryQuery]=useState(""),[seek,setSeek]=useState<{seconds:number;play?:boolean}|null>(null),[clock,setClock]=useState<AudioClock>({position:0,duration:0,playing:false});
  const recordingDialog=useRef<HTMLDialogElement>(null),[recordSaving,setRecordSaving]=useState(false);
  useEffect(()=>{if(!recordingOpen)return;const opener=document.activeElement;const dialog=recordingDialog.current;dialog?.showModal();return()=>{dialog?.close();if(opener instanceof HTMLElement&&opener.isConnected)opener.focus();};},[recordingOpen]);
  async function uploadRecording(blob: Blob, name: string) {
    if (!embedded) {
      // The update service sees a Drive upload in progress, even for a single part.
      return uploadDrive<Recording>(new File([blob], name, {type: blob.type}), account, null, undefined,
        (done, total) => setSent(done / total), undefined, true).finally(() => setSent(null));
    }
    // Through the apps a recording is one request, and the server's web entrance takes 130 MB.
    if (blob.size > 128e6) throw Error(tr("Über diese App gehen höchstens 128 MB. Lade eine größere Aufnahme im Browser hoch."));
    if (uploadAttempt.current?.blob !== blob || uploadAttempt.current.name !== name)
      uploadAttempt.current = {blob, name, key: crypto.randomUUID()};
    const response = await accountFetch("/api/media/recordings?" + new URLSearchParams({name, request_id: uploadAttempt.current.key}), {
      method: "POST", headers: {"Content-Type": blob.type || "application/octet-stream", "X-Lumen-CSRF": csrf}, body: blob,
    });
    const result = await response.json();
    if (!response.ok) throw Error(tr(typeof result.detail === "string" ? result.detail : "Bitte prüfe deine Eingaben."));
    return result;
  }
  useEffect(() => {
    if (!selectedTask) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>,failures=0,pollError="";
    const poll = async () => {
      try {
        const value = await api<Task>("/tasks/" + selectedTask.id, undefined, undefined, controller.signal);
        if (controller.signal.aborted) return;
        failures=0;
        if(pollError){const recovered=pollError;setError(current=>current===recovered?"":current);pollError="";}
        setSelectedTask(current => current?.id === value.id && value.revision >= current.revision ? value : current);
        if (!["completed", "failed", "cancelled", "interrupted"].includes(value.state)) timer = setTimeout(poll, 1200);
      } catch (error) { if (!controller.signal.aborted) {
        pollError=(error as Error).message;setError(pollError);
        if(![401,403,404].includes((error as {status?:number}).status??0)&&failures++<3)timer=setTimeout(poll,2000*failures);
      } }
    };
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [selectedTask?.id, selectedTask?.state,taskReload]);
  const attempt = useRef({ payload: "", key: "" });
  async function submit(path: string, payload: Record<string, unknown>) {
    const signature = path + JSON.stringify(payload);
    if (attempt.current.payload !== signature)
      attempt.current = { payload: signature, key: crypto.randomUUID() };
    return api(path, { ...payload, idempotency_key: attempt.current.key });
  }
  const [recordingDirty, setRecordingDirty] = useState(false);
  const signature = JSON.stringify([recordTitle, tab, text, attachments, file?.id ?? null]);
  const dirty = recordingDirty || !!instruction.trim() || (record ? signature !== savedDraft.current : !!text || !!attachments.length || recordTitle !== baseTitle.current);
  useEffect(() => {
    onDirty(dirty);
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty, onDirty]);
  useEffect(
    () => () => {
      if (audio) URL.revokeObjectURL(audio);
    },
    [audio],
  );
  const draft = useRef("");
  draft.current = JSON.stringify([recordTitle, tab, text, attachments, recordingDirty, file?.id ?? null,instruction]);
  useEffect(() => {
    if (!embedded) return;
    let active = true;
    let pending: AbortController | undefined;
    const chooseMode = (mode: unknown) => {
      if (recordingDirty || typeof mode !== "string" || !["meeting", "radio"].includes(mode)) return false;
      setTab(mode as string); return true;
    };
    const importDraft = async (value: unknown) => {
      const payload = audioImport(value);
      if (!payload || busy || recordingDirty) return false;
      if (dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return false;
      pending?.abort();
      const controller = new AbortController(); pending = controller;
      const previousDraft = draft.current;
      let recording: Recording | null = null, blob: Blob | null = null;
      try {
        if (payload.recording) {
          recording = await api<Recording>("/media/recordings/" + payload.recording, undefined, undefined, controller.signal);
          const response = await accountFetch(contentPath(payload.recording), {signal: controller.signal});
          if (!response.ok) throw Error(tr("Die Aufnahme konnte nicht geladen werden."));
          blob = await response.blob();
        }
        if (!active || controller.signal.aborted || draft.current !== previousDraft) return false;
        setRecord(null); setRecordTitle(""); setInstruction(""); newId.current = crypto.randomUUID(); baseTitle.current = ""; setAdopt(""); setFileJob("");
        setTab(payload.mode); setText(payload.text); setAttachments(payload.attachments); setDetail("transcript"); setSelectedTask(null);
        if (recording && blob) { setFile(recording); setAudio(URL.createObjectURL(new Blob([blob], {type: recording.mime}))); }
        else { setFile(null); setAudio(""); }
        return true;
      } catch (error) {
        if (active && !controller.signal.aborted) setError((error as Error).message);
        return false;
      }
    };
    window.__lumenImportAudio = importDraft; window.__lumenAudioMode = chooseMode;
    return () => { active = false; pending?.abort();
      if (window.__lumenImportAudio === importDraft) delete window.__lumenImportAudio;
      if (window.__lumenAudioMode === chooseMode) delete window.__lumenAudioMode;
    };
  }, [embedded, busy, dirty, recordingDirty]);
  // The list of saved texts does not say which recording a text belongs to; one read per text and revision does.
  // one request per saved text; the list should carry `recording` once audio_records has that column.
  const recordingOf = useRef(new Map<string, string | null>());
  async function refresh() {
    const [f, t, s, v, r] = await Promise.all([
      api("/media/library"),
      api("/media/tasks"),
      api("/speech/status"),
      api("/voice/status"),
      api("/media/records?archived=" + trash),
    ]);
    const key = (value: AudioRecord) => value.id + ":" + value.revision;
    await Promise.all((r as AudioRecord[]).filter(value => !recordingOf.current.has(key(value))).map(async value => {
      // A text that cannot be read stays in the list as a text without sound.
      try { recordingOf.current.set(key(value), (await api<AudioRecord>("/media/records/" + value.id)).recording ?? null); } catch { /* shown without sound */ }
    }));
    setRecords((r as AudioRecord[]).map(value => ({...value, recording: recordingOf.current.get(key(value)) ?? null})));setTaskReload(value=>value+1);
    setFiles(f);
    setJobs(t);
    setSelectedTask(current => { const next = t.find((task: Task) => task.id === current?.id); return next && (!current || next.revision > current.revision) ? {...current,...next} : current; });
    setReady(s.ready);
    setVoice(v);
  }
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void run(refresh);
  }, [trash]);
  const purge = usePurge("audio", () => {
    if (record?.archived) clearRecord();
    void run(refresh);
  }, () => <p>{tr("Gelöscht werden die gespeicherten Texte samt allen Fassungen. Die Aufnahme bleibt in Drive.")}</p>);
  function clearRecord() {
    setRecord(null); setRecordTitle(""); setInstruction(""); setText(""); setAttachments([]); setFile(null); setAudio("");
    newId.current = crypto.randomUUID(); baseTitle.current = ""; setAdopt(""); setFileJob(""); setHeard("");
  }
  async function loadRecord(id: string, ask = true) {
    if (recordingDirty || ask && dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    recordRequest.current?.abort();
    const controller = new AbortController(); recordRequest.current = controller;
    const previousDraft = draft.current;
    const row = await api<AudioRecord>("/media/records/" + id, undefined, undefined, controller.signal);
    let recording: Recording | null = null, url = "";
    if (row.recording) {
      recording = await api<Recording>("/media/recordings/" + row.recording, undefined, undefined, controller.signal);
      const response = await accountFetch(contentPath(row.recording), {signal: controller.signal});
      if (!response.ok) throw Error(tr("Die Aufnahme konnte nicht geladen werden."));
      const blob = await response.blob();
      if (!controller.signal.aborted) url = URL.createObjectURL(new Blob([blob], {type: recording.mime}));
    }
    if (controller.signal.aborted || draft.current !== previousDraft) { if (url) URL.revokeObjectURL(url); return; }
    savedDraft.current = JSON.stringify([row.title, row.mode, row.text, row.attachments, row.recording]);
    setRecord(row); setRecordTitle(row.title); setText(row.text); setAttachments(row.attachments);
    setFile(recording); setAudio(url); setInstruction(""); setTab(row.mode); setDetail("transcript"); setSelectedTask(null);
    setAdopt(""); setFileJob(""); setHeard("");
  }
  useEffect(() => {
    if (initialRecord && !busy && requestedRecord.current !== initialRecord) {
      requestedRecord.current = initialRecord;
      void run(() => loadRecord(initialRecord, false));
    }
  }, [initialRecord, busy]);
  // A time mark in a note opens its place; playing waits for a click.
  const placed = useRef(false);
  useEffect(() => {
    if (placed.current || initialSeek === undefined || !audio || record?.id !== initialRecord) return;
    placed.current = true; setSeek({seconds: initialSeek, play: false});
  }, [audio, record?.id]);
  async function saveRecord(taken?: {title: string; text: string}) {
    const payload = {title: taken?.title ?? recordTitle.trim(), mode: tab, text: taken?.text ?? text, attachments: attachments.map(({id,kind,revision,mode}) => ({id,kind,revision,mode})), recording: file?.id ?? null};
    const saved = await api<AudioRecord>(record ? "/media/records/" + record.id : "/media/records",
      record ? {...payload, revision: record.revision} : {...payload, id: newId.current}, record ? "PUT" : "POST");
    savedDraft.current = JSON.stringify([saved.title, saved.mode, saved.text, saved.attachments, saved.recording]);
    recordingOf.current.set(saved.id + ":" + saved.revision, saved.recording ?? null);
    setRecord(saved); setRecordTitle(saved.title); setText(saved.text); setAttachments(saved.attachments);
    await refresh();
  }
  const jobOf=(value:Recording)=>jobs.find(task=>task.kind==="transcription"&&task.media_file===value.id);
  async function openFile(value: Recording) {
    const response = await accountFetch(contentPath(value.id));
    if (!response.ok) throw Error(tr("Die Aufnahme konnte nicht geladen werden."));
    return URL.createObjectURL(new Blob([await response.blob()], {type: value.mime}));
  }
  function showFile(value: Recording, url: string) {
    clearRecord(); setFile(value); setAudio(url); setDetail("transcript");
    baseTitle.current = stem(value.name); setRecordTitle(baseTitle.current);
    // A recording whose text is still being made, or was made while the page was closed, shows that task.
    const job = jobOf(value);
    setSelectedTask(job ?? null); setFileJob(job?.id ?? ""); setAdopt(job && !ended(job) ? job.id : "");
  }
  // The server reads the recording itself and converts it for the recognizer; nothing else is stored.
  async function transcribe(value: Recording, again = false) {
    // A second try is a new task, not the answer to the first request.
    if(again)attempt.current={payload:"",key:""};
    const task=await submit("/media/transcribe",{file_id:value.id}) as Task;
    setAdopt(task.id);setFileJob(task.id);showTask(task);
    await refresh();
  }
  // The finished text becomes the text of this recording and is saved with it.
  function takeText(task: Task) {
    const title=recordTitle.trim()||stem(file?.name??""),result=task.result??"";
    setRecordTitle(title);setText(result);setSelectedTask(null);setFileJob("");
    void run(()=>saveRecord({title,text:result}));
  }
  useEffect(()=>{
    if(busy||!selectedTask||selectedTask.id!==adopt||selectedTask.state!=="completed")return;
    setAdopt("");
    if(selectedTask.result&&selectedTask.result.length<=RECORD_TEXT&&audioSegments(selectedTask.result))takeText(selectedTask);
  },[selectedTask,busy,adopt]);
  function canLeave() {return !recordingDirty&&(!dirty||confirm(tr("Ungespeicherte Änderungen verwerfen?")));}
  function fresh() {if(canLeave()){clearRecord();setSelectedTask(null);setDetail("transcript");}}
  async function chooseFile(value:Recording) {
    if(!canLeave())return;
    const previous=draft.current,url=await openFile(value);
    if(previous!==draft.current){URL.revokeObjectURL(url);return;}
    showFile(value,url);
  }
  function closeRecording() {
    if(recordSaving)return;
    if(recordingDirty&&!confirm(tr("Aufnahme verwerfen? Noch nicht gespeichertes Audio geht verloren.")))return;
    setRecordingOpen(false);setRecordingDirty(false);
  }
  const matches=(title:string)=>title.toLocaleLowerCase().includes(libraryQuery.trim().toLocaleLowerCase());
  const immutable=busy||recordingDirty||!canCreate||record?.archived===true;
  const meeting=tab==="meeting",opened=!!(file||record||text||attachments.length);
  const shownRecords=visibleRecords.filter(value=>value.mode===tab&&matches(value.title)),withText=new Set(visibleRecords.map(value=>value.recording));
  const recordings=trash||!meeting?[]:files.filter(value=>!withText.has(value.id)&&matches(value.name));
  const textTask=meeting&&file&&!text&&selectedTask?.id===fileJob?selectedTask:null,textDone=textTask?.state==="completed",textFailed=!!textTask&&ended(textTask)&&!textDone;
  const meta=file?[file.created?new Date(file.created).toLocaleString(locale(),{dateStyle:"medium",timeStyle:"short"}):"",(file.size/1024**2).toLocaleString(locale(),{maximumFractionDigits:1})+" MB",tr("Der Ton liegt in deinem Lumen Drive.")].filter(Boolean).join(" · "):tr("Text ohne Ton");
  const transcript=<AudioTranscript key={record?.id||file?.id||newId.current} text={text} change={setText} disabled={immutable} label={meeting?"Text":tr("Quelltext")} editLabel={meeting?"Korrigieren":"Text bearbeiten"} hasAudio={!!audio} seek={seconds=>setSeek({seconds})} clock={clock}/>;
  const options=<details className="audio-options"><summary>{tr("Sprache & Länge")}</summary><label>{tr("Ergebnissprache · leer übernimmt die Quellsprache")}<input value={language} maxLength={100} onChange={event=>setLanguage(event.target.value)}/></label>
    {!meeting&&<label>{tr("Ungefähre Länge")} · {minutes} min<input type="range" aria-label={tr("Ungefähre Länge")} min={1} max={20} value={minutes} onChange={event=>setMinutes(Number(event.target.value))}/></label>}</details>;
  const create=<div className="audio-create"><p>{tr("Gewählte Texte gehen an deinen eingerichteten KI-Anbieter.")}</p><button className="primary" disabled={!text.trim()&&!attachments.length} onClick={()=>void run(async()=>{showTask(await submit("/media/script",{mode:tab,text,attachments,language,minutes,model:model||null}));await refresh();})}>{tr(meeting?"Zusammenfassen":"Hörskript erstellen")}<ArrowRight size={16}/></button></div>;
  const sources=<div className="audio-sources"><h3>{tr("Material für diesen Inhalt")}</h3><p className="muted">{tr("Füge Notizen und Textdateien hinzu. Ihre Originale bleiben an ihrem Ort.")}</p><fieldset disabled={immutable}><ContextPicker value={attachments} change={setAttachments}/></fieldset>{attachments.map(value=><p key={value.id}>{value.title}</p>)}
    {file&&<p><Mic size={16}/> {file.name}</p>}</div>;
  const result=selectedTask&&<><div className="audio-result-heading"><div><span className="eyebrow">{tr(states[selectedTask.state]||selectedTask.state)}</span><h3>{selectedTask.title}</h3></div><button onClick={()=>setTaskDetails(true)}>{tr("Details")}</button></div>
    {!ended(selectedTask)&&<p role="status" className="audio-job-progress"><RefreshCw size={16}/>{tr("Dein Auftrag läuft auf dem Server weiter.")}</p>}
    {!ended(selectedTask)&&<ProviderNote task={selectedTask}/>}
    {selectedTask.error&&<p role="alert" className="error">{tr(selectedTask.error)}</p>}
    {needsAI(selectedTask)&&<ConnectAI/>}
    {selectedTask.kind==="speech"&&selectedTask.state==="completed"&&selectedTask.artifact_id&&<SpokenAudio file={selectedTask.artifact_id} embedded={embedded}/>}
    {selectedTask.result&&<Answer text={selectedTask.result}/>}
    {selectedTask.result&&selectedTask.state==="completed"&&selectedTask.kind!=="speech"&&<button disabled={immutable||selectedTask.result.length>RECORD_TEXT} onClick={()=>{if(text&&text!==selectedTask.result&&!confirm(tr("Vorhandenen Text durch dieses Ergebnis ersetzen?")))return;setText(selectedTask.result||"");setDetail("transcript");}}><FileText size={16}/>{tr("Text übernehmen")}</button>}
    {!embedded&&<button className="audio-all-tasks" onClick={()=>{if(canLeave())openTask(selectedTask);}}>{tr("In Aufträgen öffnen")}</button>}
  </>;
  return <div className="audio-studio">
    <PageTitle eyebrow={tr("AUFNEHMEN, VERSTEHEN, WEITERVERWENDEN")} title={tr("Lumen Audio Studio")}>
      <button type="button" onClick={()=>setSettingsOpen(true)}><SlidersHorizontal size={16}/>{tr("Verarbeitung")}</button>
    </PageTitle>
    <div className="audio-view-tabs inbox-toolbar">
      <div className="segmented" aria-label={tr("Medien-Ansichten")}>{[["meeting","Aufnahmen"],["radio","Hörstücke & Radio"]].map(([id,title])=>
        <button key={id} aria-pressed={tab===id} disabled={recordingDirty||busy} onClick={()=>{if(id!==tab&&canLeave()){clearRecord();setTab(id);setSelectedTask(null);setDetail("transcript");}}}>{tr(title)}</button>)}</div>
      <button className="audio-refresh" disabled={busy} onClick={()=>void run(refresh)} aria-label={tr("Aktualisieren")}><RefreshCw size={16}/></button>
    </div>
    {error&&<p role="alert" className="error">{error}</p>}
    {busy&&<p role="status" className="audio-status">{sent===null?tr("Wird verarbeitet …"):tr("Wird übertragen …")+" "+Math.floor(sent*100)+" %"}</p>}
    <div className="audio-workbench" data-pane={!meeting?undefined:opened||selectedTask?"detail":"list"}>
      <aside className="audio-library" aria-label={tr("Audio-Bibliothek")}>
        {meeting&&!trash?<div className="audio-new">
          <button className="primary" disabled={busy||!canCreate||recordingDirty} onClick={()=>{if(canLeave()){clearRecord();setSelectedTask(null);setRecordingOpen(true);}}}><i/>{tr("Aufnehmen")}</button>
          <label className="media-upload"><Upload size={16}/>{tr("Hochladen")}
            <input className="sr-only" aria-label={tr("Aufnahme hochladen")} type="file" accept="audio/*" disabled={busy||!canCreate||recordingDirty}
              onChange={event=>{const value=event.target.files?.[0];event.target.value="";if(!value||!canLeave())return;void run(async()=>{
                const saved=await uploadRecording(value,value.name);showFile(saved,await openFile(saved));await refresh();
              });}}/>
          </label>
        </div>:<div className="audio-library-heading"><h2>{tr(trash?"Papierkorb":"Bibliothek")}</h2>{!meeting&&<button aria-label={tr("Neuer Inhalt")} disabled={busy||recordingDirty||!canCreate} onClick={fresh}><Plus size={18}/></button>}</div>}
        <input type="search" aria-label={tr("Audio-Bibliothek durchsuchen")} placeholder={tr("Aufnahme suchen …")} value={libraryQuery} onChange={event=>setLibraryQuery(event.target.value)}/>
        <div className="audio-library-items">
          {shownRecords.map(value=><div className={"audio-library-row "+(record?.id===value.id?"selected":"")} key={value.id}>
            <button className="audio-library-item" disabled={busy||recordingDirty} onClick={()=>void run(()=>loadRecord(value.id))}>{value.recording?<Mic size={19}/>:<FileText size={19}/>}<span><strong>{value.title}</strong><small>{tr(value.mode==="radio"?"Hörstück":value.recording?"Aufnahme mit Text":"Text ohne Ton")}</small></span>{meeting&&day(value.updated)}</button>
            {value.archived&&<button className="audio-row-action" disabled={busy||recordingDirty||!canCreate} aria-label={tr("Endgültig löschen")+": "+value.title} onClick={()=>void run(()=>purge.ask({ids:[value.id]}))}><X size={15}/></button>}
            <button className="audio-row-action" disabled={busy||recordingDirty||!canCreate} aria-label={tr(value.archived?"Wiederherstellen":"In Papierkorb verschieben")+": "+value.title} onClick={()=>void run(async()=>{
              if(record?.id===value.id&&dirty&&!confirm(tr("Ungespeicherte Änderungen verwerfen?")))return;
              await api("/media/records/"+value.id+"/archive",{revision:value.revision,archived:!value.archived},"PATCH");
              if(record?.id===value.id)clearRecord();await refresh();
            })}>{value.archived?<RotateCcw size={15}/>:<Trash2 size={15}/>}</button>
          </div>)}
          {recordings.map(value=>{const job=jobOf(value);return <div className={"audio-library-row "+(!record&&file?.id===value.id?"selected":"")} key={value.id}>
            <button className="audio-library-item" disabled={busy||recordingDirty} onClick={()=>void run(()=>chooseFile(value))}><Mic size={19}/><span><strong>{stem(value.name)}</strong><small>{tr(job&&!ended(job)?"Wird zu Text …":job?.state==="completed"?"Text fertig, noch nicht übernommen":"Nur Ton, noch kein Text")}</small></span>{day(value.created)}</button>
          </div>;})}
          {!shownRecords.length&&!recordings.length&&<p className="muted audio-library-empty">{tr(libraryQuery.trim()?"Keine Treffer.":trash?"Der Papierkorb ist leer.":"Deine Aufnahmen und gespeicherten Texte erscheinen hier.")}</p>}
        </div>
        <details className="audio-history"><summary>{tr("Ergebnisse & Verlauf")} <span>{jobs.length}</span></summary>
          {!jobs.length&&<p className="muted">{tr("Noch keine Audio-Ergebnisse.")}</p>}
          {jobs.map(task=><button className={"audio-history-item "+(selectedTask?.id===task.id?"selected":"")} key={task.id} onClick={()=>showTask(task)}><strong>{task.title}</strong><small>{tr(states[task.state]||task.state)}</small></button>)}
        </details>
        {trash&&records.length>0&&<button className="secondary" disabled={busy||recordingDirty||!canCreate} onClick={()=>void run(()=>purge.ask({all:true}))}><Trash2 size={16}/>{tr("Papierkorb leeren")}</button>}
        {purge.dialog}
        <button className="audio-trash" aria-pressed={trash} disabled={busy||recordingDirty} onClick={()=>{if(canLeave()){clearRecord();setTrash(!trash);}}}><Trash2 size={16}/>{tr(trash?"Zur Bibliothek":"Papierkorb")}</button>
      </aside>
      <section className="audio-editor" aria-label={tr("Audio bearbeiten")}>
        {meeting&&!opened&&!selectedTask?<div className="audio-welcome"><Headphones size={28}/><h3>{tr("Aus Aufnahmen wird Text.")}</h3><p>{tr("Wähle links eine Aufnahme oder nimm eine neue auf.")}</p></div>:<>
        {meeting&&<button className="audio-back" disabled={busy||recordingDirty} onClick={fresh}><ArrowLeft size={16}/>{tr("Zur Liste")}</button>}
        {(!meeting||opened)&&<div className="audio-editor-heading">{!meeting&&<span className="eyebrow">{tr("HÖRSTÜCK & RADIO")}</span>}
          <div><input className="audio-title" aria-label={tr(meeting?"Titel der Aufnahme":"Audio-Titel")} value={recordTitle} placeholder={tr("Wie heißt dieser Inhalt?")} maxLength={200} disabled={immutable} onChange={event=>setRecordTitle(event.target.value)}/>
            <button className="secondary" disabled={immutable||!recordTitle.trim()||!dirty} onClick={()=>void run(saveRecord)}><Save size={16}/>{tr("Speichern")}</button></div>
          {meeting&&<small>{meta}</small>}</div>}
        {!meeting&&<button className="audio-processing-summary" onClick={()=>setSettingsOpen(true)}><span><span className={"audio-dot "+(ready?"ready":"")}/>{tr(ready?"Spracherkennung: lokal auf dem Server":"Spracherkennung einrichten")}</span><span>{tr("Text-KI")}: {model||processing?.generation.model||tr("Kontoeinstellung")}<SlidersHorizontal size={13}/></span></button>}
        {record&&!record.archived&&!embedded&&<InChat closed kind="recording" id={record.id} title={record.title}/>}
        {meeting&&record&&!record.archived&&!embedded&&!!text.trim()&&<AudioLinks key={record.id} record={record} disabled={busy||dirty||!canCreate}
          summary={(selectedTask?.engine_trace?.audio==="meeting"||selectedTask?.kind==="meeting_summary")&&selectedTask.state==="completed"&&selectedTask.result?selectedTask:undefined}
          summarize={async()=>{const task=await submit("/media/script",{mode:"meeting",text,attachments,language,minutes,model:model||null}) as Task;await refresh();return task;}}/>}
        {audio&&<AudioPlayer src={audio} seek={seek} onClock={setClock}/>}
        {meeting?<>
          {file&&textTask?<div className="audio-steps-panel">
            <ol className="audio-steps" aria-label={tr("Von der Aufnahme zum Text")}>
              <li data-step="done"><i><Check size={13}/></i>{tr("Ton gespeichert")}</li>
              <li data-step={textDone?"done":textFailed?"failed":"on"} aria-current={textDone||textFailed?undefined:"step"}><i>{textDone?<Check size={13}/>:2}</i>{tr("Wird zu Text")}{!textDone&&<small>{tr(textTask.state==="running"&&textTask.result||states[textTask.state]||textTask.state)}</small>}</li>
              <li data-step={textDone?"done":undefined}><i>{textDone?<Check size={13}/>:3}</i>{tr("Fertig")}</li>
            </ol>
            {!textDone&&!textFailed&&<p role="status" className="muted">{tr("Das läuft auf deinem Server. Du kannst weiterarbeiten oder die Seite schließen.")}</p>}
            {textTask?.error&&<p role="alert" className="error">{tr(textTask.error)}</p>}
            {textTask&&needsAI(textTask)&&<ConnectAI/>}
            {textTask&&textDone&&adopt!==textTask.id&&!busy&&textTask.result&&<Answer text={textTask.result}/>}
            {textTask&&<div className="inline-actions">
              {textFailed&&<button className="primary" disabled={busy||!ready||!canCreate} onClick={()=>void run(()=>transcribe(file,true))}>{tr("Noch einmal versuchen")}</button>}
              {textDone&&adopt!==textTask.id&&!busy&&!!textTask.result&&!!audioSegments(textTask.result)&&<button className="primary" disabled={immutable||textTask.result.length>RECORD_TEXT} onClick={()=>takeText(textTask)}>{tr("Text übernehmen")}</button>}
              <button onClick={()=>setTaskDetails(true)}>{tr("Details")}</button>
            </div>}
          </div>:file&&!text?<div className="audio-steps-panel">
            <p className="muted">{tr("Zu dieser Aufnahme gibt es noch keinen Text. Lumen schreibt ihn auf deinem Server.")}</p>
            <div className="inline-actions">{ready?<button className="primary" disabled={busy||!canCreate||record?.archived} onClick={()=>void run(()=>transcribe(file))}><Mic size={16}/>{tr("Zu Text machen")}</button>:
              <button onClick={()=>setSettingsOpen(true)}>{tr("Spracherkennung einrichten")}</button>}</div>
          </div>:opened&&<fieldset disabled={immutable} className="audio-fields">
            <AudioVoices text={text} disabled={immutable} seek={seconds=>setSeek({seconds})} rename={(next,message)=>{setText(next);setHeard(message);
              // A name is saved with the recording at once, like the draft's text after "Zu Text machen".
              if(record)void run(()=>saveRecord({title:recordTitle.trim()||record.title,text:next}));}}/>
            {heard&&<p role="status" className="muted audio-voices-status">{heard}</p>}
            {transcript}{options}{create}
            <details className="audio-options"><summary>{tr("Material dazugeben")}{attachments.length>0&&" · "+attachments.length}</summary>{sources}</details></fieldset>}
          {selectedTask&&!textTask&&<div className="audio-result">{result}</div>}
        </>:<>
        {!audio&&!record&&!text&&!attachments.length&&<div className="audio-welcome"><Headphones size={28}/><h3>{tr("Deine Quellen. Dein Hörstück.")}</h3><p>{tr("Wähle einen Inhalt aus der Bibliothek oder beginne mit einem neuen Text. Audio aus deinem persönlichen Lumen Drive ist auch hier verfügbar.")}</p></div>}
        <div className="audio-detail-tabs" role="tablist" aria-label={tr("Inhalt des Hörstücks")}>{[["transcript","Skript"],["result","Ergebnis"],["sources","Quellen"]].map(([id,title])=>
          <button type="button" role="tab" key={id} id={"audio-tab-"+id} aria-controls={"audio-panel-"+id} aria-selected={detail===id} tabIndex={detail===id?0:-1} onKeyDown={event=>{if(!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;event.preventDefault();const ids=["transcript","result","sources"];const index=ids.indexOf(id);const next=event.key==="Home"?0:event.key==="End"?2:(index+(event.key==="ArrowRight"?1:2))%3;setDetail(ids[next]);document.getElementById("audio-tab-"+ids[next])?.focus();}} onClick={()=>setDetail(id)}>{tr(title)}{id==="sources"&&attachments.length>0&&<span>{attachments.length}</span>}</button>)}</div>
        <div role="tabpanel" id={"audio-panel-"+detail} aria-labelledby={"audio-tab-"+detail} className="audio-detail-content">
          {detail==="transcript"&&<fieldset disabled={immutable} className="audio-fields">{transcript}{options}{create}</fieldset>}
          {detail==="sources"&&sources}
          {detail==="result"&&<div className="audio-result">{result||<Empty title={tr("Hier entsteht dein Ergebnis.")} text={tr("Lass aus deinem Text ein Hörskript machen oder ihn vertonen.")} icon={FileText}/>}</div>}
        </div></>}
        {(text.trim()||attachments.length>0)&&<form className="audio-refine" onSubmit={event=>{event.preventDefault();void run(async()=>{showTask(await submit("/media/script",{mode:tab,text,attachments,language,minutes,model:model||null,instruction}));setInstruction("");await refresh();});}}>
          <label htmlFor="audio-instruction">{tr("Mit Lumen nacharbeiten")}</label><div><input id="audio-instruction" value={instruction} placeholder={tr("Was soll Lumen aus diesem Inhalt machen?")} disabled={immutable} onChange={event=>setInstruction(event.target.value)}/><button className="primary" disabled={immutable||!instruction.trim()} aria-label={tr("Auftrag an Lumen senden")}><ArrowRight size={18}/></button></div>
        </form>}
        {!meeting&&<details className="audio-voice"><summary><Headphones size={17}/>{tr("Text vertonen")}</summary><p className="muted">{tr("Die Vertonung läuft lokal auf deinem Server weiter.")}</p>
          {!voice.ready||!voice.resources?<><p>{tr(voice.lacks??"Einmalig rund 1,5 GB herunterladen. Keine Cloud-Stimme nötig.")}</p>
            {admin&&voice.setting&&<p className="muted">{tr("Für die Verwaltung: Die Grenze steht in dieser Einstellung der Installation:")} <code>{voice.setting}</code></p>}
            {admin&&voice.resources&&<button disabled={busy} onClick={()=>void run(async()=>{await api("/voice/setup",{});await refresh();})}>{tr("Stimme installieren")}</button>}</>:<div className="inline-actions"><label>{tr("Gesprochene Sprache")}<select aria-label={tr("Gesprochene Sprache")} value={voiceLanguage} disabled={busy} onChange={event=>setVoiceLanguage(event.target.value)}>{[["de","Deutsch"],["en","English"],["fr","Français"],["it","Italiano"],["es","Español"],["pt","Português"],["ru","Русский"],["zh","中文"],["ja","日本語"],["ko","한국어"]].map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label><button disabled={immutable||!text.trim()||text.length>SPOKEN} onClick={()=>void run(async()=>{showTask(await submit("/media/speak",{text,language:voiceLanguage}));await refresh();})}>{tr("Text vertonen")}</button></div>}
          {voice.ready&&text.length>SPOKEN&&<p className="muted" role="status">{tr("Vertonen geht bis 18.000 Zeichen.")}</p>}
        </details>}
        <footer className="audio-editor-footer"><span>{tr(record?"Gespeicherter Inhalt":file&&!dirty?"Ton gespeichert":"Entwurf")}{dirty?" · "+tr("Ungespeicherte Änderungen"):""}</span><span>{tr("Persönlicher Lumen Drive")}</span></footer>
        </>}
      </section>
    </div>
    {settingsOpen&&<AudioProcessing admin={admin} model={model} change={setModel} ready={ready} asrChanged={setReady} loaded={value=>{setProcessing(value);setReady(value.transcription.ready);}} close={()=>setSettingsOpen(false)}/>}
    {recordingOpen&&<dialog ref={recordingDialog} className="audio-record-dialog" aria-labelledby="audio-record-title" onCancel={event=>{event.preventDefault();closeRecording();}}>
      <Recorder disabled={busy||!canCreate} canText={ready} onDirty={setRecordingDirty} close={closeRecording} save={async(blob,title,toText)=>{setRecordSaving(true);try{
        const saved=await uploadRecording(blob,title+(blob.type==="audio/mp4"?".m4a":".wav"));setRecordingOpen(false);
        void run(async()=>{showFile(saved,await openFile(saved));if(toText)await transcribe(saved);else await refresh();});
      }finally{setRecordSaving(false);}}}/></dialog>}
    {taskDetails&&selectedTask&&<CodeTaskDetails task={selectedTask} changes={!embedded} close={()=>setTaskDetails(false)} changed={value=>setSelectedTask(current=>current?.id===value.id&&value.revision>=current.revision?value:current)}>
      {selectedTask.kind==="speech"&&selectedTask.state==="completed"&&selectedTask.artifact_id&&<SpokenAudio file={selectedTask.artifact_id} embedded={embedded}/>}</CodeTaskDetails>}
  </div>;
}

export function SpokenAudio({ file, embedded = false }: { file: string; embedded?: boolean }) {
  return (
    <audio
      controls
      preload="none"
      className="media-player"
      aria-label={tr("Vertonung anhören")}
    >
      <source src={(embedded ? "/api/media/recordings/" : "/api/files/") + file + "/content"} type="audio/wav" />
    </audio>
  );
}
