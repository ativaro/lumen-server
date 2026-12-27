import { useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";
import { tr } from "./i18n";
import { isLoopback } from "./provider-options";

/** The one sentence for a provider address the administration has not approved, also for one it withdrew since
 *  (`provider::NOT_APPROVED`). */
export const notApproved = () => tr("Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.");

/** The second, deliberate step for an address without encryption. */
export function PlaintextNote({ origin, busy, allow, cancel }: { origin: string; busy: boolean; allow: () => void; cancel?: () => void }) {
  return (
    <div role="note" className="connection-note">
      <ShieldAlert size={16} aria-hidden="true" />
      <div>
        <strong>
          {tr("Diese Verbindung ist unverschlüsselt:")} <code>{origin}</code>
        </strong>
        <p>
          {tr("Nutze sie nur in deinem eigenen Netz: Anfragen, Antworten und ein Schlüssel können dort mitgelesen werden.")}
        </p>
        <div className="inline-actions">
          <button type="button" className="secondary" disabled={busy} onClick={allow}>
            {tr("Unverschlüsselt erlauben")}
          </button>
          {cancel && <button type="button" className="text-button" onClick={cancel}>{tr("Abbrechen")}</button>}
        </div>
      </div>
    </div>
  );
}

/** Directly under an address that is not approved yet: the administration allows exactly that one there, everyone
 *  else reads whom to ask for it. `localhost` is nobody's to allow: it names the Lumen server itself. `noLoad`: where
 *  the page sees the approval by itself, so no button is named for afterwards. */
export function AddressApproval({ address, admin, busy, approve, noLoad }: {
  address: string; admin: boolean; busy: boolean; approve: (origin: string, plaintext: boolean) => Promise<string>; noLoad?: boolean;
}) {
  // What the server refused to allow is said where she asked.
  const [refused, setRefused] = useState("");
  useEffect(() => setRefused(""), [address]);
  if (isLoopback(address))
    return <p>{tr("localhost meint den Lumen-Server selbst. Nimm die Netzadresse des Rechners mit dem Modell, zum Beispiel 192.168.1.20.")}</p>;
  let url: URL;
  try {
    url = new URL(address);
  } catch {
    return null;
  }
  if (!admin) return <p className="muted">{tr("Bitte die Serververwaltung bitten, die Adresse freizugeben.")} <code>{url.origin}</code>{!noLoad && <><br />{tr("Danach hier auf „Modelle laden“.")}</>}</p>;
  const allow = (plaintext: boolean) => void approve(url.origin, plaintext).then(setRefused);
  return (
    <>
      {url.protocol === "http:"
        ? <PlaintextNote origin={url.origin} busy={busy} allow={() => allow(true)} />
        : <button type="button" className="secondary" disabled={busy} onClick={() => allow(false)}>
            {tr("Diese Anbieteradresse erlauben")}
          </button>}
      {refused && <p role="alert" className="error">{refused}</p>}
    </>
  );
}
