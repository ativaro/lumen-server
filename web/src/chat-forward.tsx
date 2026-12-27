// The existing forwarding dialog sends a selection with one stable key per destination. The server reads the
// originals, checks every right and returns the chat to open, including for a person with no conversation yet.
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { Face } from "./chat-face";
import { attachedSaid, cardTitle, guestsSaid, readersSaid, type Card } from "./chat-links";
import { Modal } from "./chat-make";
import { tr } from "./i18n";

export type Target = { id: string; title: string; group: boolean; icon: string; person: string; guests?: boolean };
type Person = { id: string; name: string };

/** `links`: what the forwarded messages carry; what is one's own among it, the readers there can then read, and what
 *  one only reads here or may not see at all stays behind. `files`: they carry attached files, each of which goes on as one's own (one's own
 *  file as it is, another's as a copy) and is read there too. */
export function ForwardDialog({ from, messages, what, chats, links, files, close, done }: {
  from: string; messages: string[]; what: string; chats: Target[]; links: Card[]; files: boolean; close: () => void; done: (to: Target) => void;
}) {
  const linked = links.some(link => link.own), lends = linked || files;
  const stays = [...new Set(links.filter(link => link.read || link.locked).map(cardTitle))].join(", ");
  const [busy, setBusy] = useState(""), [error, setError] = useState(""), [filter, setFilter] = useState("");
  const [people, setPeople] = useState<Person[] | null>(null), [peopleError, setPeopleError] = useState("");
  const keys = useRef(new Map<string, string>()), sending = useRef(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setPeopleError("");
    void api<{ people: Person[] }>("/chats/people").then(
      result => { if (active) setPeople(result.people); },
      e => { if (active) setPeopleError((e as Error).message); },
    );
    return () => { active = false; };
  }, [attempt]);
  async function go(target: Target, newChat = false) {
    if (sending.current) return;
    sending.current = true;
    setBusy(target.id); setError("");
    // A direct chat can appear in the live list after the server saved it but its answer was lost.
    // Keep the person's key when that target moves from “Personen” into the chat list.
    const destination = target.group ? `chat:${target.id}` : `person:${target.person}`;
    const key = keys.current.get(destination) ?? crypto.randomUUID();
    keys.current.set(destination, key);
    try {
      const result = await api<{ to: string }>(`/chats/${from}/forward`, {
        messages, key, ...(newChat ? { person: target.person } : { to: target.id }), ...lends && { read: true },
      });
      done({ ...target, id: result.to });
    } catch (e) { setError((e as Error).message); }
    finally { sending.current = false; setBusy(""); }
  }
  const wanted = filter.trim().toLocaleLowerCase();
  const matches = (name: string) => name.toLocaleLowerCase().includes(wanted);
  const shown = chats.filter(chat => matches(chat.title));
  const newPeople = (people ?? []).filter(person => !chats.some(chat => !chat.group && chat.person === person.id) && matches(person.name));
  return <Modal title={tr("Weiterleiten an …")} close={close} dismissible={!busy}>
    <p className="muted ch-forwarding">{what}</p>
    {stays && <p className="muted ch-forwarding">{tr("Das geht nicht mit: {0}.").replace("{0}", () => stays)}</p>}
    {lends && <p className="muted ch-forwarding">{linked ? readersSaid(false, links) + (files ? " " + tr("Angehängte Dateien bleiben so, wie sie geschickt sind.") : "") : attachedSaid(false)}</p>}
    <input type="search" className="ch-filter" aria-label={tr("Chat oder Person suchen")} placeholder={tr("Chat oder Person suchen")} value={filter} onChange={event => setFilter(event.target.value)} />
    <ul className="ch-people">{shown.map(chat => <li key={chat.id}><button disabled={!!busy} aria-busy={busy === chat.id} onClick={() => void go(chat)}>
      <Face group={chat.group} icon={chat.icon} person={chat.person} name={chat.title} /><span>{chat.title}{lends && chat.guests && <small>{files ? tr("Gäste sehen angehängte Dateien.") : guestsSaid()}</small>}</span>
    </button></li>)}</ul>
    {newPeople.length > 0 && <><h3>{tr("Personen")}</h3><ul className="ch-people">{newPeople.map(person => <li key={person.id}><button disabled={!!busy} aria-busy={busy === person.id}
      onClick={() => void go({ id: person.id, person: person.id, title: person.name, group: false, icon: "" }, true)}>
      <Face group={false} person={person.id} name={person.name} /><span>{person.name}</span>
    </button></li>)}</ul></>}
    {!people && !peopleError && <p className="muted" role="status">{tr("Personen werden geladen …")}</p>}
    {peopleError && <div role="alert"><p className="error">{peopleError}</p><button className="secondary" disabled={!!busy} onClick={() => setAttempt(value => value + 1)}>{tr("Erneut versuchen")}</button></div>}
    {people && !shown.length && !newPeople.length && <p className="muted" role="status">{tr("Kein Chat und keine Person gefunden.")}</p>}
    {busy && <p className="muted" role="status">{tr("Wird weitergeleitet …")}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </Modal>;
}
