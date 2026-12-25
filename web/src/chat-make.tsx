// Create through the target app and keep the reference to the source message.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { calendarInput } from "./calendar-layout";
import type { CalendarInfo } from "./calendar-sharing";
import { calendarEventBody } from "./calendar-write";
import { cardTitle, openPage, type Card } from "./chat-links";
import type { InboxAccount } from "./inbox-accounts";
import { tr } from "./i18n";

export function Modal({ title, close, action, children, dismissible = true, done }: { title: string; close: () => void; action?: ReactNode; children: ReactNode; dismissible?: boolean; done?: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog ref={dialog} className="ch-dialog" aria-labelledby="ch-dialog-title" onClose={close} onCancel={event => { if (!dismissible) event.preventDefault(); }}>
    <h2 id="ch-dialog-title">{title}</h2>{children}
    <div className="ch-actions">{action}<button type="button" className="secondary" disabled={!dismissible} onClick={event => event.currentTarget.closest("dialog")?.close()}>{done ?? tr("Abbrechen")}</button></div>
  </dialog>;
}

type Choice = "task" | "event" | "note" | "reference" | "memory" | "household" | "bookmark" | "contact" | "mail_draft" | "code" | "vault" | "incident";
type ManagedSystem = { id: string; name: string; owner?: string; inventory?: string };
type Project = { id: string; title: string; revision: number; role: string; archived: boolean };
/** What of a message a project can take as material. */
const referable = ["file", "folder", "note", "project_task"];
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const tomorrow = () => { const at = new Date(); at.setDate(at.getDate() + 1); at.setHours(18, 0, 0, 0); return calendarInput(at.toISOString()); };

export function MakeDialog({ path, chat, message, text, links, project, close, done }: {
  path: string; chat: string; message: string; text: string; links: Card[]; project?: Card | null; close: () => void; done: (said: string) => void;
}) {
  const [choice, setChoice] = useState<Choice>("task");
  const [owner, setOwner] = useState<Project | null>(null);
  const [calendars, setCalendars] = useState<CalendarInfo[] | null>(null), [calendar, setCalendar] = useState("");
  const [accounts, setAccounts] = useState<InboxAccount[] | null>(null), [account, setAccount] = useState("");
  const [systems, setSystems] = useState<ManagedSystem[] | null>(null), [system, setSystem] = useState("");
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  // A window of Lumen Desktop shows Chat only, and the vault is a page of its own: there the message opens in the browser.
  const outside = choice === "vault" && isDesktopPresentation();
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
  }, [project?.id]);

  // Asked for only when she picks an appointment: a device without the right hears of it then, not on opening.
  useEffect(() => {
    if (choice !== "event" || calendars) return;
    const controller = new AbortController();
    void api<CalendarInfo[]>("/calendar/local", undefined, undefined, controller.signal).then(rows => {
      if (controller.signal.aborted) return;
      const mine = rows.filter(row => !row.archived && (row.role === "owner" || row.role === "editor"));
      setCalendars(mine); setCalendar(mine[0]?.id ?? "");
    }, e => { if (!controller.signal.aborted) setError((e as Error).message); });
    return () => controller.abort();
  }, [choice, calendars]);

  useEffect(() => {
    if (choice !== "mail_draft" || accounts) return;
    const controller = new AbortController();
    void api<InboxAccount[]>("/inbox/accounts", undefined, undefined, controller.signal).then(rows => {
      if (!controller.signal.aborted) {
        setAccounts(rows);
        setAccount(rows.length === 1 ? rows[0].id : "");
      }
    }, e => { if (!controller.signal.aborted) setError((e as Error).message); });
    return () => controller.abort();
  }, [choice, accounts]);

  useEffect(() => {
    if (choice !== "incident" || systems) return;
    const controller = new AbortController();
    void api<ManagedSystem[]>("/infrastructure/report-systems", undefined, undefined, controller.signal)
      .then(rows => { if (!controller.signal.aborted) setSystems(rows); },
        e => { if (!controller.signal.aborted) setError((e as Error).message); });
    return () => controller.abort();
  }, [choice, systems]);

  async function make(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget), title = String(data.get("title") ?? "").trim();
    setBusy(true); setError("");
    try {
      let thing: { kind: string; id: string }, app = "";
      // Apps that accept from_message record the reference in the same transaction.
      let recorded = false;
      if (choice === "vault") {
        close();
        openPage("vault", { kind: "vault_from_chat", id: chat, task: message });
        return;
      }
      if (choice === "incident") {
        const target = systems!.find(row => row.id === system)!;
        await api(`/infrastructure/systems/${system}/report${target.owner ? "?owner=" + target.owner : ""}`, { from_message: message });
        done(tr("Die Meldung steht in der Zeitleiste des Störfalls."));
        return;
      }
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
      } else if (choice === "contact") {
        const made = await api<{ id: string }>("/inbox/contacts", { id: operation.current, name: title,
          email: String(data.get("email") ?? "").trim(), note: text, from_message: message });
        thing = { kind: choice, id: made.id }; app = "Kontakte"; recorded = true;
      } else if (choice === "mail_draft") {
        const made = await api<{ id: string }>("/inbox/drafts", { id: operation.current, account_id: account,
          subject: title, body: text, from_message: message });
        thing = { kind: choice, id: made.id }; app = "Inbox"; recorded = true;
      } else if (choice === "code") {
        const made = await api<{ id: string }>("/code-library?operation_id=" + operation.current, { kind: "code",
          title, definition: { prompt: text || title }, from_message: message });
        thing = { kind: choice, id: made.id }; app = "Code & Automation"; recorded = true;
      } else if (choice === "household") {
        saved.current.household ??= (await api<{ id: string }>("/household/" + operation.current,
          { id: operation.current, kind: String(data.get("type")), title, notes: text }, "PUT")).id;
        thing = { kind: "household", id: saved.current.household! }; app = "Geräte & Verträge";
      } else if (choice === "bookmark") {
        saved.current.bookmark ??= (await api<{ tiles: { id: string }[] }>("/bookmarks", { tiles: [{ url: address, name: title.slice(0, 80) }] })).tiles[0].id;
        thing = { kind: "bookmark", id: saved.current.bookmark! }; app = "Lesezeichen";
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
    : outside ? tr("Den Tresor zeigt dieses Fenster nicht. Wähle im Browser bei der Nachricht noch einmal „Daraus anlegen“.")
    : choice === "vault" ? tr("Im persönlichen Tresor kannst du die Notiz vor dem Speichern bearbeiten.")
    : choice === "incident" ? tr(systems?.length === 0 ? "Du verwaltest kein System." : "Die Nachricht wird als Systemalarm gemeldet. Ein offener Störfall wird fortgeschrieben.")
    : choice === "contact" ? tr("Die Nachricht wird als Notiz im eigenen Adressbuch gespeichert.")
    : choice === "mail_draft" ? tr(accounts?.length === 0 ? "Verbinde zuerst ein Mailkonto in Inbox." : "Der Nachrichtentext wird als Entwurf ohne Empfänger gespeichert.")
    : choice === "code" ? tr("Der Nachrichtentext wird als Auftrag im neuen Code-Projekt gespeichert.")
    : choice === "household" ? tr("Entsteht in Geräte & Verträge. Nur du siehst es.")
    : choice === "bookmark" ? say("Entsteht als dein Lesezeichen auf deiner Startseite für {0}.", address ?? "")
    : choice === "reference" ? say("Wird Material im Projekt {0}. Keine Kopie, niemand bekommt dadurch neue Rechte.", owner?.title ?? "")
    : calendars && !calendars.length ? tr("Es gibt keinen Kalender, in den du schreiben darfst. Lege in Kalender einen an.")
    : say("Entsteht im Kalender „{0}“. Wer den Kalender sieht, sieht den Termin.", calendars?.find(row => row.id === calendar)?.title ?? "");

  return <Modal title={tr("Daraus anlegen")} close={close}
    action={outside ? <a className="primary" href={`/?app=chat&chat=${chat}&message=${message}`} target="_blank" rel="noopener noreferrer"
      onClick={() => setTimeout(close)}>{tr("Im Browser öffnen")}</a>
      : <button className="primary" form="ch-make" disabled={busy || choice === "event" && !calendar || choice === "mail_draft" && !account || choice === "incident" && !system}>{tr(choice === "vault" ? "Im Tresor öffnen" : choice === "incident" ? "Melden" : "Anlegen")}</button>}>
    <form id="ch-make" onSubmit={make}>
      <label className="ch-field">{tr("Was")}<select value={choice} disabled={busy} onChange={event => { setChoice(event.target.value as Choice); setError(""); }}>
        <option value="task">{tr("Aufgabe")}</option>
        <option value="event">{tr("Termin")}</option>
        <option value="note">{tr("Notiz")}</option>
        <option value="memory">{tr("Gedächtnis")}</option>
        <option value="contact">{tr("Kontakt")}</option>
        <option value="mail_draft">{tr("Mail-Entwurf")}</option>
        <option value="vault">{tr("Tresor-Eintrag")}</option>
        <option value="incident">{tr("Störfall")}</option>
        <option value="code">{tr("Code-Projekt")}</option>
        <option value="household">{tr("Eintrag in Geräte & Verträge")}</option>
        {address && <option value="bookmark">{tr("Lesezeichen auf der Startseite")}</option>}
        {owner && things.length > 0 && <option value="reference">{tr("Projektbezug")}</option>}
      </select></label>
      {choice === "reference" ? <label className="ch-field">{tr("Anhang")}<select name="thing">
        {things.map((card, at) => <option key={at} value={at}>{cardTitle(card)}</option>)}
      </select></label>
        : choice === "vault" ? null : choice === "incident" ? <label className="ch-field">{tr("System")}<select aria-label={tr("System")} required value={system}
          onChange={event => setSystem(event.target.value)} disabled={busy || !systems?.length}>
          <option value="">{tr(systems === null ? "Wird geladen …" : "System auswählen")}</option>
          {systems?.map(row => <option key={row.id} value={row.id}>{row.name}{row.owner && " · " + row.inventory}</option>)}
        </select></label> : <label className="ch-field">{tr(choice === "contact" ? "Name" : choice === "mail_draft" ? "Betreff" : "Titel")}<input name="title" required maxLength={120} defaultValue={text.split("\n")[0].slice(0, 120) || tr("Aus dem Chat")} /></label>}
      {choice === "contact" && <label className="ch-field">{tr("E-Mail-Adresse")}<input name="email" type="email" maxLength={254}
        defaultValue={text.match(/[^\s<>()@,;:]+@[^\s<>()@,;:]+\.[^\s<>()@,;:.!?]+/u)?.[0] ?? ""} /></label>}
      {choice === "mail_draft" && <label className="ch-field">{tr("Mailkonto")}<select value={account}
        disabled={busy || !accounts?.length} required onChange={event => setAccount(event.target.value)}>
        {!account && <option value="">{tr(accounts === null ? "Wird geladen …" : "Konto auswählen")}</option>}
        {accounts?.map(row => <option value={row.id} key={row.id}>{row.title} · {row.address}</option>)}
      </select></label>}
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
