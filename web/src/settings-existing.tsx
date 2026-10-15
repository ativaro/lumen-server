import { Invitation } from "./invitation";
import { useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export function AccountInvitations({ action }: { action: Action }) {
  const [invite, setInvite] = useState("");
  return <section className="panel form-panel">
    <h2>{tr("Menschen einladen")}</h2>
    <p>{tr("Jede Person erhält ein eigenes Konto. Einladungen gelten 48 Stunden und können einmal verwendet werden.")}</p>
    <button className="secondary" onClick={() => action(async () => {
      const invitation = await api<{ token: string }>("/people/invitations", {});
      setInvite(invitation.token);
    })}><KeyRound size={16} />{tr("Einladung erstellen")}</button>
    {invite && <Invitation key={invite} token={invite} action={action} />}
  </section>;
}

export function AccountSecurity({ action }: { action: Action }) {
  const [state, setState] = useState<any>(null),
    [secret, setSecret] = useState(""),
    [codes, setCodes] = useState<string[]>([]);
  useEffect(() => {
    action(async () => setState(await api("/security")));
  }, []);
  return (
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
                setState(await api("/security"));
              } else {
                const response = await api("/security/totp/start", data);
                setSecret(response.secret);
              }
            });
          }}
        >
          <label>
            {tr("Aktuelles Passwort")}
            <input
              name="password"
              type="password"
              required
              autoComplete="current-password"
            />
          </label>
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
          <button className="secondary">
            {secret ? tr("Aktivieren") : tr("Zweiten Faktor einrichten")}
          </button>
        </form>
      )}
      {codes.length > 0 && (
        <div className="secret-once">
          <strong>
            {tr(
              "Jetzt separat speichern – diese Codes werden nur einmal angezeigt.",
            )}
          </strong>
          <code>{codes.join("\n")}</code>
          <button
            className="secondary"
            onClick={() =>
              action(() => navigator.clipboard.writeText(codes.join("\n")))
            }
          >
            {tr("Codes kopieren")}
          </button>
          <button className="text-button" onClick={() => setCodes([])}>
            {tr("Sicher verwahrt")}
          </button>
        </div>
      )}
    </section>
  );
}
