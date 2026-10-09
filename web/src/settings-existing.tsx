import { useEffect, useState } from "react";
import { Plus, KeyRound, Copy } from "lucide-react";
import { api, type Profile, type Space } from "./api";
import { tr } from "./i18n";
import { PageTitle } from "./ui";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export function WorkspaceSettings({
  profile,
  space,
  reload,
  action,
  spacesOnly,
}: {
  profile: Profile;
  space: Space;
  reload: () => Promise<void>;
  action: Action;
  spacesOnly: boolean;
}) {
  const [invite, setInvite] = useState(""),
    [members, setMembers] = useState<any[]>([]);
  useEffect(() => {
    action(async () => {
      setMembers(await api("/workspaces/" + space.id + "/members"));
    });
  }, [space.id, spacesOnly]);
  return (
    <>
      {spacesOnly && (
        <PageTitle
          eyebrow={tr("GEMEINSAM WEITERDENKEN")}
          title={tr("Arbeitsräume")}
        />
      )}
      <section className="panel form-panel">
        <h2>{space.title}</h2>
        <p>
          {space.private
            ? tr(
                "Dein privater Bereich ist ausschließlich für dich. Für Zusammenarbeit kannst du einen weiteren Arbeitsraum anlegen.",
              )
            : tr(
                "Du bestimmst, wer in diesem Arbeitsraum lesen und mitarbeiten darf.",
              )}
        </p>
        {members.map((m) => (
          <div className="list-row" key={m.id}>
            <span className="avatar">{m.name.slice(0, 1)}</span>
            <span>
              <strong>{m.name}</strong>
              <small>{m.email}</small>
            </span>
            <span className="muted">{m.role}</span>
          </div>
        ))}
        {!space.private && space.role === "manager" && (
          <form
            className="inline-form"
            onSubmit={(e) => {
              e.preventDefault();
              const data = Object.fromEntries(new FormData(e.currentTarget));
              action(async () => {
                await api("/workspaces/" + space.id + "/members", data);
                setMembers(await api("/workspaces/" + space.id + "/members"));
              });
            }}
          >
            <input
              name="email"
              type="email"
              required
              placeholder={tr("E-Mail eines bestehenden Kontos")}
              aria-label={tr("Mitglied E-Mail")}
            />
            <select name="role" aria-label={tr("Berechtigung")}>
              <option value="reader">{tr("Lesen")}</option>
              <option value="editor">{tr("Bearbeiten")}</option>
              <option value="manager">{tr("Verwalten")}</option>
            </select>
            <button className="secondary">{tr("Hinzufügen")}</button>
          </form>
        )}
      </section>
      <section className="panel form-panel">
        <h2>{tr("Neuer Arbeitsraum")}</h2>
        <form
          className="inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            const f = e.currentTarget;
            const data = Object.fromEntries(new FormData(f));
            action(async () => {
              await api("/workspaces", data);
              await reload();
              f.reset();
            });
          }}
        >
          <input
            name="title"
            required
            maxLength={80}
            placeholder={tr("Zum Beispiel: Familie")}
            aria-label={tr("Name des Arbeitsraums")}
          />
          <button className="secondary">
            <Plus size={16} />
            {tr("Anlegen")}
          </button>
        </form>
      </section>
      {profile.user.admin && !spacesOnly && (
        <section className="panel form-panel">
          <h2>{tr("Menschen einladen")}</h2>
          <p>
            {tr(
              "Jede Person erhält ihren eigenen privaten Bereich. Einladungen gelten 48 Stunden und können einmal verwendet werden.",
            )}
          </p>
          <button
            className="secondary"
            onClick={() =>
              action(async () => {
                const i = await api("/people/invitations", {});
                setInvite(i.token);
              })
            }
          >
            <KeyRound size={16} />
            {tr("Einladung erstellen")}
          </button>
          {invite && (
            <div className="secret-once">
              <code>{invite}</code>
              <button
                className="secondary"
                onClick={() =>
                  action(() => navigator.clipboard.writeText(invite))
                }
              >
                <Copy size={16} />
                {tr("Kopieren")}
              </button>
            </div>
          )}
        </section>
      )}
    </>
  );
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
