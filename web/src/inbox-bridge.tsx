import { useEffect, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  CalendarDays,
  CheckCircle2,
  Mail,
  Server,
  ShieldCheck,
} from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";
import "./inbox-bridge.css";

export type BridgeOptions = { provider: "proton"; profile: string; senders: string[]; default: string };
type Profile = { id: string; address: string; senders: string[]; mail_login: string; dav_login: string };
type Props = {
  accounts: InboxAccount[];
  account?: InboxAccount;
  close: () => void;
  connected: (notice?: string) => Promise<void>;
  onOffline?: () => void;
  canCreate: boolean;
};

export async function syncPair(id: string, initial=false) {
  const [cal, dav] = await Promise.allSettled([
    initial ? Promise.resolve() : api("/calendar/accounts/" + id + "/sync", {}),
    api("/inbox/accounts/" + id + "/address-book", {}),
  ]);
  if (cal.status === "rejected" || dav.status === "rejected")
    return (
      tr("Konto gespeichert.") +
      " · " +
      [cal.status === "rejected" && tr("Kalender"), dav.status === "rejected" && tr("Kontakte")]
        .filter(Boolean)
        .join(", ") +
      " · " +
      tr("Unter Konten erneut abgleichen.")
    );
  return initial ? "" : tr("Kalender abgeglichen.");
}

