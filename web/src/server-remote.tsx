import { useEffect, useRef, useState } from "react";
import { ArrowUpRight } from "lucide-react";
import guide from "../../docs/remote-access.md?url";
import { api, whyWaiting } from "./api";
import { useOwnCertificate } from "./device-setup";
import { UpdateCommand } from "./update-setup";
import { tr } from "./i18n";
import { useQrImage } from "./qr-image";
import "./server-remote.css";

type Provider = {id: string; revision: number; bytes: number; management: string; state: string; address: string; retained: boolean; https_required: boolean; download: boolean | null};
type Status = {https: boolean; installation: string; available: boolean; outdated?: boolean; cluster: boolean; providers: Provider[]};
type Change = {op: "enable" | "disable" | "forget"; provider: string; revision: number; key?: string; management?: string};

const tailscaleDNS = "https://login.tailscale.com/admin/dns";
const dnsHelp = "https://docs.netbird.io/manage/dns/custom-zones";
function link(href: string, text: string) {
  return <a href={href} target="_blank" rel="noreferrer">{text} <ArrowUpRight size={14}/></a>;
}

function instructions(id: string, own: boolean, management: string, useDNS: boolean, login: boolean) {
  const signedIn = tr("Das Gerät ist bereits angemeldet.");
  if (id === "netbird") {
    let dashboard = "https://app.netbird.io";
    if (own) {
      try {
        const url = new URL(management);
        if (url.protocol === "https:" && !url.username && !url.password) dashboard = url.origin;
      } catch { /* Still typing the server address. */ }
    }
    return {name:"NetBird", steps:[
      link("https://netbird.io/download", own ? tr("Lade die NetBird-App auf dein Handy und wähle darin deinen eigenen Server.")
        : tr("Lade die NetBird-App auf dein Handy und lege ein Konto an.")),
      login ? link(dashboard + "/setup-keys", tr("Erstelle einen einmaligen Setup Key und füge ihn hier ein.")) : signedIn,
      useDNS ? link(dnsHelp, tr("Lass im NetBird-DNS deine eigene Domain mit gültigem Zertifikat auf das neue Gerät zeigen.")) :
        link("/geraet-einrichten", tr("Bestätige bei Bedarf zuhause Lumens Stammzertifikat auf dem Handy.")),
    ]};
  }
  if (id === "tailscale") return {name:"Tailscale", steps:[
    link("https://tailscale.com/download", tr("Lade die Tailscale-App auf dein Handy und lege ein Konto an.")),
    link(tailscaleDNS, tr("Schalte MagicDNS und HTTPS ein. Der Gerätename im Zertifikat wird öffentlich sichtbar.")),
    <>
      {login ? link("https://login.tailscale.com/admin/settings/keys", tr("Erstelle einen einmaligen Auth Key und füge ihn hier ein.")) : signedIn}{" "}
      {link("https://login.tailscale.com/admin/machines", tr("Damit die Geräteanmeldung nicht nach einiger Zeit abläuft, kannst du den Ablauf in der Geräteliste abschalten."))}
    </>,
  ]};
}

function message({state, https_required}: Provider) {
  if (state === "failed" && https_required) {
    return link(tailscaleDNS, tr("Schalte HTTPS bei Tailscale ein und versuche es erneut."));
  }
  switch (state) {
    case "starting": return tr("Lumen verbindet sich, lass diese Seite geöffnet.");
    case "stopping": return tr("Lumen trennt die Verbindung, lass diese Seite geöffnet.");
    case "online": return tr("Öffne die Adresse auf dem Handy mit aktiver App.");
    case "address": return tr("Diese Serveradresse ist nicht möglich, prüfe den Gerätenamen beim Anbieter.");
    case "offline": return tr("Lumen ist gerade nicht erreichbar und versucht es weiter. Schalte die Verbindung bei Bedarf aus und wieder ein.");
    case "login": return tr("Die Anmeldung ist fehlgeschlagen, gib einen neuen Schlüssel ein.");
    case "failed": return tr("Der Start ist fehlgeschlagen, prüfe die Verbindung und versuche es erneut.");
    case "off": return tr("Aus");
    default: return tr("Prüfe die Verbindung zum Update-Dienst.");
  }
}

