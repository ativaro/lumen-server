import { Invitation } from "./invitation";
import { useEffect, useState, type FormEvent } from "react";
import { KeyRound, Video } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export function AccountInvitations({ action }: { action: Action }) {
  const [invite, setInvite] = useState<{token: string; main_address?: string}>();
  return <section className="panel form-panel">
    <h2>{tr("Menschen einladen")}</h2>
    <p>{tr("Jede Person erhält ein eigenes Konto. Einladungen gelten 48 Stunden und können einmal verwendet werden.")}</p>
    <button className="secondary" onClick={() => action(async () => {
      setInvite(await api("/people/invitations", {}));
    })}><KeyRound size={16} />{tr("Einladung erstellen")}</button>
    {invite && <Invitation key={invite.token} token={invite.token} address={invite.main_address} action={action} />}
  </section>;
}

/** „Ton und Bild prüfen“: whether both get from this browser into a meeting of this server, and if not what to do.
 *  LiveKit's library loads on the click. */
export function MeetingCheck() {
  // Undefined: not asked. Empty: they come through.
  const [busy, setBusy] = useState(false), [found, setFound] = useState<string>();
  async function check() {
    setBusy(true); setFound(undefined);
    try {
      const access = await api<{ url: string; token: string; ports: [number, number] | null }>("/meetings/check", {});
      setFound(await (await import("./meeting")).reach(access));
    } catch (e) { setFound((e as Error).message); }
    finally { setBusy(false); }
  }
  return <section className="panel form-panel">
    <h2>{tr("Besprechungen")}</h2>
    <p>{tr("Prüft, ob Ton und Bild aus diesem Browser durchkommen. Mikrofon und Kamera braucht es dafür nicht.")}</p>
    <button className="secondary" disabled={busy} onClick={() => void check()}><Video size={16} aria-hidden="true" />{tr("Ton und Bild prüfen")}</button>
    <p className={found ? "error" : ""} role="status">{busy ? tr("Wird geprüft …") : found === "" ? tr("Ton und Bild kommen durch.") : found}</p>
  </section>;
}

function Codes({ codes, action, done }: { codes: string[]; action: Action; done: () => void }) {
  if (!codes.length) return null;
  return <div className="secret-once">
    <strong>{tr(codes.length > 1 ? "Jetzt separat speichern – diese Codes werden nur einmal angezeigt." : "Jetzt separat speichern – der Code wird nur einmal angezeigt.")}</strong>
    <code>{codes.join("\n")}</code>
    <button className="secondary" onClick={() => action(() => navigator.clipboard.writeText(codes.join("\n")))}>{tr(codes.length > 1 ? "Codes kopieren" : "Code kopieren")}</button>
    <button className="text-button" onClick={done}>{tr("Sicher verwahrt")}</button>
  </div>;
}

type SignIn = { at: string; event: string; accepted: boolean; by?: string };
/** One line of the sign-in protocol. */
function signInLine({ event, accepted, by }: SignIn) {
  if (event === "password_link") return tr("Link für ein neues Passwort, erstellt von {0}").replace("{0}", () => by ?? "");
  if (event === "activate") return tr(accepted ? "Zweiten Faktor eingerichtet" : "Zweiten Faktor einrichten: Code abgelehnt");
  if (event === "recovery_code") return tr(accepted ? "Wiederherstellungscode angenommen" : "Wiederherstellungscode abgelehnt");
  if (event === "disable") return tr("Zweiten Faktor mit einem Wiederherstellungscode abgeschaltet");
  return tr(accepted ? "Zweiter Faktor: Code angenommen" : "Zweiter Faktor: Code abgelehnt");
}

