import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

export type SavedMailSearch={name:string;account_id:string;filters:Record<string,string|boolean|null>};
export type InboxPreferencesValue = {shortcuts?:boolean;auto_next?:boolean;saved_searches?:SavedMailSearch[]; recipient_groups?:{name:string;emails:string[]}[];templates?:{name:string;body:string}[];revision: number; notify_mail: boolean; notify_calendar: boolean; notify_followup: boolean; auto_analyze: boolean; load_images: boolean; quiet_start: string; quiet_end: string; quiet_enabled: boolean; timezone: string; poll_minutes: number; week_start: "monday" | "sunday"; default_account: string | null };
export function InboxPreferences({ accounts, onDirty }: { accounts: { id: string; title: string; address: string }[]; onDirty: (dirty: boolean) => void }) {
  const [value, setValue] = useState<InboxPreferencesValue | null>(null), [saved, setSaved] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const dirty = !!value && JSON.stringify(value) !== saved;
  useEffect(() => { onDirty(dirty); return () => onDirty(false); }, [dirty, onDirty]);
  useEffect(() => { void api<InboxPreferencesValue>("/inbox/preferences").then(v => { const initial = { ...v, timezone: v.revision ? v.timezone : Intl.DateTimeFormat().resolvedOptions().timeZone }; setValue(initial); setSaved(JSON.stringify(initial)); }).catch(e => setError(e.message)); }, []);
  function toggle(key: "notify_mail" | "notify_calendar" | "notify_followup" | "auto_analyze" | "load_images" | "quiet_enabled"|"shortcuts"|"auto_next", title: string, description: string) {
    return <div className="li-setting"><label className="check"><input type="checkbox" checked={value![key]} onChange={e => setValue({ ...value!, [key]: e.target.checked })} />{tr(title)}</label><p>{tr(description)}</p></div>;
  }
  return <section><div className="li-pagehead"><div><h2>{tr("Einstellungen")}</h2><p>{tr("Deine Post soll sich nach dir richten.")}</p></div></div>
    {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status" className="li-notice">{notice}</p>}
    {!value ? <p role="status">{tr("Einstellungen werden geladen …")}</p> : <form className="li-settings" onSubmit={e => { e.preventDefault(); if (busy) return; setBusy(true); setError(""); void api<InboxPreferencesValue>("/inbox/preferences", value, "PUT").then(v => { setValue(v); setSaved(JSON.stringify(v)); setNotice(tr("Einstellungen gespeichert.")); }).catch(e => setError(e.message)).finally(() => setBusy(false)); }}><fieldset disabled={busy}>
      <h3>{tr("Benachrichtigungen")}</h3>
      {toggle("notify_mail", "Neue Nachrichten", "Hinweise zu eingehender Post.")}
      {toggle("notify_calendar", "Terminerinnerungen", "Erinnerungen aus deinen Lumen-Kalendern.")}
      {toggle("notify_followup", "Wiedervorlagen und ausstehende Antworten", "Ein Hinweis, wenn du wieder an der Reihe bist.")}
      {toggle("quiet_enabled", "Ruhezeit verwenden", "Nicht dringende Hinweise gesammelt nach der Ruhezeit anzeigen.")}
      <div className="li-fields"><label>{tr("Ruhezeit von")}<input type="time" required value={value.quiet_start} onChange={e => setValue({ ...value, quiet_start: e.target.value })} /></label><label>{tr("Ruhezeit bis")}<input type="time" required value={value.quiet_end} onChange={e => setValue({ ...value, quiet_end: e.target.value })} /></label></div>
      <label>{tr("Zeitzone")}<input required maxLength={100} value={value.timezone} onChange={e => setValue({ ...value, timezone: e.target.value })} /></label>
      <div className="li-form-section"><h3>{tr("Lumen in deiner Post")}</h3>
        {toggle("auto_analyze", "Neue Nachrichten automatisch auf nächste Schritte prüfen", "Optional: Lumen bereitet Vorschläge vor. Versand und Übernahmen bestätigst du.")}
        {toggle("load_images", "Externe Bilder laden", "Absender können das Laden von Bildern erkennen. Ausgeschaltet bleiben externe Bilder verborgen.")}
      </div><div className="li-form-section"><h3>{tr("Lesen und Synchronisieren")}</h3>
        {toggle('shortcuts','Tastenkürzel verwenden','J/K wechseln die Mail, R antwortet, E archiviert. In Eingabefeldern bleiben Mailaktionen aus.')}
        {toggle('auto_next','Nach Archivieren oder Papierkorb weiterblättern','Öffnet die nächste noch angezeigte Mail; am Ende die vorherige.')}
        <label>{tr("Neue Post abrufen")}<select value={value.poll_minutes} onChange={e => setValue({ ...value, poll_minutes: Number(e.target.value) })}><option value="0">{tr("Manuell")}</option><option value="5">{tr("Alle 5 Minuten")}</option><option value="15">{tr("Alle 15 Minuten")}</option></select></label>
        <label>{tr("Wochenbeginn")}<select value={value.week_start} onChange={e => setValue({ ...value, week_start: e.target.value as typeof value.week_start })}><option value="monday">{tr("Montag")}</option><option value="sunday">{tr("Sonntag")}</option></select></label>
        <label>{tr("Standardkonto für neue Post")}<select value={value.default_account || ""} onChange={e => setValue({ ...value, default_account: e.target.value || null })}><option value="">{tr("Erstes verbundenes Konto")}</option>{accounts.map(a => <option key={a.id} value={a.id}>{a.title} · {a.address}</option>)}</select></label>
      </div><div className="li-form-section"><h3>{tr('Gespeicherte Suchen')}</h3>{(value.saved_searches||[]).map((search,index)=><div className="li-row" key={index}><div><strong>{search.name}</strong><p>{accounts.find(row=>row.id===search.account_id)?.title||tr('Nicht mehr verbundenes Konto')} · {String(search.filters.query||'')}</p></div><button type="button" onClick={()=>setValue({...value,saved_searches:value.saved_searches!.filter((_,i)=>i!==index)})}>{tr('Suche entfernen')}</button></div>)}</div><div className="li-form-section"><h3>{tr('Textvorlagen')}</h3><p className="muted">{tr('Beim Schreiben an der Einfügestelle verwenden. Signaturen verwaltest du je Mailkonto.')}</p>
        {(value.templates||[]).map((item,index)=><div className="li-template" key={index}><label>{tr('Name')}<input required maxLength={100} value={item.name} onChange={e=>setValue({...value,templates:value.templates!.map((v,i)=>i===index?{...v,name:e.target.value}:v)})}/></label><label>{tr('Text')}<textarea required maxLength={6000} rows={4} value={item.body} onChange={e=>setValue({...value,templates:value.templates!.map((v,i)=>i===index?{...v,body:e.target.value}:v)})}/></label><button type="button" onClick={()=>setValue({...value,templates:value.templates!.filter((_,i)=>i!==index)})}>{tr('Vorlage entfernen')}</button></div>)}
        <button type="button" disabled={(value.templates||[]).length>=30} onClick={()=>setValue({...value,templates:[...(value.templates||[]),{name:'',body:''}]})}>{tr('Vorlage hinzufügen')}</button>
      </div><div className="inline-actions"><button type="submit" className="primary" disabled={!dirty}>{tr("Einstellungen speichern")}</button><button type="button" disabled={!dirty} onClick={() => { setValue(JSON.parse(saved)); setNotice(""); }}>{tr("Änderungen verwerfen")}</button></div>
    </fieldset></form>}
  </section>;
}
