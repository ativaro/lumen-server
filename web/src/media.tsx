import { useEffect, useState, useRef } from "react";
import { Headphones, Upload, RefreshCw, Plus, Save, Trash2, RotateCcw } from "lucide-react";
import { api, csrf, states, type Task } from "./api";
import { ContextPicker, type Attachment } from "./context-picker";
import { monoWav } from "./audio";
import { Recorder } from "./recorder";
import { locale, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";
import { CodeTaskDetails } from "./code-task-details";
import { audioImport } from "./media-import";

type Recording = { id: string; name: string; mime: string; size: number };
type AudioRecord = {id:string;title:string;mode:"meeting"|"radio";revision:number;archived:boolean;text:string;attachments:Attachment[];recording:string|null};
export function Media({
  canCreate,
  admin,
  onDirty,
  openTask,
  embedded = false,
  initialRecord,
}: {
  canCreate: boolean;
  admin: boolean;
  onDirty: (dirty: boolean) => void;
  openTask: (task: Task) => void;
  embedded?: boolean;
  initialRecord?: string;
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
    [voice, setVoice] = useState<{ ready: boolean; resources: boolean }>({
      ready: false,
      resources: false,
    }),
    [voiceLanguage, setVoiceLanguage] = useState(
      locale().startsWith("de") ? "de" : "en",
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [records, setRecords] = useState<AudioRecord[]>([]), [record, setRecord] = useState<AudioRecord | null>(null);
  const [recordTitle, setRecordTitle] = useState(""), [trash, setTrash] = useState(false);
  const visibleRecords = record && record.archived === trash && !records.some(row => row.id === record.id && row.revision >= record.revision) ? [record, ...records.filter(row => row.id !== record.id)] : records;
  const newId = useRef(crypto.randomUUID()), savedDraft = useRef("");
  const recordRequest = useRef<AbortController | null>(null), requestedRecord = useRef<string | undefined>(undefined);
  useEffect(() => () => { recordRequest.current?.abort(); requestedRecord.current = undefined; }, []);
  const [selectedTask, setSelectedTask] = useState<Task | null>(null);
  const uploadAttempt = useRef<{blob: Blob; name: string; key: string} | null>(null);
  const contentPath = (id: string) => embedded ? "/api/media/recordings/" + id + "/content" : "/api/files/" + id + "/content";
  function showTask(task: Task) { if (embedded) setSelectedTask(task); else openTask(task); }
  async function uploadRecording(blob: Blob, name: string) {
    if (!embedded) { const form = new FormData(); form.set("file", blob, name); return api("/files", form); }
    if (blob.size > 64 * 1024 ** 2) throw Error(tr("Maximal 64 MB pro Datei."));
    if (uploadAttempt.current?.blob !== blob || uploadAttempt.current.name !== name)
      uploadAttempt.current = {blob, name, key: crypto.randomUUID()};
    const response = await fetch("/api/media/recordings?" + new URLSearchParams({name, request_id: uploadAttempt.current.key}), {
      method: "POST", headers: {"Content-Type": blob.type || "application/octet-stream", "X-Lumen-CSRF": csrf}, body: blob,
    });
    const result = await response.json();
    if (!response.ok) throw Error(tr(typeof result.detail === "string" ? result.detail : "Bitte prüfe deine Eingaben."));
    return result;
  }
  useEffect(() => {
    if (!embedded || !selectedTask || ["completed", "failed", "cancelled", "interrupted"].includes(selectedTask.state)) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const value = await api<Task>("/tasks/" + selectedTask.id, undefined, undefined, controller.signal);
        if (!controller.signal.aborted) setSelectedTask(current => current?.id === value.id && value.revision >= current.revision ? value : current);
      } catch (error) { if (!controller.signal.aborted) setError((error as Error).message); }
      if (!controller.signal.aborted) timer = setTimeout(poll, 1200);
    };
    timer = setTimeout(poll, 1200);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [embedded, selectedTask?.id, selectedTask?.state]);
  const attempt = useRef({ payload: "", key: "" });
  async function submit(path: string, payload: Record<string, unknown>) {
    const signature = path + JSON.stringify(payload);
    if (attempt.current.payload !== signature)
      attempt.current = { payload: signature, key: crypto.randomUUID() };
    return api(path, { ...payload, idempotency_key: attempt.current.key });
  }
  const [recordingDirty, setRecordingDirty] = useState(false);
  const signature = JSON.stringify([recordTitle, tab, text, attachments, file?.id ?? null]);
  const dirty = recordingDirty || (record ? signature !== savedDraft.current : !!text || !!attachments.length || !!recordTitle);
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
  draft.current = JSON.stringify([recordTitle, tab, text, attachments, recordingDirty, file?.id ?? null]);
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
          const response = await fetch(contentPath(payload.recording), {signal: controller.signal});
          if (!response.ok) throw Error(tr("Die Aufnahme konnte nicht geladen werden."));
          blob = await response.blob();
        }
        if (!active || controller.signal.aborted || draft.current !== previousDraft) return false;
        setRecord(null); setRecordTitle(""); newId.current = crypto.randomUUID();
        setTab(payload.mode); setText(payload.text); setAttachments(payload.attachments);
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
  async function refresh() {
    const [f, t, s, v, r] = await Promise.all([
      api("/media/library"),
      api("/media/tasks"),
      api("/speech/status"),
      api("/voice/status"),
      api("/media/records?archived=" + trash),
    ]);
    setRecords(r);
    setFiles(f);
    setJobs(t);
    setSelectedTask(current => { const next = t.find((task: Task) => task.id === current?.id); return next && (!current || next.revision >= current.revision) ? next : current; });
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
  function clearRecord() {
    setRecord(null); setRecordTitle(""); setText(""); setAttachments([]); setFile(null); setAudio("");
    newId.current = crypto.randomUUID();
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
      const response = await fetch(contentPath(row.recording), {signal: controller.signal});
      if (!response.ok) throw Error(tr("Die Aufnahme konnte nicht geladen werden."));
      const blob = await response.blob();
      if (!controller.signal.aborted) url = URL.createObjectURL(new Blob([blob], {type: recording.mime}));
    }
    if (controller.signal.aborted || draft.current !== previousDraft) { if (url) URL.revokeObjectURL(url); return; }
    savedDraft.current = JSON.stringify([row.title, row.mode, row.text, row.attachments, row.recording]);
    setRecord(row); setRecordTitle(row.title); setText(row.text); setAttachments(row.attachments);
    setFile(recording); setAudio(url); setTab(row.mode);
  }
  useEffect(() => {
    if (initialRecord && !busy && requestedRecord.current !== initialRecord) {
      requestedRecord.current = initialRecord;
      void run(() => loadRecord(initialRecord, false));
    }
  }, [initialRecord, busy]);
  async function saveRecord() {
    const payload = {title: recordTitle.trim(), mode: tab, text, attachments: attachments.map(({id,kind,revision,mode}) => ({id,kind,revision,mode})), recording: file?.id ?? null};
    const saved = await api<AudioRecord>(record ? "/media/records/" + record.id : "/media/records",
      record ? {...payload, revision: record.revision} : {...payload, id: newId.current}, record ? "PUT" : "POST");
    savedDraft.current = JSON.stringify([saved.title, saved.mode, saved.text, saved.attachments, saved.recording]);
    setRecord(saved); setRecordTitle(saved.title); setText(saved.text); setAttachments(saved.attachments);
    await refresh();
  }
  async function preview(value: Recording) {
    const response = await fetch(contentPath(value.id));
    if (!response.ok)
      throw new Error(tr("Die Aufnahme konnte nicht geladen werden."));
    const blob = await response.blob();
    setAudio(URL.createObjectURL(new Blob([blob], { type: value.mime })));
    setFile(value);
  }
  return (
    <>
      <PageTitle
        eyebrow={tr("AUFNEHMEN, VERSTEHEN, WEITERVERWENDEN")}
        title={tr("Lumen Audio Studio")}
      />
      <div className="inbox-toolbar">
        <div className="segmented" aria-label={tr("Medien-Ansichten")}>
          {[
            ["meeting", "Aufnahmen"],
            ["radio", "Hörstücke"],
          ].map(([id, title]) => (
            <button
              key={id}
              aria-pressed={tab === id}
              disabled={recordingDirty}
              onClick={() => setTab(id)}
            >
              {tr(title)}
            </button>
          ))}
        </div>
        <button disabled={busy} onClick={() => run(refresh)}>
          <RefreshCw size={16} />
          {tr("Aktualisieren")}
        </button>
      </div>
      <section className="panel inbox-accounts media-records">
        <div className="panel-heading"><h2>{tr(trash ? "Papierkorb" : "Deine Inhalte")}</h2>
          <div className="inline-actions">
            <button disabled={busy || recordingDirty} aria-pressed={trash} onClick={() => setTrash(!trash)}><Trash2 size={16}/>{tr(trash ? "Zurück" : "Papierkorb")}</button>
            <button disabled={busy || recordingDirty} onClick={() => { if (!dirty || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) clearRecord(); }}><Plus size={16}/>{tr("Neuer Inhalt")}</button>
          </div></div>
        {!visibleRecords.length && <p className="muted">{tr(trash ? "Der Papierkorb ist leer." : "Speichere eine Agenda oder die Quellen für dein nächstes Hörstück.")}</p>}
        {visibleRecords.map(value => <div className="list-row" key={value.id}>
          <button disabled={busy || recordingDirty} onClick={() => run(() => loadRecord(value.id))}>{value.title}</button>
          <button disabled={busy || recordingDirty} aria-label={tr(value.archived ? "Wiederherstellen" : "In Papierkorb verschieben") + ": " + value.title}
            onClick={() => run(async () => {
              if (record?.id === value.id && dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
              await api("/media/records/" + value.id + "/archive", {revision:value.revision,archived:!value.archived}, "PATCH");
              if (record?.id === value.id) clearRecord();
              await refresh();
            })}>{value.archived ? <RotateCcw size={16}/> : <Trash2 size={16}/>}{tr(value.archived ? "Wiederherstellen" : "In Papierkorb")}</button>
        </div>)}
      </section>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {busy && <p role="status">{tr("Wird verarbeitet …")}</p>}
      {tab === "meeting" && (
        <Recorder
          disabled={busy || !canCreate}
          onDirty={setRecordingDirty}
          save={async (blob, name) => {
            const saved = await uploadRecording(blob, name);
            // Upload is committed: a failed refresh must not make a retry duplicate it.
            void run(async () => {
              await refresh();
              await preview(saved);
            });
          }}
        />
      )}
      {tab === "meeting" && (
        <div className="inbox-columns media-library">
          <section className="panel inbox-list">
            <div className="panel-heading">
              <h2>{tr("Aufnahmen")}</h2>
              <label className="media-upload">
                <Upload size={17} />
                {tr("Hochladen")}
                <input
                  aria-label={tr("Aufnahme hochladen")}
                  className="sr-only"
                  type="file"
                  accept="audio/*"
                  disabled={busy || !canCreate}
                  onChange={(e) => {
                    const recording = e.target.files?.[0];
                    e.target.value = "";
                    if (!recording) return;
                    void run(async () => {
                      if (recording.size > 64 * 1024 ** 2)
                        throw Error(tr("Maximal 64 MB pro Datei."));
                      await uploadRecording(recording, recording.name);
                      await refresh();
                    });
                  }}
                />
              </label>
            </div>
            {!files.length && (
              <p className="muted">
                {tr("Lade eine Aufnahme hoch, die du hier verarbeiten darfst.")}
              </p>
            )}
            {files.map((f) => (
              <button
                className={
                  "inbox-message " + (file?.id === f.id ? "active" : "")
                }
                disabled={busy}
                key={f.id}
                onClick={() => run(() => preview(f))}
              >
                <strong>{f.name}</strong>
                <small>{(f.size / 1024 ** 2).toFixed(1)} MB</small>
              </button>
            ))}
          </section>
          <section className="panel inbox-reading">
            {file ? (
              <>
                <span className="eyebrow">{tr("AUFNAHME")}</span>
                <h2>{file.name}</h2>
                <audio
                  controls
                  preload="metadata"
                  src={audio}
                  className="media-player"
                  aria-label={tr("Aufnahme abspielen")}
                />
                <p>
                  {tr(
                    "Die Aufnahme wird im Browser vorbereitet und als eigene WAV-Datei gespeichert. Erkennung auf deinem Server · maximal 15 Minuten / 32 MB.",
                  )}
                </p>
                <button
                  className="primary"
                  disabled={busy || !ready || !canCreate}
                  onClick={() =>
                    run(async () => {
                      const response = await fetch(
                        contentPath(file.id),
                      );
                      if (!response.ok)
                        throw Error(
                          tr("Die Aufnahme konnte nicht geladen werden."),
                        );
                      let converted: Blob;
                      try {
                        converted = await monoWav(await response.blob());
                      } catch (e) {
                        throw Error(tr((e as Error).message));
                      }
                      const name =
                        file.name.slice(0, 130) +
                        " – Spracherkennung " +
                        file.id.slice(0, 8) +
                        ".wav";
                      const hash = Array.from(
                        new Uint8Array(
                          await crypto.subtle.digest(
                            "SHA-256",
                            await converted.arrayBuffer(),
                          ),
                        ),
                      )
                        .map((v) => v.toString(16).padStart(2, "0"))
                        .join("");
                      const existing = await api(
                        (embedded ? "/media/library?name=" : "/files?name=") +
                          encodeURIComponent(name),
                      );
                      let input = existing[0];
                      if (input && input.sha256 !== hash)
                        throw Error(
                          tr(
                            "Eine andere vorbereitete Aufnahme existiert bereits. Bitte in Drive prüfen.",
                          ),
                        );
                      if (!input) {
                        input = await uploadRecording(converted, name);
                      }
                      const task = await submit("/media/transcribe", {

                        file_id: input.id,
                      });
                      await refresh();
                      if (!dirty) showTask(task);
                    })
                  }
                >
                  {tr("Lokal transkribieren")}
                </button>
              </>
            ) : (
              <Empty
                title={tr("Eine Aufnahme auswählen.")}
                text={tr("Die Wiedergabe startet erst durch dich.")}
                icon={Headphones}
              />
            )}
            {!ready && (
              <div className="inbox-send-review">
                <h3>{tr("Lokale Spracherkennung einrichten")}</h3>
                <p>
                  {tr(
                    "Einmalig rund 190 MB herunterladen. Danach wird die Sprache ohne Cloud-Anbieter auf dem Server erkannt.",
                  )}
                </p>
                {admin ? (
                  <button
                    disabled={busy}
                    onClick={() =>
                      run(async () => {
                        await api("/speech/setup", {});
                        await refresh();
                      })
                    }
                  >
                    {tr("Sprachmodell installieren")}
                  </button>
                ) : (
                  <p>
                    {tr(
                      "Die Serververwaltung kann das Sprachmodell installieren.",
                    )}
                  </p>
                )}
              </div>
            )}
          </section>
        </div>
      )}
      <section className="panel inbox-compose">
        <h2>
          {tr(
            tab === "meeting"
              ? "Aus Gespräch wird Klarheit."
              : "Deine Quellen. Deine Radioausgabe.",
          )}
        </h2>
        <p>
          {tr(
            tab === "meeting"
              ? "Füge ein Transkript ein oder übernimm ein fertiges Ergebnis aus der Liste."
              : "Wähle Texte und Notizen für ein natürliches Hörskript.",
          )}
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              const task = await submit("/media/script", {

                mode: tab,
                text,
                attachments,
                language,
                minutes,
              });
              setText("");
              setAttachments([]);
              showTask(task);
            });
          }}
        >
          <fieldset
            className="calendar-fields"
            disabled={busy || recordingDirty || !canCreate || record?.archived}
          >
            <label>{tr("Titel")}<input aria-label={tr("Audio-Titel")} value={recordTitle} maxLength={200} onChange={event => setRecordTitle(event.target.value)}/></label>
            <button type="button" disabled={!recordTitle.trim() || !dirty} onClick={() => run(saveRecord)}><Save size={16}/>{tr("Speichern")}</button>
            <label>
              {tr(tab === "meeting" ? "Transkript" : "Quelltext")}
              <textarea
                aria-label={tr(tab === "meeting" ? "Transkript" : "Quelltext")}
                value={text}
                rows={8}
                maxLength={18000}
                onChange={(e) => setText(e.target.value)}
              />
            </label>
            <div className="inline-actions">
              <ContextPicker
                value={attachments}
                change={setAttachments}
              />
              <span>{tr("Notizen und Textdateien auswählen")}</span>
            </div>
            {attachments.length > 0 && (
              <p className="muted">
                {attachments.map((a) => a.title).join(" · ")}
              </p>
            )}
            <label>
              {tr("Ergebnissprache · leer übernimmt die Quellsprache")}
              <input
                value={language}
                maxLength={100}
                onChange={(e) => setLanguage(e.target.value)}
              />
            </label>
            {tab === "radio" && (
              <label>
                {tr("Ungefähre Länge")} · {minutes} min
                <input
                  type="range"
                  aria-label={tr("Ungefähre Länge")}
                  min={1}
                  max={20}
                  value={minutes}
                  onChange={(e) => setMinutes(Number(e.target.value))}
                />
              </label>
            )}
            <p className="muted">
              {tr(
                "Nur gewählte Texte gehen an deinen eingerichteten KI-Anbieter. Prüfe das Ergebnis vor der Weitergabe.",
              )}
            </p>
            <button
              className="primary"
              disabled={!text.trim() && !attachments.length}
            >
              {tr(
                tab === "meeting"
                  ? "Zusammenfassung erstellen"
                  : "Hörskript erstellen",
              )}
            </button>
          </fieldset>
        </form>
      </section>
      {tab === "radio" && (
        <section className="panel inbox-compose">
          <h2>{tr("Aus Text wird Stimme.")}</h2>
          <p className="muted">
            {tr(
              "Übernimm ein Hörskript aus den fertigen Aufträgen oder füge oben deinen Text ein. Die Vertonung läuft lokal weiter, auch wenn du den Browser schließt.",
            )}
          </p>
          {!voice.resources && (
            <p>
              {tr(
                "Die lokale Sprachausgabe benötigt mindestens 8 GB Server-RAM.",
              )}
            </p>
          )}
          {!voice.ready ? (
            <>
              <p>
                {tr(
                  "Einmalig rund 1,5 GB herunterladen. Keine Cloud-Stimme und keine Aufnahme einer Person nötig.",
                )}
              </p>
              {admin ? (
                <button
                  disabled={busy || !voice.resources}
                  onClick={() =>
                    run(async () => {
                      await api("/voice/setup", {});
                      await refresh();
                    })
                  }
                >
                  {tr("Stimme installieren")}
                </button>
              ) : (
                <p>
                  {tr(
                    "Die Serververwaltung kann das Sprachmodell installieren.",
                  )}
                </p>
              )}
            </>
          ) : (
            <div className="inline-actions">
              <label>
                {tr("Gesprochene Sprache")}
                <select
                  aria-label={tr("Gesprochene Sprache")}
                  value={voiceLanguage}
                  disabled={busy}
                  onChange={(e) => setVoiceLanguage(e.target.value)}
                >
                  {[
                    ["de", "Deutsch"],
                    ["en", "English"],
                    ["fr", "Français"],
                    ["it", "Italiano"],
                    ["es", "Español"],
                    ["pt", "Português"],
                    ["ru", "Русский"],
                    ["zh", "中文"],
                    ["ja", "日本語"],
                    ["ko", "한국어"],
                  ].map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="primary"
                disabled={
                  busy ||
                  !voice.resources ||
                  !text.trim() ||
                  !canCreate
                }
                onClick={() =>
                  run(async () => {
                    const task = await submit("/media/speak", {

                      text,
                      language: voiceLanguage,
                    });
                    setText("");
                    showTask(task);
                  })
                }
              >
                <Headphones size={17} />
                {tr("Text vertonen")}
              </button>
            </div>
          )}
        </section>
      )}
      <section className="panel inbox-accounts">
        <div className="panel-heading">
          <h2>{tr("Ergebnisse & Verlauf")}</h2>
          <button disabled={busy} onClick={() => run(refresh)}>
            {tr("Aktualisieren")}
          </button>
        </div>
        {!jobs.length && (
          <p className="muted">{tr("Noch keine Audio-Ergebnisse.")}</p>
        )}
        {jobs.map((t) => (
          <div className="list-row" key={t.id}>
            <div>
              <strong>{t.title}</strong>
              <p>{tr(states[t.state] || t.state)}</p>
            </div>
            <div className="inline-actions">
              {t.kind === "speech" &&
                t.state === "completed" &&
                t.artifact_id && <SpokenAudio file={t.artifact_id} embedded={embedded} />}
              {t.kind !== "speech" && t.state === "completed" && t.result && (
                <button
                  disabled={busy || dirty || t.result.length > 18000}
                  onClick={() => setText(t.result || "")}
                >
                  {tr("Text übernehmen")}
                </button>
              )}
              <button onClick={() => showTask(t)} disabled={busy || dirty}>
                {tr("Ansehen")}
              </button>
            </div>
          </div>
        ))}
      </section>
      {embedded && selectedTask && <CodeTaskDetails task={selectedTask}
        close={() => { setSelectedTask(null); void run(refresh); }}
        changed={value => setSelectedTask(current => current?.id === value.id && value.revision >= current.revision ? value : current)}>
        {selectedTask.kind === "speech" && selectedTask.state === "completed" && selectedTask.artifact_id &&
          <SpokenAudio file={selectedTask.artifact_id} embedded />}
      </CodeTaskDetails>}
    </>
  );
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