function Connection({item, status, useDNS, busy, change}: {item: Provider; status: Status; useDNS: boolean; busy: boolean; change: (c: Change) => void}) {
  const {id, revision, state, retained} = item;
  const {cluster, installation} = status;
  const [own, setOwn] = useState(!!item.management);
  const [management, setManagement] = useState(item.management);
  const [forget, setForget] = useState(false);
  const online = state === "online";
  const address = id === "netbird" && useDNS && !cluster ? installation : item.address;
  const image = useQrImage(online ? address : "");
  const stopped = ["off", "login", "failed"].includes(state);
  const login = !retained || state === "login";
  const info = instructions(id, own, management, useDNS, login);
  if (!info) return null;
  if (state === "domain") return <section data-provider={id} aria-label={info.name}>
    <h3>{info.name}</h3>
    <p>{tr("Für NetBird unter Kubernetes brauchst du eine eigene Domain mit gültigem Zertifikat.")}</p>
  </section>;
  const target = {provider:id, revision};
  return <section data-provider={id} aria-label={info.name}>
    <div className="remote-title">
      <h3>{info.name}</h3>
      <span className="remote-status" role="status" data-online={online}>{message(item)}</span>
    </div>
    {stopped ? <form onSubmit={event => {
      event.preventDefault();
      const values = new FormData(event.currentTarget);
      event.currentTarget.reset();
      change({op:"enable", ...target, key:String(values.get("key") || "").trim(), management:own ? management.trim() : ""});
    }}>
      {id === "netbird" && !retained && <>
        <label className="remote-own"><input type="checkbox" checked={own} onChange={e=>setOwn(e.target.checked)}/>
          {tr("Eigener NetBird-Server")}</label>
        {own && <label className="remote-host">{tr("Verwaltungsadresse")}
          <input type="url" required pattern="https://.+" autoComplete="off" spellCheck={false}
            value={management} onChange={e=>setManagement(e.target.value)} /></label>}
      </>}
      {(login || state === "failed") && <ol>{info.steps.map((step, i) => <li key={i}>{step}</li>)}</ol>}
      <div className="remote-controls">
        {login && <label>{tr("Schlüssel")}<input name="key" required type="password" autoComplete="off" spellCheck={false} /></label>}
        <button className="primary" disabled={busy}>{item.download ? tr("Laden und einschalten") : tr("Einschalten")}</button>
        {(item.download || (!retained && item.download == null)) &&
          <small>{item.download ? tr("Download") : tr("Größe")} · {Math.ceil(item.bytes/1000000)} {tr("MB")}</small>}
      </div>
      {retained && <div className="inline-actions">
        {forget && <p>{tr("Danach brauchst du einen neuen Schlüssel und kannst das Gerät beim Anbieter entfernen.")}</p>}
        <button className="secondary" type="button" disabled={busy} onClick={() => {
          if (!forget) setForget(true);
          else {setForget(false); change({op:"forget", ...target});}
        }}>{forget ? tr("Jetzt entfernen") : tr("Verbindung entfernen")}</button>
        {forget && <button type="button" className="secondary" onClick={() => setForget(false)}>{tr("Abbrechen")}</button>}
      </div>}
    </form> : <div className="remote-connected">
      {image && <img src={image} width="148" height="148" alt={tr("QR-Code mit der Serveradresse")}/>}
      <div>
        {online && <a href={address} target="_blank" rel="noreferrer">{address}</a>}
        {item.address === location.origin && installation !== location.origin ? <p>{tr("Öffne Lumen zuerst unter deiner Adresse zuhause.")}</p> :
          <button type="button" className="secondary" disabled={busy || state === "stopping"}
            onClick={() => change({op:"disable", ...target})}>{tr("Ausschalten")}</button>}
      </div>
    </div>}
    {id === "netbird" && useDNS && online && <a href={dnsHelp} target="_blank" rel="noreferrer">
      {tr("Lass im NetBird-DNS deine eigene Domain mit gültigem Zertifikat auf das neue Gerät zeigen.")}
    </a>}
    {id === "netbird" && !useDNS && <p className="muted">{tr("Mit eigener Domain und gültigem Zertifikat kannst du im NetBird-DNS deinen Servernamen auf das neue Gerät zeigen lassen.")}</p>}
  </section>;
}

export function ServerRemote() {
  const [status, setStatus] = useState<Status>();
  const pem = useOwnCertificate();
  const [actionError, setActionError] = useState("");
  const [syncError, setSyncError] = useState("");
  const error = actionError || syncError;
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);

  async function refresh(change?: Change) {
    if (pending.current && !change) return;
    pending.current?.abort();
    const request = pending.current = new AbortController();
    if (change) {setBusy(true); setActionError("");}
    try {
      const result = await api<Status>("/server-remote", change ?? {op:"sync"}, "POST", request.signal);
      if (!request.signal.aborted) {setStatus(result); setSyncError("");}
    } catch (e) {
      if (!request.signal.aborted) {
        const report = change ? setActionError : setSyncError;
        report(whyWaiting(e) || tr("Prüfe die Verbindung zum Update-Dienst."));
      }
    } finally {
      if (pending.current === request) {pending.current = null; setBusy(false);}
    }
  }
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => {if (!document.hidden) void refresh();}, 4000);
    return () => {clearInterval(timer); pending.current?.abort(); pending.current = null;};
  }, []);

  return <div className="server-remote">
    <p>{tr("Tailscale und NetBird sind Apps für ein privates Netz zwischen Handy und Lumen – eine davon genügt.")}{" "}
      <a className="remote-guide" href={guide} download="remote-access.md">{tr("Anleitung auf Englisch herunterladen")}</a>
    </p>
    {error && <div role="alert" className="error">{error}</div>}
    {!status ? !error && <p role="status">{tr("Wird geladen …")}</p> :
      !status.https ? <p>{tr("Diese Installation nutzt nur HTTP. Für den Zugriff unterwegs brauchst du HTTPS.")}</p> :
      !status.available ? <div className="su-setup">
        <p>{tr(!status.outdated ? "Dafür braucht Lumen den Update-Dienst." :
          status.cluster ? "Der Update-Dienst ist dafür noch zu alt. Wer deinen Server betreut, muss ihn erneuern." :
          "Der Update-Dienst ist dafür noch zu alt. Dieser Befehl am Server erneuert ihn:")}</p>
        {!status.cluster && <UpdateCommand outdated={status.outdated}/>}
      </div> :
      <>
        <p>{tr("Zuhause bleibt Lumen unter der bisherigen Adresse erreichbar.")}{" "}{tr("Über Tailscale und NetBird werden Ton und Bild von Besprechungen nicht übertragen.")}</p>
        {status.providers.map(item => item.id === "netbird" && !status.cluster && pem === undefined ? null :
          <Connection key={item.id + ":" + item.revision} item={item} status={status}
            useDNS={status.cluster || !pem} busy={busy} change={refresh}/>)}
      </>}
  </div>;
}
