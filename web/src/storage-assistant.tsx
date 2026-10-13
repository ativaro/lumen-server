import { useEffect, useRef, useState } from "react";
import { MessageCircle, Send } from "lucide-react";
import { api } from "./api";
import { Answer } from "./answer";
import { tr, useLanguage } from "./i18n";

export type StorageProposal = {kind: "filesystem" | "s3"; name: string; root: string; endpoint: string; bucket: string; purposes: string[]};
type Check = {name: string; result: {available?: boolean; dedicated?: boolean; root?: string}};
type Reply = {text: string; proposal: StorageProposal | null; checks: Check[]; token: string};
type Message = {role: "user" | "assistant"; text: string; reply?: Reply};

export function StorageAssistant({kind, apply, busy: wizardBusy}: {kind: "filesystem" | "s3"; apply: (p: StorageProposal) => void; busy: boolean}) {
  const language = useLanguage();
  const [open,setOpen] = useState(false), [messages,setMessages] = useState<Message[]>([]), [draft,setDraft] = useState("");
  const [busy,setBusy] = useState(false), [error,setError] = useState("");
  const token = useRef(""), controller = useRef<AbortController | null>(null), input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => {controller.current?.abort();}, []);
  async function send() {
    if (!draft.trim() || busy || wizardBusy) return;
    const text = draft.trim(), request = new AbortController();
    controller.current = request; setBusy(true); setError("");
    try {
      const reply = await api<Reply>("/storage/assistant/turn", {message:text,token:token.current,kind,language}, "POST", request.signal);
      if (request.signal.aborted) return;
      token.current = reply.token;
      setMessages(old=>[...old,{role:"user",text},{role:"assistant",text:reply.text,reply}]);
      setDraft(""); input.current?.focus();
    } catch(e) {if (!request.signal.aborted) setError(e instanceof Error ? e.message : tr("Einrichtungshilfe nicht erreichbar."));}
    finally {if (!request.signal.aborted) setBusy(false);}
  }
  return <section className="storage-assistant" aria-label={tr("Lumen Einrichtungshilfe")}>
    <div className="storage-assistant-heading"><MessageCircle size={23}/><div><h3>{tr("Gemeinsam mit Lumen einrichten")}</h3><p>{tr("Beschreibe einfach, was du vorhast. Lumen fragt nach und hilft dir Schritt für Schritt.")}</p></div></div>
    {!open ? <button type="button" className="secondary" onClick={()=>setOpen(true)}>{tr("Mit Lumen sprechen")}</button> : <>
      <p className="muted">{tr("Lumen nutzt dein eingerichtetes Modell. Beschreibungen und freigegebene Speichermetadaten werden dafür an deinen KI-Anbieter übermittelt. Zugangsschlüssel nur in die geschützten Wizard-Felder eingeben.")}</p>
      <div className="storage-chat-log" role="log" aria-live="polite" aria-label={tr("Gespräch mit Lumen")}>
        {!messages.length && <p>{tr("Welchen Speicher hast du, und was möchtest du darauf ablegen?")}</p>}
        {messages.map((m,i)=><article key={i} className={"storage-chat-message "+m.role}><strong>{m.role==="user"?tr("Du"):"Lumen"}</strong>
          {m.reply?.checks.length ? <details><summary>{tr("Ausgeführte Prüfschritte")} ({m.reply.checks.length})</summary><ul>{m.reply.checks.map((c,j)=><li key={j}>{c.name==="catalogue"?tr("Freigegebene Speicher aufgelistet"):tr("Speicherkennung geprüft")}{c.name==="inspect_root"&&<> · {c.result.root} · {tr(c.result.available?"Erreichbar":"Nicht erreichbar")}</>}</li>)}</ul><small>{tr("Lesende Prüfung. Schreibzugriff wird erst beim Verbinden getestet.")}</small></details> : null}
          <Answer text={m.text}/>
          {m.reply?.proposal && i===messages.length-1 && <div className="storage-chat-proposal"><strong>{m.reply.proposal.name}</strong><p>{m.reply.proposal.kind==="filesystem"?m.reply.proposal.root:m.reply.proposal.endpoint}</p><button type="button" className="primary" disabled={busy||wizardBusy} onClick={()=>apply(m.reply!.proposal!)}>{tr("In den Wizard übernehmen")}</button><small>{tr("Übernimmt die Auswahl. Verbunden wird erst beim abschließenden Prüfen.")}</small></div>}
        </article>)}
        {busy && <p role="status">{tr("Lumen denkt nach und prüft bei Bedarf die freigegebenen Speicher …")}</p>}
      </div>
      <label>{tr("Deine Nachricht an Lumen")}<textarea ref={input} value={draft} maxLength={4000} rows={3} disabled={busy||wizardBusy} onChange={e=>setDraft(e.target.value)} placeholder={tr("Zum Beispiel: Ich habe ein NAS im Keller und möchte dort Backups speichern.")}/></label>
      {error && <p role="alert" className="storage-error">{error}</p>}
      <div className="storage-chat-actions"><button type="button" className="primary" onClick={()=>void send()} disabled={busy||wizardBusy||!draft.trim()}><Send size={16}/>{tr("Nachricht senden")}</button><button type="button" className="secondary" disabled={busy||wizardBusy} onClick={()=>{token.current="";setMessages([]);setError("");}}>{tr("Gespräch neu beginnen")}</button></div>
    </>}
  </section>;
}
