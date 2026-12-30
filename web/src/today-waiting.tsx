// „Worauf Lumen wartet“ on the start page: the wakes Lumen set for itself and the mail that waits for a reply.
import { useEffect, useRef, useState } from "react";
import { ChevronRight } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { plannedLabel, routineTime } from "./routine-words";
import { liveRefresh } from "./live-refresh";
import { refreshQueue } from "./refresh-queue";
import { useChats } from "./routine-chat";
import { isWake, wakeLine, wakeTitle } from "./routine-wakes";
import type { Action, Routine } from "./routines";

type Mail = { reference_id: string; subject: string; followup_at: string | null };
type Row = { id: string; title: string; line: string; notes?: (string | false)[]; open?: () => void; end?: () => void };
const due = (mail: Mail) => mail.followup_at ? Date.parse(mail.followup_at) : Infinity;
// A wake that ends before its next start waits for nothing. The one that only carries a quiet time is such a wake, and
// „Beenden“ on it would lift the quiet time.
const runs = (wake: Routine) => !wake.ended && !(wake.until && wake.next_run && Date.parse(wake.until) <= Date.parse(wake.next_run));

export function Waiting({ me, action, openConversation, openMail }: {
  me: string; action: Action; openConversation: (id: string) => Promise<unknown>; openMail: (id: string) => void;
}) {
  const [wakes, setWakes] = useState<Routine[]>([]), [mails, setMails] = useState<Mail[]>([]), [all, setAll] = useState(false);
  const [failed, setFailed] = useState<{ id: string; text: string }>(), heading = useRef<HTMLHeadingElement>(null);
  // Each read stands for itself: what cannot be read, or may not, is left out and the rest shows.
  const load = () => Promise.all([
    api<Routine[]>("/routines?waiting=true").then(rows => rows.filter(row => row.check_last?.open || (isWake(row) && runs(row)))).catch(() => []).then(setWakes),
    // one page, 200 mails; follow `next` once somebody waits for more.
    api<{ items: Mail[] }>("/inbox/organized?view=waiting").then(page => [...page.items].sort((a, b) => due(a) - due(b))).catch(() => []).then(setMails),
  ]).then(() => {});
  useEffect(() => {
    const reads = refreshQueue(load, 1000), stop = liveRefresh(() => reads.request(), 60000,
      kind => /^((routine|inbox|notification)\.|task\.(created|completed)$)|^reset$/.test(kind));
    reads.request();
    return () => { stop(); reads.dispose(); };
  }, []);
  // The names of her chats are only asked for where one is waited on.
  useChats(wakes.some(wake => wake.chat_id) ? me : "");
  // A failure is said at its row: the message of the page stands at its top, out of sight.
  const end = async (id: string) => {
    setFailed(undefined);
    try { await api("/routines/" + id, undefined, "DELETE"); }
    catch (error) { return setFailed({ id, text: (error as Error).message }); }
    await load();
    // Only while the focus is still here: a slow answer must not pull her out of the field she went on to.
    const at = document.activeElement;
    if (at === document.body || heading.current?.closest("section")?.contains(at)) heading.current?.focus({ preventScroll: true });
  };
  const rows: Row[] = [
    ...wakes.map(wake => ({
      id: wake.id, title: wakeTitle(wake) || wake.prompt.trim().split("\n")[0], line: wake.check_last?.open
        ? [tr("Soll gelten:") + " " + wake.check_claim, tr("es fehlt:") + " " + wake.check_last.open + (wake.check_last.partial ? " (" + tr(wake.check_last.partial) + ")" : "")].join(" · ") : wakeLine(wake),
      open: wake.wake_conversation ? () => void action(() => openConversation(wake.wake_conversation!)) : undefined,
      // As under Routinen. The reason of a stopped one stays there: it names a button this card does not have.
      notes: [
        wake.enabled && !!wake.project_error && tr(wake.project_error),
        wake.trigger === "external" && !wake.event_key && tr("Noch kein Schlüssel: ohne ihn kommt kein Ereignis an."),
      ],
      end: isWake(wake) && runs(wake) ? () => void end(wake.id) : undefined,
    })),
    ...mails.map(mail => ({
      id: mail.reference_id, title: mail.subject || tr("Ohne Betreff"),
      line: tr("Vermerkt: wartet auf eine Antwort") + (mail.followup_at ? " · " + plannedLabel(mail.followup_at, "Nachfassen am", "Nachfassen fällig seit") + " " + routineTime(mail.followup_at) : ""),
      open: () => openMail(mail.reference_id),
    })),
  ];
  if (!rows.length) return null;
  return (
    <section className="today-steps today-waiting" aria-labelledby="today-waiting">
      <div className="section-title"><h2 id="today-waiting" ref={heading} tabIndex={-1}>{tr("Worauf Lumen wartet")}</h2></div>
      <ul>
        {(all ? rows : rows.slice(0, 5)).map(({ id, title, line, notes, open, end }) => {
          const text = <span><strong>{title}</strong><small>{line}</small>{notes?.map(note => note && <small key={note}>{note}</small>)}</span>;
          return <li key={id}>
            {open ? <button type="button" onClick={open}>{text}<ChevronRight size={18} /></button> : <div>{text}</div>}
            {end && <button type="button" className="secondary" aria-label={tr("Beenden") + ": " + title} onClick={end}>{tr("Beenden")}</button>}
            {failed?.id === id && <p role="alert" className="error" ref={said => said?.scrollIntoView({ block: "nearest" })}>{failed.text}</p>}
          </li>;
        })}
      </ul>
      {rows.length > 5 && <button type="button" className="text-button" aria-expanded={all} onClick={() => setAll(!all)}>
        {all ? tr("Weniger") : tr("Alle {0} anzeigen").replace("{0}", String(rows.length))}
      </button>}
    </section>
  );
}
