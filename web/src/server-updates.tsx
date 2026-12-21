import {useEffect, useRef, useState} from "react";
import {ArrowDownToLine, Check, RefreshCw, RotateCcw, ShieldCheck} from "lucide-react";
import {api} from "./api";
import {tr, locale} from "./i18n";
import about from "../../server/lumen_about.json";
import "./server-updates.css";

type Release = {sequence:number; version:string; revision:string; schema:number; notes:string};
type Status = {available:boolean; manager:string; phase?:string; message?:string; current?:Release; previous?:Release; candidate?:Release; downloaded?:number; checked_at?:number; mode?:string; hour?:number; rollback?:boolean; snapshot?:string; held_sequence?:number; busy?:boolean; renews?:boolean};
const phases = [
  ["downloading", "Herunterladen"], ["backing_up", "Sichern"], ["installing", "Installieren"], ["opening", "Öffnen"],
];
// The change list this installation ships with, the one `lumen_about` reads. Its entries are English in every interface language
// (and marked so); the heading, the fold and the dates are the page's own, in the language of the person.
const news = (entries: typeof about.news) => <ul className="update-news">{entries.map(entry => <li key={entry.stage}>
  <time dateTime={entry.date}>{new Date(entry.date+"T12:00").toLocaleDateString(locale(),{day:"numeric",month:"long",year:"numeric"})}</time>
  <p lang="en">{entry.text}</p>
</li>)}</ul>;
// The update service's phase → the step above that is running.
const running: Record<string,string> = {downloading:"downloading", waiting:"backing_up", backing_up:"backing_up", installing:"installing", recovering:"installing", opening:"opening", renewing:"opening"};

