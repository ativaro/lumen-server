import { useEffect, useState, useRef } from "react";
import { Headphones, Upload, RefreshCw } from "lucide-react";
import { api, states, type Space, type Task } from "./api";
import { ContextPicker, type Attachment } from "./context-picker";
import { monoWav } from "./audio";
import { Recorder } from "./recorder";
import { locale, tr } from "./i18n";
import { Empty, PageTitle } from "./ui";

type Recording = { id: string; name: string; mime: string; size: number };
export function Media({
  space,
  admin,
  onDirty,
  openTask,
}: {
  space: Space;
  admin: boolean;
  onDirty: (dirty: boolean) => void;
  openTask: (task: Task) => void;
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
  const attempt = useRef({ payload: "", key: "" });
  async function submit(path: string, payload: Record<string, unknown>) {
    const signature = path + JSON.stringify(payload);
    if (attempt.current.payload !== signature)
      attempt.current = { payload: signature, key: crypto.randomUUID() };
    return api(path, { ...payload, idempotency_key: attempt.current.key });
  }
  const [recordingDirty, setRecordingDirty] = useState(false);
  const dirty = !!text || !!attachments.length || recordingDirty;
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
  async function refresh() {
    const [f, t, s, v] = await Promise.all([
      api("/media/library?workspace=" + space.id),
      api("/media/tasks?workspace=" + space.id),
      api("/speech/status"),
      api("/voice/status"),
    ]);
    setFiles(f);
    setJobs(t);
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
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void run(refresh);
  }, [space.id]);
  async function preview(value: Recording) {
    const response = await fetch("/api/files/" + value.id + "/content");
    if (!response.ok)
      throw new Error(tr("Die Aufnahme konnte nicht geladen werden."));
    const blob = await response.blob();
    setAudio(URL.createObjectURL(new Blob([blob], { type: value.mime })));
    setFile(value);
  }
  return (
    <>
      <PageTitle
        eyebrow="LUMEN MEETING & RADIO"
        title={tr("Zuhören. Verstehen. Weiterdenken.")}
      />
      <div className="inbox-toolbar">
        <div className="segmented" aria-label={tr("Medien-Ansichten")}>
          {[
            ["meeting", "Meeting"],
            ["radio", "Radio"],
          ].map(([id, title]) => (
            <button
              key={id}
              aria-pressed={tab === id}
              disabled={recordingDirty}
              onClick={() => setTab(id)}
            >
              {title}
            </button>
          ))}
        </div>
        <button disabled={busy} onClick={() => run(refresh)}>
          <RefreshCw size={16} />
          {tr("Aktualisieren")}
        </button>
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {busy && <p role="status">{tr("Wird verarbeitet …")}</p>}
      {tab === "meeting" && (
        <Recorder
          disabled={busy || space.role === "reader"}
          onDirty={setRecordingDirty}
          save={async (blob, name) => {
            const data = new FormData();
            data.set("workspace", space.id);
            data.set("file", blob, name);
            const saved = await api("/files", data);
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
                  disabled={busy || space.role === "reader"}
                  onChange={(e) => {
                    const recording = e.target.files?.[0];
                    e.target.value = "";
                    if (!recording) return;
                    void run(async () => {
                      if (recording.size > 64 * 1024 ** 2)
                        throw Error(tr("Maximal 64 MB pro Datei."));
                      const data = new FormData();
                      data.set("workspace", space.id);
                      data.set("file", recording);
                      await api("/files", data);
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
                  disabled={busy || !ready || space.role === "reader"}
                  onClick={() =>
                    run(async () => {
                      const response = await fetch(
                        "/api/files/" + file.id + "/content",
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
                        "/files?workspace=" +
                          space.id +
                          "&name=" +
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
                        const form = new FormData();
                        form.set("workspace", space.id);
                        form.set("file", converted, name);
                        input = await api("/files", form);
                      }
                      const task = await submit("/media/transcribe", {
                        workspace_id: space.id,
                        file_id: input.id,
                      });
                      await refresh();
                      if (!dirty) openTask(task);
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
                workspace_id: space.id,
                mode: tab,
                text,
                attachments,
                language,
                minutes,
              });
              setText("");
              setAttachments([]);
              openTask(task);
            });
          }}
        >
          <fieldset
            className="calendar-fields"
            disabled={busy || recordingDirty || space.role === "reader"}
          >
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
                workspace={space.id}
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
                  space.role === "reader"
                }
                onClick={() =>
                  run(async () => {
                    const task = await submit("/media/speak", {
                      workspace_id: space.id,
                      text,
                      language: voiceLanguage,
                    });
                    setText("");
                    openTask(task);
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
          <h2>{tr("Deine Medienaufträge")}</h2>
          <button disabled={busy} onClick={() => run(refresh)}>
            {tr("Aktualisieren")}
          </button>
        </div>
        {!jobs.length && (
          <p className="muted">{tr("Noch keine Medienaufträge.")}</p>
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
                t.artifact_id && <SpokenAudio file={t.artifact_id} />}
              {t.kind !== "speech" && t.state === "completed" && t.result && (
                <button
                  disabled={busy || dirty || t.result.length > 18000}
                  onClick={() => setText(t.result || "")}
                >
                  {tr("Text übernehmen")}
                </button>
              )}
              <button onClick={() => openTask(t)} disabled={busy || dirty}>
                {tr("Ansehen")}
              </button>
            </div>
          </div>
        ))}
      </section>
    </>
  );
}

export function SpokenAudio({ file }: { file: string }) {
  return (
    <audio
      controls
      preload="none"
      className="media-player"
      aria-label={tr("Vertonung anhören")}
    >
      <source src={"/api/files/" + file + "/content"} type="audio/wav" />
    </audio>
  );
}
