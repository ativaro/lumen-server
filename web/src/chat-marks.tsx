// Marked messages: the chip under one, and the way from a selection to the sentence that asks Lumen to mark it.
// Lumen sets a mark with her Yes (`tool_approval`); nothing here writes one, only takes her own away.
import { useState, type FormEvent } from "react";
import { Check, Tag } from "lucide-react";
import { tr } from "./i18n";

export type Mark = { message: string; label: string; own: boolean };

const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
/** The sentences of her own conversation about a mark; nothing but words. */
export const groupSentence = (label: string) => say("Was gehört zu „{0}“?", label);
export const doneSentence = (label: string) => say("Hak „{0}“ ab: Schreib in die Notizen des Projekts, was entschieden und was offen ist, mit den Links auf die Nachrichten.", label);

/** `done`: the message stands in a project's notes (the topic is ticked off). */
export function MarkChip({ mark, done, ask }: { mark: Mark; done: boolean; ask: () => void }) {
  return <button type="button" className="ch-mark" title={done ? tr("Abgehakt") : say("Gehört zu „{0}“", mark.label)} onClick={ask}>
    {done ? <Check size={13} aria-hidden="true" /> : <Tag size={13} aria-hidden="true" />}<span>{mark.label}</span>
  </button>;
}

/** In the bar of the selected messages: belong to the mark that is open in this chat, else to one she names. */
export function MarkSelection({ numbers, open, ask }: { numbers: number[]; open?: string; ask: (sentence: string) => void }) {
  const [naming, setNaming] = useState(false), [name, setName] = useState("");
  const mark = (label: string) => ask(say("Gehört zu „{0}“: die Nachrichten Nummer {1}.", label, numbers.join(", ")));
  const none = !numbers.length || numbers.length > 50;
  function submit(event: FormEvent) { event.preventDefault(); if (name.trim() && !none) mark(name.trim()); }
  if (naming) return <form className="ch-markname" onSubmit={submit}>
    <input autoFocus value={name} maxLength={60} aria-label={tr("Wozu gehört das?")} placeholder={tr("Wozu gehört das?")} autoComplete="off" onChange={event => setName(event.target.value)} />
    <button className="primary" disabled={none || !name.trim()}>{tr("Markieren")}</button>
  </form>;
  return <>
    {open && <button type="button" className="primary" disabled={none} onClick={() => mark(open)}><Tag size={16} aria-hidden="true" />{say("Gehört zu „{0}“", open)}</button>}
    <button type="button" className={open ? "secondary" : "primary"} disabled={none} onClick={() => setNaming(true)}>{open ? tr("Anderer Name") : <><Tag size={16} aria-hidden="true" />{tr("Markieren")}</>}</button>
  </>;
}
