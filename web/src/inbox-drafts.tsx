import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Clock, Mail, Pencil, Plus, Send, ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";

export type MailDraft = {
  id: string; revision: number; account_id: string; recipients: string[]; cc: string[]; bcc: string[];
  subject: string; body: string; source_id?: string | null; sender_name?: string;
  state?: string; scheduled_at?: string | null; detail?: string;
};
export type ComposeIntent = Partial<MailDraft> & { token: string };
export const draftStatus: Record<string, string> = { pending: "Entwurf", scheduled: "Geplant", sending: "Wird gesendet", accepted: "Vom Mailserver angenommen", uncertain: "Versand unklar – im Postfach prüfen", declined: "Verworfen" };
const addresses = (value: string) => value.split(/[,;\n]/).map(s => s.trim()).filter(Boolean);
function formOf(d: MailDraft) { return { ...d, toText: d.recipients.join(", "), ccText: d.cc.join(", "), bccText: d.bcc.join(", ") }; }

export function InboxDrafts({ accounts, account, view, intent, canCreate, onDirty, onDetail, closeIntent }: {
  accounts: InboxAccount[]; account: string; view: string; intent: ComposeIntent | null; canCreate: boolean;
  onDirty: (value: boolean) => void; onDetail: (value: boolean) => void; closeIntent: () => void;
}) {
  const [rows, setRows] = useState<MailDraft[]>([]), [selected, setSelected] = useState<MailDraft | null>(null);
  const [editor, setEditor] = useState<ReturnType<typeof formOf> | null>(null), [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [at, setAt] = useState("");
  const pending = useRef(false), alive = useRef(true), title = useRef<HTMLInputElement>(null);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { onDirty(!!editor || busy); return () => onDirty(false); }, [editor, busy, onDirty]);
  useEffect(() => { onDetail(!!editor || !!selected); return () => onDetail(false); }, [editor, selected, onDetail]);
  async function load() {
    const data = await api<MailDraft[]>("/inbox/drafts");
    if (alive.current) { setRows(data); setSelected(old => old ? data.find(d => d.id === old.id) || null : null); }
  }
  async function act(fn: () => Promise<void>) {
    if (pending.current) return; pending.current = true; setBusy(true); setError("");
    try { await fn(); } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { pending.current = false; if (alive.current) setBusy(false); }
  }
  useEffect(() => { void act(load); }, []);
  useEffect(() => {
    if (!intent) return;
    const sender = accounts.find(a => a.id === (intent.account_id || account));
    setEditor(formOf({ id: crypto.randomUUID(), revision: 0, account_id: account, recipients: [], cc: [], bcc: [], subject: "",
      body: sender?.preferences.signature ? "\n\n" + sender.preferences.signature : "", ...intent }));
    setSelected(null); setReview(false); setAt(""); setError("");
  }, [intent?.token]);
  useEffect(() => { if (editor) title.current?.focus(); }, [editor?.id]);
  async function save() {
    if (!editor) return;
    const { id, revision, account_id, subject, body, source_id } = editor;
    const data = await api<MailDraft>("/inbox/drafts" + (revision ? "/" + id : ""), { id, revision, account_id, subject, body,
      source_id: source_id || null, recipients: addresses(editor.toText), cc: addresses(editor.ccText), bcc: addresses(editor.bccText) }, revision ? "PUT" : "POST");
    setEditor(null); setSelected(data); setReview(true); closeIntent(); await load();
  }
  function back() {
    if (editor && !confirm(tr("Ungespeicherte Eingaben verwerfen? Der gespeicherte Entwurf bleibt erhalten."))) return;
    setEditor(null); setSelected(null); setReview(false); closeIntent(); setError("");
  }
  const visible = rows.filter(d => (!account || d.account_id === account) &&
    (view === "scheduled" ? d.state === "scheduled" : view === "sent" ? ["accepted", "uncertain", "sending"].includes(d.state || "") : ["pending", "declined"].includes(d.state || "")));
  const sender = accounts.find(a => a.id === (editor?.account_id || selected?.account_id));
  return <section className="li-drafts" aria-label={tr("Entwürfe und Versand")}>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p role="status">{tr("Entwurf wird gespeichert oder versendet …")}</p>}
    {editor ? <section className="li-editor">
      <button disabled={busy} onClick={back}><ArrowLeft size={16}/>{tr("Zur Post")}</button>
      <h2>{tr(editor.revision ? "Entwurf bearbeiten" : "Neue Nachricht")}</h2>
      <p className="muted">{tr("Von")}: {sender?.address}</p>
      <form onSubmit={e => { e.preventDefault(); void act(save); }}><fieldset disabled={busy || !canCreate}>
        <label>{tr("An · mehrere mit Komma trennen")}<input ref={title} value={editor.toText} maxLength={25500} onChange={e => setEditor({ ...editor, toText: e.target.value })}/></label>
        <div className="li-fields"><label>CC<input value={editor.ccText} maxLength={25500} onChange={e => setEditor({ ...editor, ccText: e.target.value })}/></label>
        <label>BCC<input value={editor.bccText} maxLength={25500} onChange={e => setEditor({ ...editor, bccText: e.target.value })}/></label></div>
        <label>{tr("Betreff")}<input value={editor.subject} maxLength={200} onChange={e => setEditor({ ...editor, subject: e.target.value })}/></label>
        <label>{tr("Nachricht")}<textarea rows={14} maxLength={60000} value={editor.body} onChange={e => setEditor({ ...editor, body: e.target.value })}/></label>
        <p className="muted">{tr("Speichern versendet nichts. Du prüfst die fertige Nachricht anschließend.")}</p>
        <div className="inline-actions"><button className="primary"><ShieldCheck size={16}/>{tr("Speichern und prüfen")}</button><button type="button" onClick={back}>{tr("Abbrechen")}</button></div>
      </fieldset></form>
    </section> : selected ? <section className="li-editor li-mail-detail">
      <button disabled={busy} onClick={back}><ArrowLeft size={16}/>{tr("Zur Übersicht")}</button>
      <p className="li-eyebrow">{tr(draftStatus[selected.state || "pending"] || selected.state || "")}</p>
      <h2>{selected.subject || tr("Ohne Betreff")}</h2>
      <dl className="li-mail-meta"><dt>{tr("Von")}</dt><dd>{selected.sender_name} {sender?.address}</dd><dt>{tr("An")}</dt><dd>{selected.recipients.join(", ") || "—"}</dd>
      {!!selected.cc.length && <><dt>CC</dt><dd>{selected.cc.join(", ")}</dd></>}{!!selected.bcc.length && <><dt>BCC</dt><dd>{selected.bcc.join(", ")}</dd></>}</dl>
      <div className="inbox-body">{selected.body || tr("Noch kein Nachrichtentext.")}</div>
      {selected.detail && <p role="status" className="li-notice">{tr(selected.detail)}</p>}
      {selected.state === "pending" && <div className="li-form-section">
        <div className="inline-actions"><button disabled={busy || !canCreate} onClick={() => { setEditor(formOf(selected)); setReview(false); }}><Pencil size={16}/>{tr("Bearbeiten")}</button>
        <button disabled={busy || !canCreate} onClick={() => void act(async () => { await api("/inbox/drafts/" + selected.id + "/decline", { revision: selected.revision }); setSelected(null); await load(); })}>{tr("Verwerfen")}</button>
        {!review && <button className="primary" disabled={busy || !canCreate} onClick={() => setReview(true)}><ShieldCheck size={16}/>{tr("Versand prüfen")}</button>}</div>
        {review && <div className="li-notice"><h3>{tr("Diese Nachricht freigeben")}</h3><p>{tr("Empfänger und Inhalt oben werden unverändert versendet. CC ist sichtbar, BCC bleibt verborgen.")}</p>
          <label>{tr("Später senden (optional)")}<input type="datetime-local" value={at} onChange={e => setAt(e.target.value)}/></label>
          <button className="primary" disabled={busy || !selected.recipients.length || !selected.subject.trim() || !selected.body.trim()} onClick={() => void act(async () => {
            const value = await api<MailDraft>("/inbox/drafts/" + selected.id + "/approve", { revision: selected.revision, send_at: at ? new Date(at).toISOString() : null });
            setSelected(value); setReview(false); await load();
          })}><Send size={16}/>{tr(at ? "Geplanten Versand bestätigen" : "Jetzt senden bestätigen")}</button></div>}
      </div>}
      {selected.state === "scheduled" && <div className="li-notice"><p><Clock size={16}/> {tr("Versand am")} {new Date(selected.scheduled_at!).toLocaleString()}</p><button disabled={busy} onClick={() => void act(async () => { setSelected(await api("/inbox/drafts/" + selected.id + "/cancel", { revision: selected.revision })); await load(); })}>{tr("Geplanten Versand aufheben")}</button></div>}
      {selected.state === "accepted" && <p className="muted">{tr("Der Mailserver hat die Nachricht angenommen. Eine Zustellung beim Empfänger wird dadurch nicht bestätigt.")}</p>}
    </section> : <>
      <div className="li-pagehead"><div><h2>{tr(view === "scheduled" ? "Geplant" : view === "sent" ? "Versandverlauf" : "Entwürfe")}</h2><p>{tr("Deine Nachrichten und die von Lumen vorbereiteten Entwürfe.")}</p></div>
      <button disabled={busy} onClick={() => void act(load)}>{tr("Aktualisieren")}</button></div>
      {visible.map(d => <button className="li-draft-row" key={d.id} onClick={() => { setSelected(d); setReview(false); setAt(""); }}><Mail size={18}/><span><strong>{d.subject || tr("Ohne Betreff")}</strong><small>{d.recipients.join(", ") || tr("Empfänger noch offen")}</small></span><span>{tr(draftStatus[d.state || ""] || "")}</span></button>)}
      {!visible.length && <p className="li-empty">{tr(view === "scheduled" ? "Keine geplanten Nachrichten." : view === "sent" ? "Noch kein Versand aus Lumen." : "Keine Entwürfe. Beginne eine neue Nachricht.")}</p>}
      {canCreate && account && <button onClick={() => { setEditor(formOf({ id: crypto.randomUUID(), revision: 0, account_id: account, recipients: [], cc: [], bcc: [], subject: "", body: accounts.find(a => a.id === account)?.preferences.signature || "" })); setReview(false); }}><Plus size={16}/>{tr("Neue Nachricht")}</button>}
    </>}
  </section>;
}
