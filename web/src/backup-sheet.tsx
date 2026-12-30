import { useState } from "react";
import { tr } from "./i18n";
import "./server-backup.css";

export type Target = { endpoint: string; bucket: string; region: string; prefix: string; access: string; secret: string };
export type Sheet = { format: 1; host: string; key: string; repository: string; target: Target };

export function fields() {
  return [
    ["endpoint", tr("Endpunkt"), tr("Kopiere die S3-Adresse aus den Verbindungsdaten deines Anbieters.")],
    ["bucket", tr("Bucket"), tr("Nimm den Namen des Speicherbehälters aus der Bucket-Liste.")],
    ["region", tr("Region"), tr("Der Standortcode steht in den Eigenschaften des Buckets.")],
    ["prefix", tr("Ordner im Bucket"), tr("Optional. Wähle einen Ordner aus der Dateiansicht oder lass das Feld leer.")],
    ["access", tr("Zugangskennung"), tr("Unter den S3-Zugangsdaten heißt sie oft Access Key ID.")],
    ["secret", tr("Geheimer Schlüssel"), tr("Kopiere den Secret Access Key, den der Anbieter beim Anlegen des Zugangs zeigt.")],
  ] as const;
}

function identities() {
  return [["host", tr("Server-ID")], ["repository", tr("Ablage-ID")], ["key", tr("Rettungsschlüssel")]] as const;
}

/** What no stand holds. It is no gap: the person sets it up again after a restore. */
export function LeftOut({ left = [] }: { left?: string[] }) {
  return <>
    {left.includes("proton") && <small>{tr("Die Proton-Verbindung kommt nicht mit. Verbinde Proton nach dem Zurückholen neu.")}</small>}
    {left.includes("apns") && <small>{tr("Die APNs-Einrichtung für mobile Mitteilungen kommt nicht mit. Richte sie nach dem Zurückholen neu ein.")}</small>}
  </>;
}

export function warning() {
  return tr("Wer dieses Blatt hat, kann alles lesen. Bewahre es nicht beim Server auf.");
}

export function TargetFields({ manual = false, credentials = false }: { manual?: boolean; credentials?: boolean }) {
  const [http, setHttp] = useState(false);
  return <>
    {fields().filter(([key])=>!credentials||key==="access"||key==="secret").map(([key, label, description]) =>
      <label key={key}>{label}
        <input name={key} required={manual || key !== "prefix"} autoComplete="off" spellCheck={false}
          type={key === "secret" && !manual ? "password" : key === "endpoint" ? "url" : "text"}
          placeholder={key === "endpoint" ? "https://…" : undefined}
          onChange={key === "endpoint" ? e => setHttp(/^http:\/\//i.test(e.target.value)) : undefined} />
        {!manual && <small>{description}</small>}
        {key === "endpoint" && http && <small role="status">{tr("Die Sicherung ist verschlüsselt, die HTTP-Verbindung zum Speicher ist ungeschützt.")}</small>}
      </label>)}
    {manual && identities().map(([key,label]) => <label key={key}>{label}
      <input name={key} autoComplete="off" spellCheck={false} required/>
    </label>)}
  </>;
}

export function destination(form: FormData): Target {
  return Object.fromEntries(fields().map(([key]) => [key, String(form.get(key) ?? "").trim()])) as Target;
}

function fromFile(text: string): Sheet {
  const { format, host, repository, key, target } = JSON.parse(text);
  if (format !== 1 || ![host,repository,key].every(v => typeof v === "string" && v)
      || !fields().every(([k]) => typeof target[k] === "string")) throw Error();
  return {format,host,repository,key,target:Object.fromEntries(fields().map(([k]) => [k,target[k]])) as Target};
}

// `onSheet()` without a sheet: what was reviewed belongs to one that no longer is the one in front.
export function SheetInput({ onSheet }: { onSheet: (sheet?: Sheet) => void }) {
  const [manual, setManual] = useState(false);
  const [error, setError] = useState("");
  return <>
    {!manual ? <label className="backup-file">{tr("Rettungsblatt laden")}
      <input type="file" accept=".json,application/json" onChange={async event => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (!file) return;
        onSheet();
        setError("");
        try { onSheet(fromFile(await file.text())); }
        catch { setError(tr("Die Datei ist kein Rettungsblatt. Wähle die JSON-Datei von Lumen oder tippe die Angaben ab.")); }
      }}/>
    </label> : <form autoComplete="off" className="backup-fields" onChange={()=>onSheet()} onSubmit={event=>{
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      const id = (key: string) => String(form.get(key)).replace(/\s/g,"");
      onSheet({format:1,host:id("host"),key:id("key"),repository:id("repository"),target:destination(form)});
    }}>
      <TargetFields manual/>
      <button className="primary">{tr("Weiter")}</button>
    </form>}
    {error && <p role="alert" className="error">{error}</p>}
    <button className="secondary" onClick={()=>{onSheet();setManual(!manual);setError("");}}>{tr(manual ? "Datei auswählen" : "Angaben abtippen")}</button>
  </>;
}

// No saved form, object URL or hidden copy survives the user's action.
export function exportSheet(sheet: Sheet, print: boolean) {
  const title = tr("Lumen · Rettungsblatt");
  const instructions = tr("Schalte den bisherigen Server ab. Richte eine frische Installation mit Docker ein. Öffne ihren Einrichtungslink, wähle „Aus einer Sicherung zurückholen“ und dann den gewünschten Stand.");
  if (!print) {
    const blob = new Blob([JSON.stringify({title,warning:warning(),instructions,...sheet},null,2)], {type:"application/json"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "Lumen-" + sheet.target.bucket + ".json";
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),0);
    return;
  }
  const article = document.createElement("article");
  article.className = "backup-print";
  const line = (tag: string, text: string) => {
    const node = document.createElement(tag);
    node.textContent = text;
    article.append(node);
  };
  line("h1",title);
  line("strong",warning());
  line("p",instructions);
  for(const [key,label] of fields()) {line("h2",label);line("code",sheet.target[key]);}
  for(const [key,label] of identities()) {
    line("h2",label);
    line("code",key === "key" ? sheet.key.match(/.{1,8}/g)!.join(" ") : sheet[key]);
  }
  document.body.append(article);
  try { window.print(); } finally { article.remove(); }
}