export function AccountSecurity({ action }: { action: Action }) {
  const [state, setState] = useState<any>(null),
    [secret, setSecret] = useState(""),
    [codes, setCodes] = useState<string[]>([]),
    [made, setMade] = useState<string[]>([]),
    [changed, setChanged] = useState(false);
  const read = async () => setState(await api("/security"));
  useEffect(() => {
    action(read);
  }, []);
  // Once, when what stands above has its size: „Erste Schritte“ leads to the recovery code, not to the top of the page.
  useEffect(() => {
    if (state && location.hash === "#recovery-code") document.getElementById("recovery-code")?.scrollIntoView();
  }, [!!state]);
  /** Sends the form's fields; the form is emptied once the server has taken them. */
  const send = (then: (data: Record<string, FormDataEntryValue>) => Promise<unknown>) => (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget, data = Object.fromEntries(new FormData(form));
    void action(async () => { await then(data); form.reset(); });
  };
  const current = <label>
    {tr("Aktuelles Passwort")}
    <input name="password" type="password" required autoComplete="current-password" />
  </label>;
  return (
    <>
      <section className="panel form-panel">
        <h2>{tr("Passwort")}</h2>
        <p>{tr("Beim Ändern werden andere Browser und iPhones abgemeldet und alle Wiederherstellungscodes ungültig; verbundene Rechner, zweiter Faktor und dein Tresor mit seiner eigenen Passphrase bleiben.")}</p>
        <form className="form-grid" onChange={() => setChanged(false)} onSubmit={send(async data => {
          setChanged(false);
          await api("/security/password", data);
          // The codes are gone with the old password: show none of them and count again.
          setMade([]);
          setCodes([]);
          setChanged(true);
          await read();
        })}>
          {current}
          <label>
            {tr("Neues Passwort")}
            <input name="new_password" type="password" required minLength={14} maxLength={512} autoComplete="new-password" />
            <small>{tr("Mindestens 14 Zeichen. Ein längerer Satz funktioniert gut.")}</small>
          </label>
          <button className="secondary full">{tr("Passwort ändern")}</button>
          {changed && <p className="full" role="status">{tr("Passwort geändert. Erzeuge jetzt unten einen neuen Wiederherstellungscode.")}</p>}
        </form>
      </section>
      <section className="panel form-panel" id="recovery-code">
        <h2>{tr("Wiederherstellungscode")}</h2>
        <p>
          {tr("Vergisst du dein Passwort, legst du mit einem solchen Code auf der Anmeldeseite ein neues fest.")}{" "}
          {state && (state.codes ? tr("Gültige Codes: {0}.").replace("{0}", () => String(state.codes)) : tr("Du hast noch keinen."))}
        </p>
        <form className="form-grid" onSubmit={send(async data => {
          const next = (await api("/security/recovery-codes", data)).recovery_codes;
          // A code that stood in for the second factor is used up: the list still on screen loses it (typed as the
          // server reads it).
          const used = String(data.code ?? "").trim().toUpperCase();
          setCodes(old => old.filter(code => code !== used));
          setMade(next);
          await read();
        })}>
          {current}
          {state?.two_factor && <label>
            {tr("Code aus deiner App")}
            <input name="code" required autoComplete="one-time-code" placeholder={tr("Code oder Wiederherstellungscode")} />
          </label>}
          <button className="secondary full">{tr("Code erstellen")}</button>
        </form>
        <Codes codes={made} action={action} done={() => setMade([])} />
      </section>
      <section className="panel form-panel">
        <h2>{tr("Anmeldung schützen")}</h2>
        <p>
          {state?.two_factor
            ? tr(
                "Zweiter Faktor ist aktiv. Bewahre deine Wiederherstellungscodes separat auf.",
              )
            : tr(
                "Verbinde eine Authenticator-App mit deinem Konto. Du erhältst einmalige Wiederherstellungscodes.",
              )}
        </p>
        {!state?.two_factor && (
          <form
            className="form-grid"
            onSubmit={(e) => {
              e.preventDefault();
              const data = Object.fromEntries(new FormData(e.currentTarget));
              action(async () => {
                if (secret) {
                  const response = await api("/security/totp/activate", data);
                  setCodes(response.recovery_codes);
                  setSecret("");
                  await read();
                } else {
                  const response = await api("/security/totp/start", data);
                  setSecret(response.secret);
                }
              });
            }}
          >
            {current}
            {secret && (
              <>
                <div className="secret-once full">
                  <strong>
                    {tr(
                      "In deiner Authenticator-App als zeitbasierten Schlüssel hinzufügen:",
                    )}
                  </strong>
                  <code>{secret}</code>
                </div>
                <label>
                  {tr("Code aus deiner App")}
                  <input
                    name="code"
                    required
                    pattern="[0-9]{6}"
                    autoComplete="one-time-code"
                  />
                </label>
              </>
            )}
            <button className="secondary full">
              {secret ? tr("Aktivieren") : tr("Zweiten Faktor einrichten")}
            </button>
          </form>
        )}
        <Codes codes={codes} action={action} done={() => setCodes([])} />
      </section>
      {state?.log?.length > 0 && <section className="panel form-panel">
        <h2>{tr("Protokoll deiner Anmeldung")}</h2>
        <ul className="sign-log">
          {state.log.map((entry: SignIn, index: number) => <li key={index}>
            <span>{signInLine(entry)}</span>
            <time dateTime={entry.at}>{new Date(entry.at).toLocaleString(locale())}</time>
          </li>)}
        </ul>
      </section>}
    </>
  );
}
