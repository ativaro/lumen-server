import { useEffect, useState } from "react";
import { AlarmClock, Copy } from "lucide-react";
import { api } from "./api";
import { tr, locale } from "./i18n";
import { startLabel, type Action, type Routine } from "./routines";
import { watchText } from "./routine-chat";

/** Wakes Lumen set for itself: each with its text word for word, when Lumen reports again, and a way to end it. */
export const isWake = (routine: Routine) => routine.origin === "lumen";

const events: Record<string, string> = {
  "document.changed": "bei einer geänderten Notiz",
  "file.created": "bei einer neuen Datei",
  "mail.received": "bei neuer Mail",
  "chat.message": "bei einer Nachricht in einem Chat",
  external: "bei einem externen Ereignis",
};

/** When Lumen reports again, in the words of the list. */
export function wakeLine(routine: Routine): string {
  if (!routine.enabled) return tr("Angehalten");
  const date = (value: string) => new Date(value).toLocaleString(locale());
  const until = routine.until ? " · " + tr("Bis ") + date(routine.until) : "";
  if (routine.awaits) {
    const what = routine.trigger === "computer.back" ? "Lumen meldet sich wieder, sobald dieser Rechner da ist: "
      : "Lumen meldet sich wieder, wenn der Befehl fertig ist auf: ";
    return tr(what) + (routine.awaits.name || tr("Lumens Rechner")) + until;
  }
  const event = events[routine.trigger];
  // An event wake has no time of its own: its next_run only paces the check for changes.
  const chat = watchText(routine);
  const from = routine.trigger === "mail.received" && routine.senders?.length ? tr("bei neuer Mail von {0}").replace("{0}", routine.senders.join(", "))
    : routine.trigger === "chat.message" ? chat.charAt(0).toLowerCase() + chat.slice(1) : "";
  const head = event ? tr("Lumen meldet sich wieder ") + (from || tr(event))
    : routine.next_run ? tr("Lumen meldet sich wieder am ") + date(routine.next_run) : tr("Lumen meldet sich wieder");
  const how = routine.once || event ? "" : " · " + startLabel(routine)[1];
  return head + how + until;
}

/** The name Lumen gave the wake (`titel`), if it is one: an older wake has the first line of its text as its name, and shows as before. */
export const wakeTitle = (wake: Routine) => wake.name && !wake.prompt.trim().startsWith(wake.name) ? wake.name : "";

export function Wakes({ rows, action, reload, openConversation }: {
  rows: Routine[]; action: Action; reload: () => Promise<void>; openConversation?: (id: string) => void;
}) {
  const [secret, setSecret] = useState<{ id: string; token: string; url: string } | null>(null);
  const [copied, setCopied] = useState(false);
  // With a daily budget below two runs nothing is left for the wakes (they take at most half of it).
  const [limit, setLimit] = useState<number | null>(null);
  useEffect(() => { api<{ limit: number }>("/automation-budget").then(budget => setLimit(budget.limit), () => setLimit(null)); }, [rows.length]);
  return (
    <section className="routine-wakes" aria-labelledby="routine-wakes-title">
      <h2 id="routine-wakes-title"><AlarmClock size={18} aria-hidden="true" />{tr("Von Lumen gesetzt")}</h2>
      <p className="muted">{tr("Diese Wecken hat sich Lumen selbst gesetzt, ohne dass du jedem zustimmen musstest. Jedes zählt im KI-Budget und wartet das Ende deiner Ruhezeit ab. Ein Wecken nach der Uhr hält an, wenn nichts dabei herauskommt. Du siehst jeden Auftrag im Wortlaut und kannst jedes beenden.")}</p>
      {limit !== null && limit < 2 && <p role="status">{tr("Dein KI-Budget erlaubt nur einen Lauf am Tag. Davon bekommen die Wecken nichts: Sie starten erst, wenn du das Budget unten erhöhst.")}</p>}
      {rows.length === 0
        ? <p role="status" className="muted">{tr("Lumen hat sich gerade nichts gesetzt.")}</p>
        : (
          <ul className="routine-events routine-wake-list">
            {rows.map(wake => (
              <li key={wake.id}>
                <article aria-label={tr("Wecken")}>
                  <div>
                    <span>
                      {wakeTitle(wake) && <strong>{wakeTitle(wake)}</strong>}
                      <p className="routine-wake-text">{wake.prompt}</p>
                      <small>{wakeLine(wake)}</small>
                      {wake.after_foreign && <small className="routine-wake-mark" role="status"><strong>{tr("Nach gelesenem fremdem Inhalt gesetzt")}</strong></small>}
                      {wake.edited && <small>{tr("Auftrag zuletzt geändert am ")}{new Date(wake.edited).toLocaleString(locale())}{tr(", von Lumen")}</small>}
                      {!!wake.pending?.length && <small>{tr("Ereignisse warten auf das Ende der Ruhezeit: ")}{wake.pending.length}</small>}
                      {wake.project_error && <small role="status">{tr(wake.project_error)}</small>}
                      {wake.trigger === "external" && !wake.event_key && <small>{tr("Noch kein Schlüssel: ohne ihn kommt kein Ereignis an.")}</small>}
                    </span>
                    <div className="routine-row-actions">
                      {wake.trigger === "external" && (
                        <button type="button" className="secondary" onClick={() => action(async () => {
                          const made = await api<{ token: string; url: string }>("/routines/" + wake.id + "/event-key", { revision: wake.revision }, "POST");
                          setSecret({ id: wake.id, token: made.token, url: made.url }); setCopied(false);
                          await reload();
                        })}>{tr(wake.event_key ? "Neuen Schlüssel erzeugen" : "Schlüssel einrichten")}</button>
                      )}
                      {!wake.enabled && (
                        <button type="button" onClick={() => action(async () => {
                          await api("/routines/" + wake.id, { enabled: true, revision: wake.revision }, "PATCH");
                          await reload();
                        })}>{tr("Weiterlaufen lassen")}</button>
                      )}
                      {openConversation && wake.wake_conversation && (
                        <button type="button" onClick={() => openConversation(wake.wake_conversation!)}>{tr("Gespräch öffnen")}</button>
                      )}
                      <button type="button" className="secondary" onClick={() => action(async () => {
                        await api("/routines/" + wake.id, undefined, "DELETE");
                        await reload();
                      })}>{tr("Beenden")}</button>
                    </div>
                  </div>
                  {secret?.id === wake.id && (
                    <div className="secret-once" role="status">
                      <strong>{tr("Neuer Schlüssel · nur jetzt sichtbar")}</strong>
                      <code>{secret.token}</code>
                      <small>{tr("Adresse")}: <code>{secret.url}</code></small>
                      <button type="button" className="secondary" onClick={() => action(async () => { await navigator.clipboard.writeText(secret.token); setCopied(true); })}>
                        <Copy size={16} />{tr(copied ? "Kopiert" : "Schlüssel kopieren")}
                      </button>
                    </div>
                  )}
                </article>
              </li>
            ))}
          </ul>
        )}
    </section>
  );
}
