import { useEffect, useRef, useState } from "react";
import { Check, QrCode, Smartphone, X } from "lucide-react";
import qrcode from "qrcode-generator";
import { api } from "./api";
import { tr, locale } from "./i18n";
import "./mobile-login.css";

type Ticket = { id: string; token: string; expires: string };
type State = { state: "waiting" | "claimed" | "approved" | "connected"; check_code: string | null };
export function MobileLogin({ device, onConnected }: { device?: { id: string; name: string }; onConnected?: () => Promise<void> } = {}) {
  const completed = useRef(new Set<string>());
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [status, setStatus] = useState<State>({ state: "waiting", check_code: null });
  const [sessions, setSessions] = useState<{ id: string; expires: string }[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [remaining, setRemaining] = useState(0);
  const [image, setImage] = useState("");
  const loadSessions = () => api<typeof sessions>("/auth/mobile/sessions").then(setSessions);
  useEffect(() => { loadSessions().catch(e => setError(e.message)); }, []);
  useEffect(() => {
    if (!ticket || status.state === "connected") return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const left = Math.max(0, Math.ceil((Date.parse(ticket.expires) - Date.now()) / 1000));
      setRemaining(left);
      if (!left) { setTicket(null); setError(tr("Code abgelaufen. Bitte erneut starten.")); return; }
      try {
        const next = await api<State>("/auth/mobile/" + ticket.id);
        if (stopped) return;
        if (next.state === "connected") completed.current.add(ticket.id);
        setStatus(next);
        if (next.state === "connected") { await loadSessions(); await onConnected?.(); return; }
        timer = setTimeout(poll, 1500);
      } catch (e: any) {
        if (!stopped) { setError(e.message); setTicket(null); }
      }
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [ticket, status.state === "connected"]);
  // Unmount cancels a still-pending grant; no QR token goes to an external service.
  useEffect(() => {
    if (!ticket || status.state === "connected") return;
    return () => { if (!completed.current.has(ticket.id)) void api("/auth/mobile/" + ticket.id, undefined, "DELETE").catch(() => {}); };
  }, [ticket]);
  useEffect(() => {
    if (!ticket) { setImage(""); return; }
    const qr = qrcode(0, "M");
    qr.addData("lumen://connect?server=" + encodeURIComponent(location.origin) + "#" + ticket.token);
    qr.make();
    const bytes = Uint8Array.from(atob(qr.createDataURL(5, 20).split(",")[1]), c => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: "image/gif" }));
    setImage(url);
    return () => URL.revokeObjectURL(url);
  }, [ticket]);
  async function run(fn: () => Promise<void>) {
    setBusy(true); setError("");
    try { await fn(); } catch (e: any) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <section className="panel form-panel mobile-login">
    <div className="mobile-login-heading"><Smartphone size={24}/><div><h2>{tr("Lumen Mobile verbinden")}</h2><p>{tr("Mit dem iPhone anmelden, ohne dein Passwort abzutippen.")}</p></div></div>
    {device && <p>{device.name} · {device.id.slice(0, 8)}<br/>{tr("Der bestehende Geräteeintrag und seine Freigaben bleiben erhalten. Nach deiner Bestätigung wird die bisherige Anmeldung beendet.")}</p>}
    {!ticket && <button className="primary" disabled={busy} onClick={() => run(async () => {
      const value = await api<Ticket>("/auth/mobile", { target_device_id: device?.id });
      setRemaining(120); setStatus({ state: "waiting", check_code: null }); setTicket(value);
    })}><QrCode size={18}/>{tr("iPhone verbinden")}</button>}
    {ticket && <div className="mobile-login-pairing" aria-live="polite">
      {status.state === "waiting" ? <><img src={image} alt={tr("QR-Code mit der iPhone-Kamera scannen")} width={240} height={240}/><div><h3>{tr("Mit der iPhone-Kamera scannen")}</h3><p>{tr("Öffne den Code in Lumen Mobile. Prüfe dort die Serveradresse und starte die Verbindung.")}</p><small>{tr("Noch gültig")}: {remaining} s</small></div></> : status.state === "connected" ? <div><Check size={28}/><h3>{tr("iPhone verbunden")}</h3><p>{tr("Drive und Gespräche sind jetzt auf deinem iPhone verfügbar.")}</p></div> : <div>
        <h3>{tr("Prüfnummer vergleichen")}</h3><strong className="mobile-login-code">{status.check_code}</strong>
        <p>{tr("Bestätige nur, wenn diese Nummer auch auf deinem iPhone steht. Du meldest das iPhone bei deinem Konto an.")}</p>
        {status.state === "claimed" ? <button className="primary" disabled={busy} onClick={() => run(async () => {
          await api("/auth/mobile/" + ticket.id + "/approve", {});
          setStatus(s => ({ ...s, state: "approved" }));
        })}>{tr("Nummer stimmt · Verbindung erlauben")}</button> : <p>{tr("Bestätigt. Anmeldung auf dem iPhone läuft …")}</p>}
        <small>{tr("Noch gültig")}: {remaining} s</small>
      </div>}
      <button className="secondary" disabled={busy} onClick={() => run(async () => {
        if (status.state !== "connected") await api("/auth/mobile/" + ticket.id, undefined, "DELETE");
        setTicket(null);
      })}><X size={16}/>{tr(status.state === "connected" ? "Fertig" : "Abbrechen")}</button>
    </div>}
    {error && <p role="alert">{error}</p>}
    {sessions.length > 0 && <div><h3>{tr("Angemeldete iPhones")}</h3>{sessions.map(s => <div className="list-row" key={s.id}><Smartphone size={20}/><span><strong>Lumen Mobile</strong><small>{tr("Sitzung gültig bis")} {new Date(s.expires).toLocaleString(locale())}</small></span><button className="secondary" disabled={busy} onClick={() => run(async () => { await api("/auth/mobile/sessions/" + s.id, undefined, "DELETE"); await loadSessions(); })}>{tr("Abmelden")}</button></div>)}</div>}
    <small className="muted">{tr("Der Code ist zwei Minuten gültig und nur einmal verwendbar. Dein Passwort steht nicht im Code; die mobile Sitzung kannst du hier jederzeit beenden.")}</small>
  </section>;
}
