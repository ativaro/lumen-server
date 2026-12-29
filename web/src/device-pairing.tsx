import { desktopRequirements } from "./desktop-requirements";
import { certificateBase64, useOwnCertificate } from "./device-setup";
import { useEffect, useRef, useState } from "react";
import { Check, Link, Monitor, Plus, ShieldCheck, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { DeviceRights, deviceRights } from "./device-rights";
import { dataAreas } from "./device-data";
type Pairing = { id: string; url: string; state: string; device_id?: string };
// The data areas start unchosen, but for what Chat & Meet needs: "chat" is the app itself, as the desktop asks for it,
// without "notifications" the computer reports no chat message, and without "tasks" it may not ask @Lumen.
const initialRights = Object.keys(deviceRights).filter(key => ["chat", "notifications", "tasks"].includes(key) || !(key in dataAreas));

export function DevicePairing({
  onClose,
  onConnected,
  device,
}: {
  onClose: () => void;
  onConnected: (id?: string) => Promise<void>;
  device?: { id: string; name: string; capabilities: string[] };
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  // Where this address offers the root of the server's own authority, the link carries it to Lumen Desktop.
  const certificate = useOwnCertificate();
  const [rights, setRights] = useState(device?.capabilities ?? initialRights),
    [pairing, setPairing] = useState<Pairing | null>(null),
    [pairBusy, setPairBusy] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  useEffect(() => {
    if (pairing?.state !== "pending") return;
    let live = true;
    const timer = setInterval(
      () =>
        api<{ state: string; device_id?: string }>(
          "/device-pairings/" + pairing.id,
        )
          .then(async (r) => {
            if (!live || r.state === "pending") return;
            setPairing((p) => (p ? { ...p, ...r } : p));
            if (r.state === "connected") await onConnected(r.device_id);
          })
          .catch((e) => {
            if (live) setError(e.message);
          }),
      1500,
    );
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [pairing?.id, pairing?.state, onConnected]);
  async function closePair() {
    if (pairBusy) return;
    if (pairing?.state === "pending") {
      setPairBusy(true);
      try {
        await api("/device-pairings/" + pairing.id, undefined, "DELETE");
        setPairing(null);
      } catch (e: any) {
        setError(e.message);
        return;
      } finally {
        setPairBusy(false);
      }
    }
    onClose();
  }
  return (
    <dialog
      ref={dialog}
      className="dw-dialog"
      onCancel={(e) => {
        e.preventDefault();
        void closePair();
      }}
    >
      <div className="dw-dialog-heading">
        <h2>{tr(device ? "Verbindung wiederherstellen" : "Gerät hinzufügen")}</h2>
        <button
          aria-label={tr("Schließen")}
          disabled={pairBusy}
          onClick={() => closePair()}
        >
          <X size={22} />
        </button>
      </div>
      <p className="muted">{desktopRequirements()}{" "}
        <a href="https://github.com/ativaro/lumen" target="_blank" rel="noopener noreferrer">{tr("Lumen Desktop und Installationsanleitung auf GitHub")}</a>
      </p>
      <p className="muted">
        {tr(
          "Verbinde deinen Desktop und bestätige Server, Konto und Fähigkeiten einmal in Lumen.",
        )}
      </p>
      <p className="muted">
        {tr(
          "Mit dieser Verbindung behandelt Lumen 30 Tage lang wie im Browser, was du dort im Gespräch tippst. Danach bestätigst du das Gerät unter Geräte mit einem Klick neu. Deine Erlaubnis zu einem Vorschlag, zum Versand einer Mail oder zu einer Kalenderänderung gilt nur mit dem Schlüssel dieser Verbindung. Programme auf dem Rechner, die nur den Gerätezugang haben, erlauben das nicht für dich, schreiben aber weiter mit den Fähigkeiten, die du dem Gerät gibst.",
        )}
      </p>
      {device && <p className="dw-access-hint">{device.name} · {device.id.slice(0, 8)}<br/>{tr("Der bisherige Eintrag, seine Zuordnungen und Sicherungen bleiben erhalten. Erst nach der Bestätigung am Desktop wird der alte Zugang ersetzt.")}</p>}
      {!pairing ||
      (pairing.state !== "pending" && pairing.state !== "connected") ? (
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            setPairBusy(true);
            setError("");
            const name = String(new FormData(e.currentTarget).get("name"));
            try {
              const r = await api("/device-pairings", {
                name,
                capabilities: rights,
                protocol: 1,
                target_device_id: device?.id,
              });
              setPairing({
                id: r.id,
                url:
                  "lumen-server://pair?" +
                  new URLSearchParams({
                    server: location.origin,
                    id: r.id,
                    code: r.code,
                    ...(certificate ? { ca: certificateBase64(certificate) } : {}),
                  }),
                state: "pending",
              });
            } catch (e: any) {
              setError(e.message);
            } finally {
              setPairBusy(false);
            }
          }}
        >
          {pairing && (
            <p role="status">
              {tr(
                pairing.state === "expired"
                  ? "Die Anfrage ist abgelaufen."
                  : "Anfrage abgelehnt.",
              )}
            </p>
          )}
          <label>
            {tr("Gerätename")}
            <input
              name="name"
              required
              maxLength={90}
              defaultValue={device?.name ?? tr("Mein Desktop")}
            />
          </label>
          <div className="dw-pair-trust">
            <ShieldCheck />
            <div>
              <strong>{tr("Einmal bestätigen, verbunden bleiben")}</strong>
              <p>
                {tr(
                  "Wähle ausdrücklich die gewünschten Datenbereiche. Später kannst du sie unter Einstellungen → Verbindungen und Geräte → Geräte → Serverdaten ändern. Die Verbindung aktiviert keinen lokalen Datenabgleich; diesen richtest du am Desktop unter Einstellungen → Verbindungen und Geräte → Lokaler Datenabgleich ein.",
                )}
              </p>
            </div>
          </div>
          <details open>
            <summary>{tr("Verbundene Funktionen auswählen")}</summary>
            <DeviceRights
              selected={rights}
              onChange={setRights}
              disabled={pairBusy}
            />
          </details>
          <button className="primary" disabled={pairBusy || certificate === undefined}>
            <Plus size={17} />
            {tr("Verbindungsanfrage erstellen")}
          </button>
        </form>
      ) : pairing.state === "connected" ? (
        <div className="dw-paired" role="status">
          <Check size={36} />
          <h3>{tr("Dein Desktop ist verbunden.")}</h3>
          <p>{tr("Lumen bleibt im Hintergrund verbunden.")}</p>
          <button className="primary" onClick={() => onClose()}>
            {tr("Gerät ansehen")}
          </button>
        </div>
      ) : (
        <div className="dw-pair-ready">
          <span className="eyebrow">{tr("BESTÄTIGUNG AM DESKTOP")}</span>
          <h3>{tr("Jetzt Lumen auf deinem Desktop öffnen.")}</h3>
          <p>
            {tr(
              "Auf diesem Gerät öffnet der Button die Verbindungsanfrage. Für einen anderen Desktop kannst du den Verbindungslink kopieren und dort im Browser öffnen.",
            )}
          </p>
          <a className="primary" href={pairing.url}>
            <Monitor size={17} />
            {tr("In Lumen Desktop öffnen")}
          </a>
          <button
            className="secondary"
            onClick={() =>
              navigator.clipboard
                .writeText(pairing.url)
                .then(() =>
                  setError(tr("Verbindungslink kopiert. Fünf Minuten gültig.")),
                )
                .catch(() =>
                  setError(
                    tr(
                      "Kopieren nicht möglich. Den Link über das Kontextmenü kopieren.",
                    ),
                  ),
                )
            }
          >
            <Link size={16} />
            {tr("Verbindungslink kopieren")}
          </button>
          {certificate && <p className="dw-access-hint">{tr("Braucht Lumen Desktop 1.2.0-280 oder neuer.")}</p>}
          <p className="dw-access-hint">
            {tr(
              "Der Link gilt fünf Minuten. Die dauerhafte Verbindung entsteht erst nach deiner Bestätigung am Desktop.",
            )}
          </p>
          <button
            className="dw-text"
            disabled={pairBusy}
            onClick={() => closePair()}
          >
            {tr("Anfrage abbrechen")}
          </button>
        </div>
      )}
      {error && <p role="status">{error}</p>}
    </dialog>
  );
}
