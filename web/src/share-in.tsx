// What another app shared with Lumen: a chat or „Lumen fragen“. Either way it only lands in the input there, and she
// sends it herself (`public/sw.js` took it, `takeShared` in chat-outbox keeps it until then).
import { useEffect, useRef, useState } from "react";
import { shareTargets, upload } from "./chat";
import { Face } from "./chat-face";
import { MESSAGE } from "./chat-files";
import type { Target } from "./chat-forward";
import { bytes, NoChat, offered } from "./chat-links";
import { Modal } from "./chat-make";
import { dropShared, type Shared } from "./chat-outbox";
import type { Attachment } from "./context-picker";
import { tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import "./chat.css";

export function ShareIn({ me, share, offline, close, toChat, toLumen, kept = true }: {
  me: string; share: Shared; offline: boolean;
  /** Off in Lumen Desktop, where nothing of it is stored: there is no "later", only "Abbrechen". */
  kept?: boolean;
  /** Gone from the screen; what was not handed over or discarded stays on the device. */
  close: () => void;
  /** Opens that chat; `false` where she stayed where she was. */
  toChat: (chat: string) => boolean;
  /** A new conversation with this in its input; absent where she may not ask Lumen. */
  toLumen?: (text: string, attachments: Attachment[]) => boolean;
}) {
  const [chats, setChats] = useState<Target[] | null>(null), [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(""), [error, setError] = useState("");
  // The upload ends after later renders of the page.
  const ask = useRef(toLumen); ask.current = toLumen;
  const uploaded = useRef(new Map<File, Attachment>());
  useEffect(() => { void shareTargets(me).then(setChats, e => { setChats([]); setError((e as Error).message); }); }, [me]);
  function chat(id: string) {
    offered.chat = id; offered.share = { ...share, done: () => void dropShared(me) };
    if (toChat(id)) close();
    else offered.chat = offered.share = undefined;
  }
  // Files go into her Drive first, as when she attaches them to a conversation herself.
  async function lumen() {
    setError("");
    try {
      const attachments: Attachment[] = [];
      for (const file of share.files) {
        let done = uploaded.current.get(file);
        if (!done) {
          setBusy(file.name);
          const saved = await upload(file, me, step => setBusy(`${file.name} · ${step}`), new AbortController().signal);
          uploaded.current.set(file, done = { id: saved.id, kind: "file", revision: saved.version, title: saved.name, mode: "reference" });
        }
        attachments.push(done);
      }
      if (ask.current?.(share.text, attachments)) { void dropShared(me); close(); }
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(""); }
  }
  const wanted = filter.trim().toLocaleLowerCase();
  const shown = (chats ?? []).filter(row => row.title.toLocaleLowerCase().includes(wanted));
  return <Modal title={tr(kept ? "In Lumen teilen" : "In Chat teilen")} close={close} dismissible={!busy} done={kept ? tr("Später") : undefined}
    action={kept && <button type="button" className="secondary ch-leave" disabled={!!busy} onClick={() => void dropShared(me).then(close)}>{tr("Verwerfen")}</button>}>
    <div className="ch-shared">
      {share.text && <p>{share.text}</p>}
      {share.files.length > 0 && <ul>{share.files.map((file, at) => <li key={at}>{file.name} <small>{bytes(file.size)}</small></li>)}</ul>}
    </div>
    {/* Below the box that scrolls: at the end of the words nobody would see it. */}
    {share.text.length > MESSAGE && <p className="muted">{tr("Der Text ist zu lang für eine Nachricht. Im Chat hängt er als Textdatei an.")}</p>}
    {toLumen && <ul className="ch-people"><li><button type="button" disabled={!!busy || offline} onClick={() => void lumen()}>
      <span className="ch-face" aria-hidden="true"><LumenHalo size={22} /></span><span>{tr("Lumen fragen")}{offline && <small>{tr("Geht erst wieder mit Verbindung.")}</small>}</span>
    </button></li></ul>}
    <input type="search" className="ch-filter" aria-label={tr("Chat suchen")} placeholder={tr("Chat suchen")} value={filter} onChange={event => setFilter(event.target.value)} />
    <ul className="ch-people">{shown.map(row => <li key={row.id}><button type="button" disabled={!!busy} onClick={() => chat(row.id)}>
      <Face group={row.group} icon={row.icon} person={row.person} name={row.title} /><span>{row.title}</span>
    </button></li>)}</ul>
    {!chats && <p className="muted" role="status">{tr("Chats werden geladen …")}</p>}
    {chats && !chats.length && !error && <NoChat disabled={!!busy} start={() => chat("")} />}
    {!!chats?.length && !shown.length && <p className="muted" role="status">{tr("Kein Chat gefunden.")}</p>}
    {busy && <p className="muted" role="status">{busy}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </Modal>;
}
