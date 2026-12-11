// „Weiterleiten“: the words, file and references of a message go on as a new message of this person into another chat
// of hers. The server copies them; the page names only the chat and says what it is about.
import { useRef, useState } from "react";
import { api } from "./api";
import { Face } from "./chat-face";
import { Modal } from "./chat-make";
import { tr } from "./i18n";

export type Target = { id: string; title: string; group: boolean; icon: string; person: string };

export function ForwardDialog({ from, message, what, chats, close, done }: {
  from: string; message: string; what: string; chats: Target[]; close: () => void; done: (to: Target) => void;
}) {
  const [busy, setBusy] = useState(""), [error, setError] = useState(""), [filter, setFilter] = useState("");
  // The same dialog puts a message into one chat once: trying again after a failure repeats it instead of adding another.
  const keys = useRef(new Map<string, string>());
  async function go(target: Target) {
    setBusy(target.id); setError("");
    const key = keys.current.get(target.id) ?? crypto.randomUUID();
    keys.current.set(target.id, key);
    try {
      await api(`/chats/${from}/messages/${message}/forward`, { to: target.id, key });
      done(target);
    } catch (e) { setError((e as Error).message); setBusy(""); }
  }
  const wanted = filter.trim().toLocaleLowerCase();
  const shown = wanted ? chats.filter(chat => chat.title.toLocaleLowerCase().includes(wanted)) : chats;
  return <Modal title={tr("Weiterleiten an …")} close={close}>
    <p className="muted ch-forwarding">{what}</p>
    {chats.length > 8 && <input type="search" className="ch-filter" aria-label={tr("Chat suchen")} placeholder={tr("Chat suchen")} value={filter} onChange={event => setFilter(event.target.value)} />}
    <ul className="ch-people">{shown.map(chat => <li key={chat.id}><button disabled={!!busy} aria-busy={busy === chat.id} onClick={() => void go(chat)}>
      <Face group={chat.group} icon={chat.icon} person={chat.person} name={chat.title} /><span>{chat.title}</span>
    </button></li>)}</ul>
    {error && <p className="error" role="alert">{error}</p>}
  </Modal>;
}
