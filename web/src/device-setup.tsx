// Without an own domain Lumen issues its certificate itself, and the browser warns. The server then offers the public
// root of that authority (deploy/Caddyfile), and this page says how each system takes it. With a public certificate
// there is nothing at that address: neither the link nor the page appears.
import { desktopRequirements } from "./desktop-requirements";
import { useEffect, useState } from "react";
import { serverConfigured } from "./api";
import { Download } from "lucide-react";
import { LanguageSwitch, tr, useLanguage } from "./i18n";
import { Loading } from "./loading";
import { LumenHalo } from "./lumen-halo";
import "./installation-setup.css";
import "./device-setup.css";

const certificate = "/lumen-server-ca.crt";

/** The certificate as text; "" where Lumen did not issue it itself, undefined while asking. */
export function useOwnCertificate() {
  const [pem, setPem] = useState<string>();
  useEffect(() => {
    void fetch(certificate, { cache: "no-store" })
      .then(answer => answer.ok ? answer.text() : "")
      // A server without this address answers with the web page.
      .then(text => setPem(text.startsWith("-----BEGIN CERTIFICATE-----") ? text : ""), () => setPem(""));
  }, []);
  return pem;
}

/** For the setup and the sign-in. A new tab, so that a half-filled form stays where it is. */
export function DeviceSetupLink() {
  return useOwnCertificate() ? <p className="device-setup-hint">{tr("Warnt dein Browser vor dieser Seite?")}{" "}
    <a href="/geraet-einrichten" target="_blank" rel="noopener">{tr("Dieses Gerät einrichten")}</a></p> : null;
}

/** The certificate itself as Base64 (DER), without the PEM frame. */
export const certificateBase64 = (pem: string) => pem.split("-----")[2].replace(/\s/g, "");

/** SHA-256 of the certificate itself, written as the installer and the systems show it. */
async function fingerprintOf(pem: string) {
  const bytes = Uint8Array.from(atob(certificateBase64(pem)), c => c.charCodeAt(0));
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), b => b.toString(16).padStart(2, "0")).join(":").toUpperCase();
}

function ownSystem() {
  const agent = navigator.userAgent;
  // An iPad calls itself a Mac, but has a touch screen.
  if (/iPhone|iPad|iPod/.test(agent) || (/Macintosh/.test(agent) && navigator.maxTouchPoints > 1)) return "ios";
  if (/Android/.test(agent)) return "android";
  if (/Windows/.test(agent)) return "windows";
  if (/Macintosh/.test(agent)) return "mac";
  if (/Linux|CrOS/.test(agent)) return "linux";
  return "";
}

