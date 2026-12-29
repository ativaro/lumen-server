import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, Check, Plus } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { RedirectAddress } from "./mcp-login";
import "./server-addresses.css";

type Addresses = { installation: string; main: string; addresses: string[]; services_redirect: string; inbox_redirect: string };
const path = "/server-addresses";
const here = location.origin;
function ip(address: string) {
  const host = new URL(address).hostname;
  return host.startsWith("[") || /^\d+\.\d+\.\d+\.\d+$/.test(host);
}

export function ServerAddresses() {
  const redirects = useRef<HTMLDetailsElement>(null);
  const [data, setData] = useState<Addresses>();
  const [typed, setTyped] = useState("");
  const [remove, setRemove] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [stale, setStale] = useState(false);
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    api<Addresses>(path, undefined, "GET", signal).then(result => {
      if (!signal.aborted) setData(result);
    }, () => {
      if (!signal.aborted) setError(tr("Die Serveradressen konnten nicht geladen werden."));
    });
    return () => controller.abort();
  }, [revision]);

  async function change(action: "add" | "main" | "remove", address: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await api<Addresses>(path, { action, address });
      setData(result);
      if (result.main !== data?.main && redirects.current) redirects.current.open = true;
      setRemove("");
      if (action === "add" && address === typed) setTyped("");
      setNotice(tr(action === "main" ? "Die Hauptadresse wurde geändert." :
        action === "add" ? "Adresse hinzugefügt." : "Adresse entfernt."));
    } catch (e) {
      setError((e as Error).message);
      setStale((e as { status?: number }).status !== 422);
    } finally {
      setBusy(false);
    }
  }
  const failure = error && <div className="inline-actions">
    <span className="error" role="alert">{error}</span>
    {(!data || stale) && <button className="secondary" onClick={() => {setRemove(""); setRevision(revision + 1);}}>{tr("Neu laden")}</button>}
  </div>;
  if (!data) return failure || <p role="status">{tr("Wird geladen …")}</p>;
  const newIP = ip(here) && !data.addresses.includes(here);
  const secondIP = newIP && data.addresses.some(ip);
  const extraIP = data.addresses.some(address => address !== data.installation && ip(address) && address.startsWith("https:"));
  return <section className="server-addresses" aria-label={tr("Serveradressen")} aria-busy={busy}>
    <p>{tr("Passkeys gelten je Servername. Dein Tresorpasswort funktioniert unter jeder Adresse.")}</p>
    {newIP && <div className="panel">
      {secondIP ? <>
        <strong>{here}</strong>
        <p>{tr("Hat dein Server eine neue IP-Adresse bekommen? Dann übernimm sie als Hauptadresse. Die bisherige IP-Adresse hat danach kein passendes Zertifikat mehr.")}</p>
      </> : <p>{tr("Du hast Lumen unter einer neuen IP-Adresse geöffnet.")} <strong>{here}</strong></p>}
      <button className="primary" disabled={busy} onClick={() => void change(secondIP ? "main" : "add", here)}>
        {secondIP ? tr("Als Hauptadresse übernehmen") : tr("Diese IP-Adresse aufnehmen")}
      </button>
    </div>}
    <ul>{data.addresses.map(address => {
      const opened = address === here, main = address === data.main, installed = address === data.installation;
      return <li key={address}>
        <div>
          <strong>{address}</strong>
          <div className="address-labels">
            {opened && <span><Check size={16} aria-hidden/>{tr("Hier geöffnet")}</span>}
            {main && <span>{tr("Hauptadresse")}</span>}
            {installed && <span>{tr("Installationsadresse")}</span>}
          </div>
        </div>
        <div className="inline-actions">
          {!opened && <a className="button secondary" href={address + "/?app=settings&section=server-addresses"} target="_blank" rel="noopener noreferrer">{tr("Dort öffnen")}<ArrowUpRight size={16} aria-hidden/></a>}
          {opened && !main && <button className="secondary" disabled={busy} onClick={() => void change("main", address)}>{tr("Zur Hauptadresse machen")}</button>}
          {!opened && !installed && remove !== address &&
            <button className="secondary" disabled={busy} onClick={() => setRemove(address)}>{tr("Entfernen")}</button>}
        </div>
        {remove === address && <div className="address-confirm">
          {main && <p>{tr("Danach ist die Installationsadresse wieder die Hauptadresse.")}</p>}
          <p>{tr("Geräte, die diese Adresse verwenden, brauchen danach eine andere erreichbare Serveradresse. In Lumen Desktop trennst du dafür zuerst die Verbindung und verbindest ihn dann mit einem neuen Link.")}</p>
          <div className="inline-actions">
            <button className="secondary" disabled={busy} onClick={() => setRemove("")}>{tr("Abbrechen")}</button>
            <button className="secondary" disabled={busy} onClick={() => void change("remove", address)}>{tr("Adresse entfernen")}</button>
          </div>
        </div>}
      </li>;
    })}</ul>
    {data.addresses.some(address => address !== here && address !== data.main) &&
      <p className="muted">{tr("Soll eine andere Adresse die Hauptadresse werden? Öffne Lumen dort und melde dich an.")}</p>}
    {(extraIP || newIP && location.protocol === "https:") && <p role="note">{tr("Beim mitgelieferten HTTPS-Webserver gilt das Zertifikat für eine neue IP-Adresse erst nach dem nächsten Neustart des Webteils. Bis dahin kann der Browser warnen.")}</p>}
    {failure}
    {notice && <p role="status">{notice}</p>}
    <form className="inline-actions" onSubmit={e => {e.preventDefault(); void change("add", typed);}}>
      <label>{tr("Weitere Serveradresse")}<input type="url" required value={typed} autoComplete="off" spellCheck={false}
        placeholder={data.installation} onChange={e => setTyped(e.target.value)}/></label>
      <button className="primary" disabled={busy || !typed.trim()}><Plus size={16} aria-hidden/>{tr("Hinzufügen")}</button>
    </form>
    <p className="muted">{tr("Trage nur Adressen ein, die du selbst verwaltest und die zu diesem Server führen. Der mitgelieferte HTTPS-Webserver stellt dafür ein eigenes Zertifikat aus. Bei Kubernetes oder einem eigenen Webzugang richtest du das Zertifikat selbst ein.")}</p>
    <details ref={redirects}>
      <summary>{tr("Rücksprungadressen für Google und Microsoft")}</summary>
      <p>{tr("Wenn du die Hauptadresse wechselst, trage die neuen Rücksprungadressen bei den Diensten ein und melde dich erneut an.")}</p>
      <h3>{tr("Google und andere Dienste")}</h3>
      <RedirectAddress address={data.services_redirect}/>
      <h3>{tr("Outlook und Microsoft 365")}</h3>
      <RedirectAddress address={data.inbox_redirect}/>
    </details>
  </section>;
}
