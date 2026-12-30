import { S3Address } from "./s3-address";
import { useRef, useState } from "react";
import { tr } from "./i18n";
import "./server-backup.css";

export type Kind = "s3" | "sftp" | "smb";
export type Pin = {host_key:string;fingerprint:string;previous?:string;address?:string;port?:number};
type Device = {address:string;port:number;access:string;secret?:string;prefix:string} & (
  {kind:"sftp";host_key:string;fingerprint:string} | {kind:"smb";share:string;domain:string}
);
type S3 = { endpoint: string; bucket: string; region: string; prefix: string; access: string; secret: string };
export type Target = S3 | Device;
export type Sheet = { format: 1|2; host: string; key: string; repository: string; target: Target };

export const targetName = (target:Target) => "kind" in target?target.address:target.bucket;
export const deviceNote = () => tr("Das Passwort des Geräts steht nicht hier. Beim Zurückholen fragt Lumen danach.");
export function KindSelect({kind,change,devices}:{kind:Kind;change:(k:Kind)=>void;devices:string[]}) {
  return devices.length>0?<label>{tr("Zielart")}<select name="kind" value={kind} onChange={e=>change(e.target.value as Kind)}>
    <option value="s3">S3</option>
    {devices.includes("smb")&&<option value="smb">{tr("Netzwerkfreigabe (SMB)")}</option>}
    {devices.includes("sftp")&&<option value="sftp">{tr("SFTP")}</option>}
  </select></label>:null;
}

export function DeviceAccess({user}:{user?:string}) {
  return <>
    <label>{tr("Benutzername")}<input name="access" defaultValue={user} required autoComplete="off" spellCheck={false}/></label>
    <label>{tr("Passwort")}<input type="password" name="secret" required autoComplete="new-password"/></label>
  </>;
}

export function ConfirmKey({pin,confirm}:{pin:Pin;confirm:(value:boolean)=>void}) {
  return <>
    <strong>{pin.address} · {tr("Port")} {pin.port}</strong>
    {pin.previous&&pin.previous!==pin.fingerprint&&<p role="alert">{tr("Bisheriger Geräteschlüssel")} · {pin.previous}</p>}
    <code>{pin.host_key.split(" ")[0]} · {pin.fingerprint}</code>
    <small>{tr("Vergleiche den Fingerabdruck mit dem am Gerät. Bestätige nur, wenn beide übereinstimmen.")}</small>
    <label className="backup-check"><input type="checkbox" required onChange={e=>confirm(e.target.checked)}/>{tr("Schlüssel bestätigen")}</label>
    <input type="hidden" name="host_key" value={pin.host_key}/>
    <input type="hidden" name="fingerprint" value={pin.fingerprint}/>
  </>;
}

type Location = {kind:"sftp"|"smb";address:string;port:string;share:string;path:string;user:string;domain?:string};