function guides(): { id: string; name: string; steps: string[] }[] {
  return [
    { id: "windows", name: "Windows", steps: [
      tr("Öffne die heruntergeladene Datei „lumen-server-ca.crt“ und klicke auf „Zertifikat installieren“."),
      tr("Wähle „Aktueller Benutzer“ und klicke auf „Weiter“."),
      tr("Wähle „Alle Zertifikate in folgendem Speicher speichern“, klicke auf „Durchsuchen“ und wähle „Vertrauenswürdige Stammzertifizierungsstellen“."),
      tr("Klicke auf „Weiter“ und „Fertig stellen“ und bestätige die Sicherheitswarnung mit „Ja“."),
    ] },
    { id: "mac", name: "macOS", steps: [
      tr("Öffne die heruntergeladene Datei „lumen-server-ca.crt“. Fragt der Mac nach einem Schlüsselbund, wähle „Anmeldung“."),
      tr("Öffne die App „Schlüsselbundverwaltung“ und doppelklicke auf das Zertifikat „Caddy Local Authority“."),
      tr("Klappe „Vertrauen“ auf und wähle bei „Bei Verwendung dieses Zertifikats“ den Eintrag „Immer vertrauen“."),
      tr("Schließe das Fenster und bestätige mit deinem Mac-Passwort."),
    ] },
    { id: "linux", name: "Linux", steps: [
      tr("Chrome oder Chromium: Öffne die Einstellungen, suche nach „Zertifikate“ und importiere die Datei „lumen-server-ca.crt“ bei den vertrauenswürdigen Zertifikaten."),
      tr("Firefox: Öffne die Einstellungen, suche nach „Zertifikate“, klicke auf „Zertifikate anzeigen“ und importiere die Datei unter „Zertifizierungsstellen“. Setze den Haken, um damit Websites zu identifizieren."),
      desktopRequirements(),
      tr("Lumen Desktop braucht das nicht: Er bekommt das Zertifikat mit dem Verbindungslink."),
    ] },
    { id: "android", name: "Android", steps: [
      tr("Tippe oben auf „Zertifikat herunterladen“."),
      tr("Öffne die Einstellungen des Geräts und suche nach „CA-Zertifikat“."),
      tr("Tippe auf „CA-Zertifikat“ und „Trotzdem installieren“, bestätige mit deiner Bildschirmsperre und wähle die Datei „lumen-server-ca.crt“."),
    ] },
    { id: "ios", name: tr("iPhone und iPad"), steps: [
      tr("Öffne diese Seite in Safari, tippe auf „Zertifikat herunterladen“ und dann auf „Zulassen“."),
      tr("Öffne die Einstellungen, tippe oben auf „Profil geladen“ und dann auf „Installieren“."),
      tr("Öffne in den Einstellungen „Allgemein“ → „Info“ → „Zertifikatsvertrauenseinstellungen“ und schalte „Caddy Local Authority“ ein."),
    ] },
  ];
}

export function DeviceSetup() {
  useLanguage();
  const pem = useOwnCertificate();
  const [fingerprint, setFingerprint] = useState("");
  const [own] = useState(ownSystem);
  const [first, setFirst] = useState(false);
  useEffect(() => {
    void serverConfigured().then(configured => setFirst(!configured), () => setFirst(false));
  }, []);
  useEffect(() => {
    if (pem === "") location.replace("/"); // nothing to set up here
    else if (pem) void fingerprintOf(pem).then(setFingerprint);
  }, [pem]);
  if (!pem) return <Loading />;
  return <main className="panorama installation-setup device-setup">
    <header><a className="installation-brand" href="/"><LumenHalo size={36} /><span>Lumen Server</span></a><LanguageSwitch /></header>
    <div className="device-setup-body">
      <h1>{tr("Dieses Gerät einrichten")}</h1>
      <p>{tr("Dein Lumen Server hat sein Zertifikat selbst ausgestellt, deshalb warnt der Browser. Trage das Zertifikat einmal auf diesem Gerät ein, dann ist die Warnung weg.")}</p>
      <h2>{tr("1. Zertifikat herunterladen")}</h2>
      <a className="primary" href={certificate}><Download size={18} />{tr("Zertifikat herunterladen")}</a>
      <p>{tr("Sein Fingerabdruck (SHA-256) ist derselbe, den die Installation auf dem Server anzeigt:")}</p>
      <code>{fingerprint}</code>
      <h2>{tr("2. Zertifikat eintragen")}</h2>
      {guides().map(guide => <details key={guide.id} open={guide.id === own}>
        <summary>{guide.name}</summary>
        <ol>{guide.steps.map(step => <li key={step}>{step}</li>)}</ol>
      </details>)}
      <h2>{tr("3. Browser neu starten")}</h2>
      <p>{tr("Schließe den Browser ganz und öffne Lumen wieder. Auf jedem weiteren Gerät machst du dasselbe.")}</p>
      {first && <>
        <p>{tr("Willst du eine Sicherung zurückholen, dann lege kein Konto an, sondern hebe den Einrichtungslink aus der Installation auf.")}</p>
        <p>{tr("Willst du nichts zurückholen und hast noch kein Konto? Dann lege es zuerst an, im Tab davor. Sonst brauchst du nach dem Neustart wieder den Einrichtungslink aus der Installation.")}</p>
      </>}
    </div>
  </main>;
}
