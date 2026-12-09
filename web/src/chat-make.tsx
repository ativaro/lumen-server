// "Daraus anlegen": a task, appointment, note, project reference, memory, tile or entry in Geräte & Verträge made
// from a message with the apps' own ways, and the reference that makes both lead to each other. The chat creates
// nothing of its own.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api } from "./api";
import { calendarInput } from "./calendar-layout";
import type { CalendarInfo } from "./calendar-sharing";
import { calendarEventBody } from "./calendar-write";
import { cardTitle, type Card } from "./chat-links";
import { tr } from "./i18n";

export function Modal({ title, close, action, children }: { title: string; close: () => void; action?: ReactNode; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="ch-dialog" aria-labelledby="ch-dialog-title" onClose={close}>
    <h2 id="ch-dialog-title">{title}</h2>{children}
    <div className="ch-actions">{action}<button type="button" className="secondary" onClick={event => event.currentTarget.closest("dialog")?.close()}>{tr("Abbrechen")}</button></div>
  </dialog>;
}

type Choice = "task" | "event" | "note" | "reference" | "memory" | "household" | "bookmark";
type Project = { id: string; title: string; revision: number; role: string; archived: boolean };
/** What of a message a project can take as material. */
const referable = ["file", "folder", "note", "project_task"];
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const tomorrow = () => { const at = new Date(); at.setDate(at.getDate() + 1); at.setHours(18, 0, 0, 0); return calendarInput(at.toISOString()); };

export function MakeDialog({ path, message, text, links, project, close, done }: {
  path: string; message: string; text: string; links: Card[]; project?: Card | null; close: () => void; done: (said: string) => void;
}) {
  const [choice, setChoice] = useState<Choice>("task");
  const [owner, setOwner] = useState<Project | null>(null);
  const [calendars, setCalendars] = useState<CalendarInfo[] | null>(null), [calendar, setCalendar] = useState("");
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  // The same dialog creates one thing: trying again after a failure repeats it instead of adding another.
  const operation = useRef(crypto.randomUUID());
  // A tile and an entry in Geräte & Verträge have no such repeat: what already exists is only recorded again.
  const saved = useRef<Partial<Record<Choice, string>>>({});
  // A tile needs an address; it is offered for a message that names one.
  const address = text.match(/https?:\/\/[^\s<>"']+/i)?.[0].replace(/[.,;:!?)\]]+$/, "");
  const things = links.filter(card => !card.locked && referable.includes(card.kind!));
  useEffect(() => {
    // The group's project counts only for who may write into it.
    if (project?.id) void api<{ project: Project }>("/project-collections/" + project.id)
      .then(found => { if (found.project.role !== "reader" && !found.project.archived) setOwner(found.project); }, () => undefined);
    void api<CalendarInfo[]>("/calendar/local").then(rows => {
      const mine = rows.filter(row => !row.archived && (row.role === "owner" || row.role === "editor"));
      setCalendars(mine); setCalendar(mine[0]?.id ?? "");
    }, e => setError((e as Error).message));
  }, [project?.id]);

  async function make(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget), title = String(data.get("title") ?? "").trim();
    setBusy(true); setError("");
    try {
      let thing: { kind: string; id: string }, app = "";
      // A note, a memory and a project task take their message along, so the server records both at once; the rest
      // follows below.
      let recorded = false;
      if (choice === "reference") {
        const card = things[Number(data.get("thing") ?? 0)];
        const { project: now } = await api<{ project: Project }>("/project-collections/" + owner!.id);
        await api(`/project-collections/${owner!.id}/links`, { kind: card.kind, resource_id: card.id, revision: now.revision });
        thing = { kind: card.kind!, id: card.id! };
      } else if (choice === "note") {
        const made = await api<{ id: string }>("/documents", { kind: "note", title, body: text, operation_id: operation.current, from_message: message });
        thing = { kind: "note", id: made.id }; app = "Notes"; recorded = true;
      } else if (choice === "memory") {
        const made = await api<{ id: string }>("/documents", {
          kind: "memory", memory_kind: "fact", confirmed: false, title, body: text || title, operation_id: operation.current, from_message: message,
        });
        thing = { kind: "memory", id: made.id }; app = "Gedächtnis"; recorded = true;
      } else if (choice === "household") {
        saved.current.household ??= (await api<{ id: string }>("/household/" + operation.current,
          { id: operation.current, kind: String(data.get("type")), title, notes: text }, "PUT")).id;
        thing = { kind: "household", id: saved.current.household! }; app = "Geräte & Verträge";
      } else if (choice === "bookmark") {
        saved.current.bookmark ??= (await api<{ tiles: { id: string }[] }>("/bookmarks", { tiles: [{ url: address, name: title.slice(0, 80) }] })).tiles[0].id;
        thing = { kind: "bookmark", id: saved.current.bookmark! }; app = "Bookmarks";
      } else if (choice === "event") {
        const start = String(data.get("start"));
        const end = calendarInput(new Date(+new Date(start) + Number(data.get("minutes")) * 60000).toISOString());
        const made = await api<{ id: string }>(`/calendar/local/${calendar}/events`, calendarEventBody({
          id: operation.current, calendar_id: calendar, title, start, end, description: text, location: "", revision: 0,
        }));
        thing = { kind: "event", id: made.id }; app = "Kalender";
      } else if (owner) {
        const made = await api<{ id: string }>(`/project-collections/${owner.id}/tasks`, { id: operation.current, title, notes: text, from_message: message });
        thing = { kind: "project_task", id: made.id }; app = "Projekte"; recorded = true;
      } else {
        const made = await api<{ id: string }>("/inbox/tasks", { operation_id: operation.current, title, body: text, due: null });
        thing = { kind: "inbox_task", id: made.id }; app = "Inbox";
      }
      if (!recorded) await api(path, thing);
      done(app ? say("In {0} angelegt. Dort steht der Weg zurück.", tr(app)) : tr("Ins Projekt aufgenommen."));
    } catch (e) { setError((e as Error).message); setBusy(false); }
  }

  const hint = choice === "task" ? owner ? say("Entsteht in Projekte, {0}. Mitglieder des Projekts sehen sie.", owner.title) : tr("Entsteht als deine Aufgabe in Inbox. Nur du siehst sie.")
    : choice === "note" ? tr("Entsteht in deinen Notes. Nur du siehst sie.")
    : choice === "memory" ? tr("Entsteht in deinem Gedächtnis. Lumen nutzt sie erst, wenn du sie dort freigibst.")
    : choice === "household" ? tr("Entsteht in Geräte & Verträge. Nur du siehst es.")
    : choice === "bookmark" ? say("Entsteht als deine Kachel in Bookmarks für {0}.", address ?? "")
    : choice === "reference" ? say("Wird Material im Projekt {0}. Keine Kopie, niemand bekommt dadurch neue Rechte.", owner?.title ?? "")
    : calendars && !calendars.length ? tr("Es gibt keinen Kalender, in den du schreiben darfst. Lege in Kalender einen an.")
    : say("Entsteht im Kalender „{0}“. Wer den Kalender sieht, sieht den Termin.", calendars?.find(row => row.id === calendar)?.title ?? "");

  return <Modal title={tr("Daraus anlegen")} close={close}
    action={<button className="primary" form="ch-make" disabled={busy || choice === "event" && !calendar}>{tr("Anlegen")}</button>}>
    <form id="ch-make" onSubmit={make}>
      <label className="ch-field">{tr("Was")}<select value={choice} onChange={event => setChoice(event.target.value as Choice)}>
        <option value="task">{tr("Aufgabe")}</option>
        <option value="event">{tr("Termin")}</option>
        <option value="note">{tr("Notiz")}</option>
        <option value="memory">{tr("Erinnerung")}</option>
        <option value="household">{tr("Eintrag in Geräte & Verträge")}</option>
        {address && <option value="bookmark">{tr("Kachel")}</option>}
        {owner && things.length > 0 && <option value="reference">{tr("Projektbezug")}</option>}
      </select></label>
      {choice === "reference" ? <label className="ch-field">{tr("Anhang")}<select name="thing">
        {things.map((card, at) => <option key={at} value={at}>{cardTitle(card)}</option>)}
      </select></label>
        : <label className="ch-field">{tr("Titel")}<input name="title" required maxLength={120} defaultValue={text.split("\n")[0].slice(0, 120) || tr("Aus dem Chat")} /></label>}
      {choice === "household" && <label className="ch-field">{tr("Art")}<select name="type">
        <option value="contract">{tr("Vertrag")}</option>
        <option value="device">{tr("Gerät")}</option>
        <option value="event">{tr("Ereignis")}</option>
      </select></label>}
      {choice === "event" && <>
        {calendars && calendars.length > 1 && <label className="ch-field">{tr("Kalender")}<select value={calendar} onChange={event => setCalendar(event.target.value)}>
          {calendars.map(row => <option key={row.id} value={row.id}>{row.title}</option>)}
        </select></label>}
        <label className="ch-field">{tr("Beginn")}<input type="datetime-local" name="start" required defaultValue={tomorrow()} /></label>
        <label className="ch-field">{tr("Dauer in Minuten")}<input type="number" name="minutes" required min={1} max={10080} defaultValue={60} /></label>
      </>}
      <p className="muted">{hint}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </form>
  </Modal>;
}