export function deviceAddress(value:string):Location|undefined {
  if(value.startsWith("\\\\")) {
    const [address,share="",...parts]=value.slice(2).split("\\");
    if(address)return {kind:"smb",address,port:"445",share,path:parts.join("/"),user:""};
  }
  if(!/^(smb|sftp):\/\//i.test(value))return;
  try {
    const url=new URL(value);
    const kind=url.protocol==="smb:"?"smb":"sftp";
    const path=decodeURIComponent(url.pathname);
    const [,share="",...parts]=path.split("/");
    if(url.hostname&&!url.search&&!url.hash)return {kind,address:url.hostname.replace(/^\[|\]$/g,""),
      port:url.port||(kind==="sftp"?"22":"445"),share:kind==="smb"?share:"",
      path:kind==="smb"?parts.join("/"):path,user:decodeURIComponent(url.username)};
  }catch{/* Keep an unfinished address editable. */}
}

export function DeviceFields({kind,pin,manual=false,reset,initial}:{kind:Kind;pin?:Pin;manual?:boolean;reset:()=>void;initial?:Location}) {
  const [address,setAddress]=useState(initial?.address??"");
  const [port,setPort]=useState(initial?.port??(kind==="sftp"?"22":"445"));
  const [path,setPath]=useState(initial?.path??""), [share,setShare]=useState(initial?.share??"");
  const [user,setUser]=useState(initial?.user??""), [confirmed,confirm]=useState(false);
  function clear(){confirm(false);reset();}
  function parse(value:string){
    clear();
    const parsed=deviceAddress(value);
    if(!parsed||parsed.kind!==kind){setAddress(value);return;}
    setAddress(parsed.address);setPort(parsed.port);setPath(parsed.path);setShare(parsed.share);setUser(parsed.user);
  }
  return <>
    {kind==="sftp"&&!manual&&<small>{tr("Schalte SFTP am Gerät ein. Bei vielen Netzwerkspeichern ist es ab Werk ausgeschaltet.")}</small>}
    <label>{tr("Adresse")}<input name="address" value={address} onChange={e=>parse(e.target.value)} required autoComplete="off" spellCheck={false}/>
      {!manual&&<small>{tr("Gib den Gerätenamen oder die IP-Adresse ein. Du kannst auch einen Netzwerkpfad oder eine SFTP-Adresse einfügen.")}</small>}</label>
    <label>{tr("Port")}<input type="number" min="1" max="65535" name="port" value={port} required onChange={e=>{clear();setPort(e.target.value);}}/></label>
    {kind==="smb"&&<>
      <label>{tr("Netzwerkfreigabe")}<input name="share" value={share} onChange={e=>setShare(e.target.value)} required spellCheck={false}/></label>
      <label>{tr("Domäne")}<input name="domain" defaultValue={initial?.domain} placeholder={tr("WORKGROUP")} spellCheck={false}/></label>
    </>}
    <label>{tr("Ordner")}<input name="prefix" value={path} onChange={e=>setPath(e.target.value)} required={manual} spellCheck={false}/>
      {!manual&&<small>{kind==="smb"?tr("Leer für die Netzwerkfreigabe. Lumen braucht dort das Recht, Dateien aufzulisten, zu lesen, zu schreiben und zu löschen."):tr("Leer für den persönlichen Ordner. Lumen braucht dort das Recht, Dateien aufzulisten, zu lesen, zu schreiben und zu löschen.")}</small>}</label>
    {kind==="sftp"&&pin&&<ConfirmKey pin={pin} confirm={confirm}/>}
    {(kind==="smb"||manual||confirmed)&&<DeviceAccess key={address+":"+port} user={user}/>}
  </>;
}

export const reconnectHint = () => tr("Ein zurückgeholter Server sichert erst wieder, wenn du das Ziel mit dem Rettungsblatt neu verbindest.");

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
  return <>
    {fields().filter(([key])=>!credentials||key==="access"||key==="secret").map(([key, label, description]) =>
      key === "endpoint" ? <S3Address key={key} label={label} hint={manual ? undefined : description} backup /> :
      <label key={key}>{label}
        <input name={key} required={manual || key !== "prefix"} autoComplete="off" spellCheck={false}
          type={key === "secret" && !manual ? "password" : "text"} />
        {!manual && <small>{description}</small>}
      </label>)}
    {manual && identities().map(([key,label]) => <label key={key}>{label}
      <input name={key} autoComplete="off" spellCheck={false} required/>
    </label>)}
  </>;
}

export function destination(form: FormData): Target {
  const kind=form.get("kind");
  if(kind==="sftp"||kind==="smb"){
    const read=(key:string)=>String(form.get(key)??"");
    const common={address:read("address").trim(),port:Number(form.get("port")),prefix:read("prefix"),access:read("access"),secret:read("secret")};
    return kind==="smb"?{...common,kind,share:read("share"),domain:read("domain").trim()}:
      {...common,kind,host_key:read("host_key").trim(),fingerprint:read("fingerprint").trim()};
  }
  return Object.fromEntries(fields().map(([key]) => [key, String(form.get(key) ?? "").trim()])) as Target;
}

function fromFile(text: string): Sheet {
  const { format, host, repository, key, target } = JSON.parse(text);
  if(![host,repository,key].every(v => typeof v === "string" && v))throw Error();
  if(format===2){
    const {kind,address,port,access,prefix,host_key,fingerprint,share,domain=""}=target;
    if(!Number.isInteger(port)||![address,access,prefix].every(v=>typeof v==="string"&&v))throw Error();
    if(kind==="smb"&&typeof share==="string"&&share&&typeof domain==="string")
      return {format,host,repository,key,target:{kind,address,port,access,prefix,share,domain}};
    if(kind!=="sftp"||![host_key,fingerprint].every(v=>typeof v==="string"&&v))throw Error();
    return {format,host,repository,key,target:{kind,address,port,access,prefix,host_key,fingerprint}};
  }
  if (format !== 1 || !fields().every(([k]) => typeof target[k] === "string")) throw Error();
  return {format,host,repository,key,target:Object.fromEntries(fields().map(([k]) => [k,target[k]])) as Target};
}

