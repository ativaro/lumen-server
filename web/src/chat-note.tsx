// A note written together, beside its chat: the same editor as in Notes. It saves itself (`note-save`), shows what
// others wrote in her next typing pause, who else has it open and who wrote a paragraph last. Only the text.
import { useEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { X } from "lucide-react";
import { api } from "./api";
import { uiLanguage, tr } from "./i18n";
import { liveStream } from "./live-refresh";
import { Loading } from "./loading";
import { NoteEditor, type Mark } from "./note-editor";
import { drop, editNote, endNote, heldNote, sameText, watchNotes, type Draft, type SaveState, type Send } from "./note-save";
import { SaveStatus, UnsavedText } from "./note-status";
import "./knowledge.css";

type Shared = Draft & {updated: string; marks: (Mark & {lumen?: boolean})[]};

export function ChatNote({path, from, close}: {path: string; from: string; close: () => void}) {
  // Its own name among the unsaved notes: the same note saved in Notes goes another way.
  const key = "chat:" + path;
  const [doc, setDoc] = useState<Shared>(), [here, setHere] = useState<string[]>([]),
    [saving, setSaving] = useState<{state: SaveState; error: string}>({state: "saved", error: ""}),
    [gone, setGone] = useState<"" | "ended" | "error">(""), [kept, setKept] = useState("");
  // What the editor has now, the saved state she types on, and the newest revision the stream told.
  const shown = useRef<Shared | undefined>(undefined), saved = useRef<Shared | undefined>(undefined), told = useRef(0);
  // A paragraph Lumen wrote for somebody says so.
  const marks = useMemo(() => doc?.marks.map(mark => mark.lumen
    ? {line: mark.line, by: tr("Lumen für {name}").replace("{name}", () => mark.by)} : mark), [doc?.marks]);
  const send: Send = (base, sent, operation) => api<Shared>(path,
    {revision: base.revision, body: sent.body, base: {body: base.body}, operation_id: operation},
    "PATCH", undefined, {keepalive: true}).then(note => ({...note, id: key}));
  function ended() {
    const held = heldNote(key);
    if (held) { setKept(held.draft.body); endNote(key); }
    setGone("ended");
  }
  // False once the server says this person cannot write here any more.
  async function load() {
    try {
      const found = {...await api<Shared>(path), id: key};
      const held = heldNote(key);
      // What she typed meanwhile stays; her save brings the rest in.
      if (held) flushSync(() => { shown.current = held.draft as Shared; setDoc(shown.current); });
      else if (!shown.current || found.revision >= shown.current.revision) {
        if (shown.current && sameText(found.body, shown.current.body)) found.body = shown.current.body;
        flushSync(() => { shown.current = saved.current = found; setDoc(found); });
      }
      setGone("");
    } catch (error) {
      if ([403, 404].includes((error as {status?: number}).status ?? 0)) { ended(); return false; }
      setGone("error");
    }
    return true;
  }
  useEffect(() => watchNotes((id, held, answered) => {
    if (id !== key) return;
    const show = () => {
      shown.current = held.draft as Shared;
      setDoc(shown.current);
      setSaving({state: held.state, error: held.error});
      if (held.state === "ended") { setKept(held.draft.body); setGone("ended"); }
    };
    if (answered) flushSync(show); else show();
    if (held.state === "saved") {
      saved.current = held.draft as Shared;
      // Somebody wrote while hers was on its way.
      if (told.current > held.draft.revision) void load();
    }
  }), [key]);
  useEffect(() => {
    const held = heldNote(key);
    if (held) { saved.current = held.base as Shared; setSaving({state: held.state, error: held.error}); }
    void load();
    let cut = false;  // the stream was closed on us: once one is back, the note is read again, written meanwhile or not
    const live = liveStream("/api" + path + "/live", source => {
      source.addEventListener("state", event => {
        const said = JSON.parse((event as MessageEvent).data) as {revision: number; here: string[]};
        told.current = said.revision;
        setHere(said.here);
        if (cut || !heldNote(key) && shown.current && said.revision > shown.current.revision) { cut = false; void load(); }
      });
      source.addEventListener("ended", () => { source.close(); ended(); });
      // Refused when opened anew: the read says whether it has ended.
      source.onerror = () => { if (source.readyState === EventSource.CLOSED) { cut = true; void load().then(still => { if (!still) live.close(); }); } };
    });
    return () => live.close();
  }, [path]);
  function change(body: string) {
    const next = {...shown.current!, body};
    shown.current = next;
    setDoc(next);
    editNote(saved.current!, next, send);
  }
  function leave() {
    if (gone === "ended" && doc) drop(key, doc);
    close();
  }
  return <aside className="ch-side ch-read ch-write" id="ch-side" aria-label={doc?.title || tr("Notiz")}
    onKeyDown={event => { if (event.key === "Escape" && !event.defaultPrevented && !(event.target instanceof HTMLInputElement)) leave(); }}>
    <div className="ch-sidehead">
      <div className="cs-title"><h2 tabIndex={-1} ref={heading => { if (heading && !heading.dataset.focused) { heading.dataset.focused = "1"; heading.focus(); } }}>{gone === "ended" ? tr("Mitschreiben beendet") : doc?.title || tr("Wird geladen …")}</h2></div>
      <button type="button" className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={leave}><X size={18} aria-hidden="true" /></button>
    </div>
    <div className="ch-sidebody">
      {gone === "ended" ? <>
        <p role="status">{tr("Beendet, oder es gibt das nicht mehr.")}</p>
        {kept && <UnsavedText text={kept} action={fn => fn()} discard={() => { setKept(""); if (doc) drop(key, doc); }} />}
      </> : <>
        <small>{[tr("Von {0}").replace("{0}", () => from), here.length ? tr("Auch hier: {0}").replace("{0}", () => new Intl.ListFormat(uiLanguage()).format(here)) : ""].filter(Boolean).join(" · ")}</small>
        {!doc && !gone && <Loading />}
        {gone === "error" && <><p className="error" role="alert">{tr("Gerade nicht lesbar.")}</p><button type="button" className="secondary" onClick={() => void load()}>{tr("Noch einmal")}</button></>}
        {doc && <NoteEditor value={doc.body} readOnly={false} onChange={change} marks={marks} />}
        {doc && <p className="muted ch-write-state">
          <SaveStatus state={saving.state} error={saving.error} />
          {saving.state === "refused" && <button type="button" className="secondary" onClick={() => { setKept(doc.body); drop(key, saved.current!); shown.current = undefined; void load(); }}>{tr("Aktuellen Stand laden")}</button>}
        </p>}
        {kept && <UnsavedText text={kept} action={fn => fn()} discard={() => setKept("")} />}
      </>}
    </div>
  </aside>;
}