export function ServerUpdates({active: visible = true}: {active?: boolean}) {
  const [status,setStatus] = useState<Status|null>(null), [error,setError] = useState(""), [sending,setSending] = useState(false);
  const [confirm,setConfirm] = useState<{action:"install"|"rollback";sequence:number;version:string}|null>(null);
  const [policy,setPolicy] = useState<{mode:string;hour:number}|null>(null);
  const pending = useRef(false);
  // During a switch the server closes its web access, so no answer is expected then and not an error.
  const [offline,setOffline] = useState(false), [switching,setSwitching] = useState(false);
  const working = useRef(false);
  // The version that ran when this view saw work begin. If another one runs when it ends, this page is the old web app.
  const before = useRef<number|undefined>(undefined);
  function received(next:Status) {
    setStatus(next);setOffline(false);working.current=!!next.busy;
    if(next.busy){before.current??=next.current?.sequence??0;return;}
    setSwitching(false);
    const changed=before.current!==undefined&&before.current!==(next.current?.sequence??0);
    before.current=undefined;
    if(changed&&next.phase==="complete"){
      const here=new URL(location.href);here.searchParams.set("app","settings");here.searchParams.set("section","updates");
      location.replace(here);
    }
  }
  function failed(e:unknown) {
    const code = (e as {status?:number}).status;
    if(working.current && (code === undefined || code >= 500))setOffline(true);
    else setError((e as Error).message);
  }
  useEffect(() => {
    if (!visible) return;
    let active = true;
    async function load() {
      try {
        const next = await api<Status>("/server-updates");
        if (active) {received(next);setError("");}
      } catch(e) {if(active)failed(e);}
    }
    void load();
    const timer = setInterval(() => {void load();}, 4000);
    return () => {active=false;clearInterval(timer);};
  }, [visible]);
  async function send(body:{action?:string;sequence?:number;mode?:string;hour?:number}, path="", method="POST") {
    if(pending.current)return;
    pending.current=true;setSending(true);setError("");
    try {
      await api("/server-updates"+path,body,method);setConfirm(null);setPolicy(null);
      if(body.action==="install"||body.action==="rollback"){setSwitching(true);working.current=true;}
      received(await api<Status>("/server-updates"));
    }
    catch(e){failed(e);}
    finally{pending.current=false;setSending(false);}
  }
  const busy = sending || switching || status?.busy || ["recovery_failed", "opening_failed"].includes(status?.phase ?? "");
  // Right after the click the service may not have named a step yet; saving comes first.
  const step = running[status?.phase ?? ""] ?? (switching ? "backing_up" : undefined);
  const available = status?.candidate && status.candidate.sequence !== status.current?.sequence;
  const downloaded = available && status.downloaded === status.candidate?.sequence;
  const back = status?.rollback && !(downloaded && status.previous?.sequence === status.candidate?.sequence) ? status.previous : undefined;
  const selected = policy ?? {mode:status?.mode ?? "notify",hour:status?.hour ?? 3};
  return <div className="server-updates">
    <section className="panel form-panel">
      <div className="update-title"><ShieldCheck aria-hidden="true"/><div><h2>{tr("Lumen aktuell halten")}</h2><p>{tr("Geprüfte Versionen von Lumen.")}</p></div></div>
      {error && <p role="alert" className="error">{error}</p>}
      {!status && !error && <p role="status">{tr("Update-Dienst wird geladen …")}</p>}
      {status && !status.available && <>
        <p>{tr(status.manager === "helm" ? "Diese Installation wird über Helm oder GitOps aktualisiert. Änderungen bleiben beim zuständigen Cluster-Verwalter." : "Der Update-Dienst ist noch nicht eingerichtet. Einmalig am Server starten:")}</p>
        {status.manager !== "helm" && <code>sudo /srv/lumen/lumen updates start</code>}
        {status.manager !== "helm" && <p>{tr("Ein eigener oder privater Kanal wird am Server mit sudo /srv/lumen/lumen updates configure eingerichtet. Zugangsdaten gehören ausschließlich dorthin.")}</p>}
      </>}
      {status?.available && <>
        {!status.renews && <>
          <p>{tr("Dieser Update-Dienst erneuert sich noch nicht selbst. Führe den Installationsbefehl einmal am Server aus. Danach geschieht jedes Update von hier aus.")}</p>
          <code>wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash</code>
        </>}
        <div className="settings-row"><span><strong>{tr("Installierter Stand")}</strong><small>{status.current ? status.current.revision.slice(0,12) : tr("Installiert außerhalb des Updatekanals")}</small></span><span className="settings-tag">{status.current?.version ?? tr("Keine Releasekennung")}</span></div>
        <div className="settings-row"><span><strong>{available ? tr("Neue Version") : tr("Versionsprüfung")}</strong><small>{status.checked_at ? `${tr("Zuletzt geprüft")}: ${new Date(status.checked_at*1000).toLocaleString(locale())}` : tr("Noch nicht geprüft")}</small></span><span>{available ? status.candidate?.version : tr("Kein neuer Stand")}</span></div>
        {available && status.candidate?.notes && <p className="update-notes">{status.candidate.notes}</p>}
        <p role="status" aria-live="polite">{offline ? tr("Der Server wird gerade umgestellt und antwortet kurz nicht. Diese Ansicht verbindet sich von selbst wieder.") : tr(status.message)}</p>
        {status.held_sequence != null && status.held_sequence === status.candidate?.sequence && <p>{tr("Diese Version wird nach einem fehlgeschlagenen Update oder Rückwechsel nicht automatisch erneut installiert. Du kannst sie bewusst erneut versuchen oder auf die nächste Version warten.")}</p>}
        {(switching || status.busy) && step && <ol className="update-progress" aria-label={tr("Update-Fortschritt")}>{phases.map(([key,label])=><li key={key} aria-current={!offline && step===key ? "step" : undefined}>{tr(label)}</li>)}</ol>}
        <div className="inline-actions">
          <button className="secondary" disabled={busy} onClick={()=>void send({action:"check"})}><RefreshCw size={16}/>{tr("Auf Updates prüfen")}</button>
          {available && !downloaded && <button className="secondary" disabled={busy} onClick={()=>void send({action:"download"})}><ArrowDownToLine size={16}/>{tr("Herunterladen")}</button>}
          {downloaded && <button className="primary" disabled={busy} onClick={()=>status.candidate && setConfirm({action:"install",sequence:status.candidate.sequence,version:status.candidate.version})}><Check size={16}/>{tr("Jetzt installieren")}</button>}
          {back && <button className="secondary" disabled={busy} onClick={()=>setConfirm({action:"rollback",sequence:back.sequence,version:back.version})}><RotateCcw size={16}/>{tr("Zurück zu")} {back.version}</button>}
        </div>
        {confirm && <div className="update-confirm" role="group" aria-label={tr("Installation bestätigen")}>
          <h3>{confirm.action === "install" ? `${tr("Installieren")}: ${confirm.version}?` : `${tr("Zurück zu")}: ${confirm.version}?`}</h3>
          <p>{tr("Lumen wartet auf laufende Arbeit und sichert zuerst Daten und Schlüssel. Während des Wechsels ist der Server kurz nicht erreichbar. Diese Ansicht kannst du offen lassen.")}</p>
          <div className="inline-actions"><button className="primary" disabled={busy} onClick={()=>void send({action:confirm.action,sequence:confirm.sequence})}>{tr("Sichern und installieren")}</button><button className="secondary" disabled={busy} onClick={()=>setConfirm(null)}>{tr("Abbrechen")}</button></div>
        </div>}
      </>}
      <div className="settings-row"><span><strong>{tr("Lizenz")}</strong></span><span className="settings-tag">{about.license}</span></div>
    </section>
    {status?.available && <section className="panel form-panel">
      <h2>{tr("Wann soll Lumen aktualisieren?")}</h2>
      <label>{tr("Update-Verhalten")}<select disabled={busy} value={selected.mode} onChange={e=>setPolicy({...selected,mode:e.target.value})}>
        <option value="notify">{tr("Nur über neue Versionen informieren")}</option>
        <option value="download">{tr("Herunterladen, selbst installieren")}</option>
        <option value="automatic">{tr("Im Wartungsfenster automatisch installieren")}</option>
      </select></label>
      {selected.mode === "automatic" && <label>{tr("Tägliches Wartungsfenster (UTC)")}<select disabled={busy} value={selected.hour} onChange={e=>setPolicy({...selected,hour:Number(e.target.value)})}>{Array.from({length:24},(_,hour)=><option key={hour} value={hour}>{String(hour).padStart(2,"0")}:00 – {String(hour+1).padStart(2,"0")}:00 UTC</option>)}</select></label>}
      <p>{tr("Prüfung alle sechs Stunden. Automatische Installation nur mit gültiger Signatur und erfolgreicher Sicherung.")}</p>
      <button className="secondary" disabled={busy || !policy} onClick={()=>void send(selected,"/policy","PUT")}>{tr("Einstellung speichern")}</button>
      {status.snapshot && <p><ShieldCheck size={16} aria-hidden="true"/> {tr("Geprüfte Sicherung des letzten Wechsels vorhanden.")}</p>}
    </section>}
    <section className="panel form-panel" aria-labelledby="update-news-title">
      <h2 id="update-news-title">{tr("Neuigkeiten")}</h2>
      {news(about.news.slice(0,10))}
      <details><summary>{tr("Frühere Änderungen")}</summary>{news(about.news.slice(10))}</details>
    </section>
  </div>;
}