export function BridgeSetup({ accounts, account, close, connected, canCreate, onOffline }: Props) {
  const previous = account?.preferences.bridge;
  const [id] = useState(() => account?.id || crypto.randomUUID());
  const [profiles, setProfiles] = useState<Profile[]>(),
    [key, setKey] = useState(""),
    [reload, setReload] = useState(0);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [step, setStep] = useState(0);
  const [open, setOpen] = useState<"mail" | "dav" | null>(null);
  const [checked, setChecked] = useState({ mail: false, dav: false });
  const [enabled, setEnabled] = useState<string[]>([]),
    [primary, setPrimary] = useState("");
  const [experimental, setExperimental] = useState(false),
    [consent, setConsent] = useState(false),
    [offline, setOffline] = useState(false);
  const profile = profiles?.find((p) => p.id === key);

  function choose(p?: Profile) {
    setKey(p?.id || "");
    setExperimental(false);
    setConsent(false);
    setOpen(null);
    setStep(0);
    setChecked({ mail: false, dav: false });
    const choices = p?.senders.filter((s) => !previous || previous.senders.includes(s)) || [];
    setEnabled(choices);
    setPrimary(previous ? (choices.includes(previous.default) ? previous.default : "") : p?.address || "");
  }
  useEffect(() => {
    const abort = new AbortController();
    setProfiles(undefined);
    setError("");
    api<Profile[]>("/inbox/bridges", undefined, undefined, abort.signal)
      .then((rows) => {
        if (abort.signal.aborted) return;
        const allowed = rows.filter((p) =>
          previous ? p.id === previous.profile : !accounts.some((a) => a.preferences?.bridge?.profile === p.id),
        );
        setProfiles(allowed);
        choose(allowed[0]);
      })
      .catch((e) => {
        if (!abort.signal.aborted) {
          setError(e.message);
          setProfiles([]);
        }
      });
    return () => abort.abort();
  }, [reload, account?.id]);
  const [preparing, setPreparing] = useState(false);
  useEffect(() => {
    if (!preparing || previous || !canCreate || profile) return;
    const request = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function prepare() {
      try {
        const p = await api<Profile | { provisioning: true }>("/inbox/bridges/prepare", {}, undefined, request.signal);
        if (request.signal.aborted) return;
        if ("provisioning" in p) {
          timer = setTimeout(prepare, 5000);
          return;
        }
        setPreparing(false);
        if (accounts.some((a) => a.preferences?.bridge?.profile === p.id)) {
          setError(tr("Dieses Konto ist bereits verbunden. Bitte unter Konten verwalten."));
          return;
        }
        setProfiles([p]);
        choose(p);
      } catch (e) {
        if (!request.signal.aborted) {
          setPreparing(false);
          setError((e as Error).message);
        }
      }
    }
    void prepare();
    return () => {
      clearTimeout(timer);
      request.abort();
    };
  }, [preparing, previous, canCreate, profile, accounts]);
  async function verify(action: "mail" | "dav" | "save") {
    if (!profile || busy || !canCreate) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ profile: Profile }>("/inbox/bridges", {
        id,
        profile: key,
        revision: account?.revision || 0,
        action,
        ...(action !== "mail" ? { experimental } : {}),
        ...(action === "save" ? { consent, senders: enabled, default: primary } : {}),
      });
      if (action !== "save") {
        if (action === "mail") {
          setProfiles([result.profile]);
          choose(result.profile);
        }
        setChecked((c) => ({ ...c, [action]: true }));
        setOpen(null);
        return;
      }
      await connected(await syncPair(id,true));
      if (offline) onOffline?.();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function link(kind: "mail" | "dav") {
    if (!profile) return;
    const isMail = kind === "mail",
      done = checked[kind];
    const title = isMail ? tr("Mail verbinden") : tr("Abgleich einrichten");
    const icon = isMail ? <Mail size={18} /> : <CalendarDays size={18} />;
    return (
      <section className="li-bridge-line">
        <div className="lb-row">
          {icon}
          <div>
            <strong>{isMail ? "Proton Mail" : tr("Kalender und Kontakte")}</strong>
            {!isMail && <small>{tr("Experimentell")}</small>}
            <p>
              {isMail
                ? tr("Empfangen und senden über Proton Mail Bridge.")
                : tr(
                    "Termine und Kontakte in beiden Apps bearbeiten. Carbonate nutzt dafür eine private Proton-Schnittstelle.",
                  )}
            </p>
          </div>
          <button
            className={isMail && !done ? "primary" : "secondary"}
            disabled={!isMail && !checked.mail}
            aria-expanded={open === kind}
            onClick={() => {
              setError("");
              setOpen(open === kind ? null : kind);
              if (open !== kind) {
                setChecked((c) => (isMail ? { mail: false, dav: false } : { ...c, dav: false }));
              }
            }}
          >
            {done ? <CheckCircle2 size={16} /> : <ArrowUpRight size={16} />}
            {done ? tr("Geprüft") : title}
          </button>
        </div>
        {open === kind && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void verify(kind);
            }}
          >
            {!isMail && (
              <label className="check">
                <input
                  type="checkbox"
                  checked={experimental}
                  onChange={(e) => {
                    setExperimental(e.target.checked);
                    setChecked((c) => ({ ...c, dav: false }));
                  }}
                />
                {tr(
                  "Ich möchte den experimentellen Abgleich mit Carbonate verwenden. Änderungen wirken in beiden Apps.",
                )}
              </label>
            )}
            {(isMail || experimental) && (
              <>
                <p>
                  {tr(
                    "Melde dich im neuen Fenster an. Kehre dann hierher zurück und prüfe die Verbindung. Inbox übernimmt den Zugang automatisch.",
                  )}
                </p>
                <a
                  href={isMail ? profile.mail_login : profile.dav_login}
                  target="_blank"
                  rel="noopener noreferrer"
                  referrerPolicy="no-referrer"
                >
                  {isMail ? tr("Proton Mail Bridge öffnen") : tr("Carbonate öffnen")} ↗
                </a>
                <button type="submit" className="primary">
                  {tr("Verbindung prüfen")}
                </button>
              </>
            )}
          </form>
        )}
      </section>
    );
  }
  return (
    <section className="li-bridge">
      <button className="lb-back" disabled={busy} onClick={close}>
        <ArrowLeft size={16} />
        {tr("Konten")}
      </button>
      <header className="lb-row">
        <span className="lb-icon">
          <Mail size={26} />
        </span>
        <div>
          <h2>{previous ? tr("Proton verwalten") : tr("Proton verbinden")}</h2>
          <p>{tr("Post, Kalender und Kontakte in Lumen Inbox")}</p>
        </div>
        {profile && (
          <span className="lb-ok">
            <CheckCircle2 size={17} />
            {tr("Serverprofil bereit")}
          </span>
        )}
      </header>
      <ol>
        {["Verbinden", "Absender", "Prüfen"].map((label, i) => (
          <li key={label} aria-current={step === i ? "step" : undefined}>
            <span>{i + 1}</span>
            {tr(label)}
          </li>
        ))}
      </ol>
      <div className="lb-columns">
        <fieldset disabled={busy || !canCreate} aria-busy={busy}>
          {profiles === undefined ? (
            <p role="status">{tr("Server wird geprüft …")}</p>
          ) : preparing && canCreate ? (
            <div role="status">
              <h3>{tr("Deine Verbindung wird eingerichtet")}</h3>
              <p>{tr("Lumen bereitet Mail, Kalender und Kontakte für dich vor. Du kannst diese Ansicht schließen und später unter Konten weitermachen.")}</p>
            </div>
          ) : !profile ? (
            <>
              <h3>{previous ? tr("Verbindung zurzeit nicht verfügbar") : tr("Deine persönliche Verbindung")}</h3>
              <p>
                {previous ? tr("Prüfe die Verbindung später erneut.") : tr("Inbox richtet einen eigenen Bereich für dein bezahltes Proton-Konto auf diesem Server ein. Anschließend meldest du dich selbst bei Proton an.")}
              </p>
              {!previous && <button className="primary" onClick={() => { setError(""); setPreparing(true); }}>{tr("Verbindung einrichten")}<ArrowRight size={16} /></button>}
            </>
          ) : step === 0 ? (
            <>
              <h3>{tr("Dein Proton-Konto einrichten")}</h3>
              <p>
                {tr(
                  "Für den vollständigen Abgleich verbindest du zwei Dienste mit demselben Proton-Konto. Du brauchst einen bezahlten Mail-Tarif.",
                )}
              </p>
              {profile.address && <strong>{profile.address}</strong>}
              {link("mail")}
              {link("dav")}
            </>
          ) : step === 1 ? (
            <>
              <h3>{tr("Deine Absender")}</h3>
              <p>
                {tr(
                  "Wähle die Adressen für deinen gemeinsamen Eingang. Beim Antworten verwendet Inbox die passende Adresse. Ist sie unklar, wählst du selbst.",
                )}
              </p>
              {profile.senders.map((address) => (
                <label key={address} className="check">
                  <input
                    type="checkbox"
                    checked={enabled.includes(address)}
                    onChange={(e) => {
                      setEnabled(e.target.checked ? [...enabled, address] : enabled.filter((a) => a !== address));
                      if (primary === address) setPrimary("");
                    }}
                  />
                  {address}
                </label>
              ))}
              <label>
                {tr("Standard für neue Nachrichten")}
                <select value={primary} onChange={(e) => setPrimary(e.target.value)}>
                  <option value="">{tr("Absender auswählen")}</option>
                  {enabled.map((s) => (
                    <option key={s}>{s}</option>
                  ))}
                </select>
              </label>
            </>
          ) : (
            <>
              <h3>{tr("Verbindung prüfen")}</h3>
              <strong>{profile.address}</strong>
              <p>
                {tr("Gemeinsamer Eingang")} · {enabled.join(", ")}
              </p>
              <p>
                {tr("Standard für neue Nachrichten")} · {primary}
              </p>
              <p>
                {tr("Kalender und Kontakte")} · {tr("Beidseitig · Experimentell")}
              </p>
              {onOffline && (
                <label className="check">
                  <input type="checkbox" checked={offline} onChange={(e) => setOffline(e.target.checked)} />
                  {tr("Offlinekopie auf diesem Gerät anschließend einrichten")}
                </label>
              )}
              <label className="check">
                <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                {tr(
                  "Ich erlaube diesem Server, die Zugänge verschlüsselt zu speichern und entschlüsselte Inhalte für Inbox und die Suche zu verarbeiten.",
                )}
              </label>
            </>
          )}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          {busy && <p role="status">{tr("Verbindung wird geprüft …")}</p>}
          <footer>
            <button
              onClick={() => {
                setError("");
                if (step > 0) {
                  setStep(step - 1);
                  setConsent(false);
                } else setReload((r) => r + 1);
              }}
            >
              {step > 0 ? <ArrowLeft size={16} /> : <Server size={16} />}
              {step > 0 ? tr("Zurück") : tr("Server prüfen")}
            </button>
            {profile && (
              <button
                className="primary"
                disabled={
                  step === 0
                    ? !checked.mail || !checked.dav || !!open
                    : step === 1
                      ? !enabled.includes(primary)
                      : !consent
                }
                onClick={() => (step < 2 ? setStep(step + 1) : void verify("save"))}
              >
                {step === 2 ? tr("Verbindung speichern") : tr("Weiter")}
                <ArrowRight size={16} />
              </button>
            )}
          </footer>
        </fieldset>
        <aside>
          <strong className="lb-ok">
            <Server size={17} />
            {tr("Auch wenn dein PC aus ist")}
          </strong>
          <p>{tr("Dein Lumen Server hält die Verbindung. So ist dein Postfach auch unterwegs verfügbar.")}</p>
          <hr />
          <strong>
            <ShieldCheck size={17} />
            {tr("Wer kann was lesen?")}
          </strong>
          <p>
            {tr(
              "Der Server verarbeitet entschlüsselte Inhalte. Wer ihn administriert, könnte sie lesen. Für Mail meldest du dich in der Bridge an.",
            )}
          </p>
          <p>{tr("Für „Mit Lumen“, Regeln und Routinen gelten deine bestehenden Berechtigungen.")}</p>
          <details>
            <summary>{tr("Daten und Rechte ansehen")}</summary>
            <p>
              {tr(
                "Die Bridge entschlüsselt auf dem Server. Adressen und Telefonnummern dienen auch der Empfängersuche. Offlinekopien aktivierst du je Gerät und schützt sie mit einem eigenen Passwort.",
              )}
            </p>
          </details>
        </aside>
      </div>
    </section>
  );
}
