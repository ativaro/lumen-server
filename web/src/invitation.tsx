import { useEffect, useState } from "react";
import { Copy } from "lucide-react";
import qrcode from "qrcode-generator";
import { tr } from "./i18n";
import { invitationLink } from "./invitation-link";
import "./invitation.css";

export function Invitation({ token, address, action }: {
  token: string;
  address?: string;
  action: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const link = invitationLink(address, token);
  const [image, setImage] = useState("");
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    const qr = qrcode(0, "M");
    qr.addData(link);
    qr.make();
    // Blob images also work with the server's strict image CSP.
    const bytes = Uint8Array.from(atob(qr.createDataURL(5, 20).split(",")[1]), c => c.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes], { type: "image/gif" }));
    setImage(url);
    return () => URL.revokeObjectURL(url);
  }, [link]);
  return <div className="invitation-card">
    {image && <img src={image} alt={tr("QR-Code zur Einladung")} width="220" height="220" />}
    <div className="invitation-content">
      <h3>{tr("Scannen. Konto anlegen. Loslegen.")}</h3>
      <p>{tr("Mit der Handykamera scannen oder den Link weitergeben. Der Einladungscode wird automatisch übernommen.")}</p>
      <small>{new URL(link).host} · {tr("Einmal verwendbar · 48 Stunden gültig")}</small>
      <button className="secondary" onClick={() => action(async () => {
        await navigator.clipboard.writeText(link);
        setCopied(true);
      })}><Copy size={16}/>{tr(copied ? "Einladungslink kopiert" : "Einladungslink kopieren")}</button>
      <span className="sr-only" role="status">{copied ? tr("Einladungslink kopiert") : ""}</span>
      <p className="muted">{tr("Nur mit der gewünschten Person teilen. Sie muss diesen Server erreichen können, zum Beispiel im Heimnetz oder per VPN.")}</p>
      <details><summary>{tr("Code manuell verwenden")}</summary>
        <div className="secret-once"><code>{token}</code><button className="secondary" onClick={() => action(() => navigator.clipboard.writeText(token))}><Copy size={16}/>{tr("Kopieren")}</button></div>
      </details>
    </div>
  </div>;
}