// `onSheet()` without a sheet: what was reviewed belongs to one that no longer is the one in front.
// A device may have a new address, folder or key since its sheet was written. The key is read without the password;
// one that matches the sheet goes on, any other is shown for the person to compare.
export function SheetInput({ onSheet, readKey }: { onSheet: (sheet?: Sheet) => void; readKey: (address:string,port:number,done:(pin:Pin)=>void)=>void }) {
  const [loaded,load]=useState<Sheet>();
  const [kind,setKind]=useState<Kind>("s3");
  const [manual, setManual] = useState(false);
  const [error, setError] = useState("");
  const [pin,setPin]=useState<Pin>();
  const revision=useRef(0);
  function changed(){revision.current++;onSheet();}
  function forget(){setPin(undefined);changed();}
  function review(sheet:Sheet,known?:string){
    const target=sheet.target;
    if(!("kind" in target)||target.kind!=="sftp"||pin)return onSheet(sheet);
    const current=revision.current,{address,port}=target;
    readKey(address,port,({host_key,fingerprint})=>{
      if(current!==revision.current)return;
      if(fingerprint===known)onSheet({...sheet,target:{...target,host_key,fingerprint}});
      else setPin({host_key,fingerprint,previous:known,address,port});
    });
  }
  const saved=loaded&&"kind" in loaded.target?loaded.target:undefined;
  return <>
    {!manual ? <label className="backup-file">{tr("Rettungsblatt laden")}
      <input type="file" accept=".json,application/json" onChange={async event => {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (!file) return;
        forget();load(undefined);
        setError("");
        try { const parsed=fromFile(await file.text());if(parsed.format===2)load(parsed);else onSheet(parsed); }
        catch { setError(tr("Die Datei ist kein Rettungsblatt. Wähle die JSON-Datei von Lumen oder tippe die Angaben ab.")); }
      }}/>
    </label> : <form autoComplete="off" className="backup-fields" onChange={changed} onSubmit={event=>{
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      const id = (key: string) => String(form.get(key)).replace(/\s/g,"");
      review({format:kind==="s3"?1:2,host:id("host"),key:id("key"),repository:id("repository"),target:destination(form)});
    }}>
      <KindSelect kind={kind} change={k=>{setPin(undefined);setKind(k);}} devices={["sftp","smb"]}/>
      {kind==="s3"?<TargetFields manual/>:<>
        <DeviceFields key={kind} kind={kind} manual pin={pin} reset={forget}/>
        {identities().map(([key,label])=><label key={key}>{label}<input name={key} required spellCheck={false}/></label>)}
      </>}
      <button className="primary">{tr("Weiter")}</button>
    </form>}
    {!manual&&loaded&&saved&&<form key={loaded.repository} autoComplete="off" className="backup-fields" onChange={changed} onSubmit={e=>{
      e.preventDefault();
      review({...loaded,target:destination(new FormData(e.currentTarget))},saved.kind==="sftp"?saved.fingerprint:undefined);
    }}>
      {saved.kind==="sftp"&&<code>{saved.fingerprint}</code>}
      <small>{deviceNote()}</small>
      <input type="hidden" name="kind" value={saved.kind}/>
      <DeviceFields kind={saved.kind} manual pin={pin} reset={forget} initial={{kind:saved.kind,address:saved.address,port:String(saved.port),
        share:saved.kind==="smb"?saved.share:"",domain:saved.kind==="smb"?saved.domain:"",path:saved.prefix,user:saved.access}}/>
      <button className="primary">{tr("Weiter")}</button>
    </form>}
    {error && <p role="alert" className="error">{error}</p>}
    <button className="secondary" onClick={()=>{forget();load(undefined);setManual(!manual);setError("");}}>{tr(manual ? "Datei auswählen" : "Angaben abtippen")}</button>
  </>;
}

// No saved form, object URL or hidden copy survives the user's action.
export function exportSheet(sheet: Sheet, print: boolean) {
  const title = tr("Lumen · Rettungsblatt");
  const instructions = tr("Schalte den bisherigen Server ab. Richte eine frische Installation mit Docker ein. Öffne ihren Einrichtungslink, wähle „Aus einer Sicherung zurückholen“ und dann den gewünschten Stand.")+(sheet.format===2?" "+deviceNote():"");
  if("kind" in sheet.target){const target={...sheet.target};delete target.secret;sheet={...sheet,target};}
  if (!print) {
    const blob = new Blob([JSON.stringify({title,warning:warning(),instructions,...sheet},null,2)], {type:"application/json"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "Lumen-" + targetName(sheet.target) + ".json";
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
  const target=sheet.target;
  if("kind" in target){
    const connection=target.kind==="sftp"?[[tr("Geräteschlüssel"),target.host_key],[tr("Fingerabdruck"),target.fingerprint]]:
      [[tr("Netzwerkfreigabe"),target.share],[tr("Domäne"),target.domain||"WORKGROUP"]];
    for(const [label,value] of [[tr("Zielart"),target.kind.toUpperCase()],[tr("Adresse"),target.address],[tr("Port"),String(target.port)],
        [tr("Ordner"),target.prefix],[tr("Benutzername"),target.access],...connection]){
      line("h2",label);line("code",value);
    }
  }else for(const [key,label] of fields()) {line("h2",label);line("code",target[key]);}
  for(const [key,label] of identities()) {
    line("h2",label);
    line("code",key === "key" ? sheet.key.match(/.{1,8}/g)!.join(" ") : sheet[key]);
  }
  document.body.append(article);
  try { window.print(); } finally { article.remove(); }
}
