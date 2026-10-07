import { tr } from "./i18n";
import { StorageSettings, StorageUsage } from "./storage";
import { Services } from "./services";
import { useEffect, useState } from "react";
import { ProviderSetup } from "./provider-setup";
import { PersonaSettings } from "./persona";
import {
  Plus,
  X,
  Folder,
  Copy,
  Clock,
  Trash2,
  KeyRound,
} from "lucide-react";
import { api, states, Space, Profile } from "./api";
import { Empty, PageTitle } from "./ui";
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export { Documents } from "./knowledge";
export { Files } from "./files";
export { Devices } from "./devices";
export { Backups } from "./backups";
export function Routines({
  space,
  action,
  initialKind,
}: {
  space: Space;
  action: Action;
  initialKind?: string;
}) {
  const [preview, setPreview] = useState<string[]>([]);
  const [services, setServices] = useState<any[]>([]);
  const [editing, setEditing] = useState<any>(null),
    [notes, setNotes] = useState<any[]>([]),
    [history, setHistory] = useState<any>(null);
  const schedule = String(editing?.cron || "0 9 * * *").split(" ");
  const simple =
    /^\d+$/.test(schedule[0]) &&
    /^\d+$/.test(schedule[1]) &&
    schedule[2] === "*" &&
    schedule[3] === "*" &&
    ["*", "1-5", "1", "0"].includes(schedule[4]);
  const body = (form: HTMLFormElement) => {
    const data = Object.fromEntries(new FormData(form));
    const [hour, minute] = String(data.at).split(":").map(Number);
    return {
      ...data,
      workspace_id: space.id,
      source_ids: new FormData(form).getAll("source_ids"),
      service_ids: new FormData(form).getAll("service_ids"),
      ...(editing ? { revision: editing.revision } : {}),
      interval_minutes: Number(data.interval_minutes),
      quiet_start: Number(data.quiet_start),
      quiet_end: Number(data.quiet_end),
      cron: data.custom
        ? String(data.cron)
        : `${minute} ${hour} * * ${data.days}`,
    };
  };
  const [rows, setRows] = useState<any[]>([]);
  const load = async () =>
    setRows(await api("/routines?workspace=" + space.id));
  useEffect(() => {
    action(async () => {
      await load();
      setNotes(await api("/documents?workspace=" + space.id + "&ai_only=true"));
      setServices(
        space.private
          ? (await api("/services?workspace=" + space.id)).filter(
              (s: any) => s.always_on,
            )
          : [],
      );
    });
    setEditing(null);
    setHistory(null);
  }, [space.id]);
  return (
    <>
      <PageTitle eyebrow={tr("LUMEN DENKT MIT")} title={tr("Deine Routinen")} />
      <section className="panel form-panel">
        <h2>
          {editing ? tr("Routine anpassen") : tr("Regelmäßig für dich da")}
        </h2>
        <p>
          {tr(
            "Eine Routine läuft mit deinen Rechten. Neue Ergebnisse erscheinen hier und auf verbundenen Geräten.",
          )}
        </p>
        <form
          key={editing?.id || "new"}
          className="form-grid"
          onSubmit={(e) => {
            e.preventDefault();
            const f = e.currentTarget;
            action(async () => {
              await api(
                editing ? "/routines/" + editing.id : "/routines",
                body(f),
                editing ? "PUT" : "POST",
              );
              setEditing(null);
              setPreview([]);
              f.reset();
              await load();
            });
          }}
        >
          <label>
            {tr("Name")}
            <input
              name="name"
              defaultValue={editing?.name || ""}
              placeholder={tr("Mein täglicher Überblick")}
              required
              maxLength={100}
            />
          </label>
          <label>
            {tr("Aufgabe")}
            <select name="kind" defaultValue={editing?.kind || initialKind}>
              <option value="summary">{tr("Notizen überblicken")}</option>
              <option value="backup_check">{tr("Sicherungen prüfen")}</option>
              <option value="household_check">
                {tr("Haushaltsfristen prüfen")}
              </option>
              <option value="assistant">{tr("Lumen fragen")}</option>
            </select>
          </label>
          <label>
            {tr("Auslöser")}
            <select name="trigger" defaultValue={editing?.trigger}>
              <option value="interval">{tr("Heartbeat / regelmäßig")}</option>
              <option value="schedule">{tr("Zeitplan")}</option>
              <option value="document.changed">{tr("Notiz geändert")}</option>
              <option value="file.created">{tr("Datei hochgeladen")}</option>
            </select>
          </label>
          <label>
            {tr("Heartbeat-Abstand")}
            <select
              name="interval_minutes"
              defaultValue={editing?.interval_minutes}
            >
              <option value="1440">{tr("Täglich")}</option>
              <option value="60">{tr("Stündlich")}</option>
              <option value="15">{tr("Alle 15 Minuten")}</option>
            </select>
          </label>
          <label>
            {tr("Uhrzeit")}
            <input
              name="at"
              type="time"
              defaultValue={
                simple
                  ? schedule[1].padStart(2, "0") +
                    ":" +
                    schedule[0].padStart(2, "0")
                  : "09:00"
              }
              required
            />
          </label>
          <label>
            {tr("An welchen Tagen?")}
            <select name="days" defaultValue={simple ? schedule[4] : "*"}>
              <option value="*">{tr("Jeden Tag")}</option>
              <option value="1-5">{tr("Montag bis Freitag")}</option>
              <option value="1">{tr("Montags")}</option>
              <option value="0">{tr("Sonntags")}</option>
            </select>
          </label>
          <details className="full" open={editing && !simple}>
            <summary>{tr("Erweiterter Zeitplan")}</summary>
            <label className="check">
              <input
                type="checkbox"
                name="custom"
                defaultChecked={editing && !simple}
              />
              {tr("Eigene Cron-Regel verwenden")}
            </label>
            <input
              aria-label={tr("Cron-Regel")}
              name="cron"
              defaultValue={editing?.cron || "0 9 * * *"}
            />
          </details>
          <label>
            {tr("Zeitzone")}
            <input
              name="timezone"
              defaultValue={
                editing?.timezone ||
                Intl.DateTimeFormat().resolvedOptions().timeZone
              }
            />
          </label>
          <label>
            {tr("Ruhezeit ab (Stunde)")}
            <input
              name="quiet_start"
              type="number"
              min={0}
              max={23}
              defaultValue={editing?.quiet_start ?? 22}
            />
          </label>
          <label>
            {tr("Ruhezeit bis (Stunde)")}
            <input
              name="quiet_end"
              type="number"
              min={0}
              max={23}
              defaultValue={editing?.quiet_end ?? 7}
            />
          </label>
          <label className="full">
            {tr("Anweisung")}
            <textarea
              name="prompt"
              defaultValue={editing?.prompt || ""}
              placeholder={tr("Was soll Lumen prüfen?")}
              maxLength={20000}
            />
          </label>
          <label className="full">
            {tr("Quellen")}
            <select
              multiple
              name="source_ids"
              size={Math.min(5, Math.max(2, notes.length))}
              defaultValue={editing?.source_ids || []}
            >
              {notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </select>
            <small>
              {tr(
                "Ohne Auswahl berücksichtigt der Notizbericht die für Lumen freigegebenen Notizen dieses Arbeitsraums. Sicherungsprüfungen bleiben auf deinen privaten Bereich beschränkt.",
              )}
            </small>
          </label>
          {!!services.length && (
            <label className="full">
              {tr("Dienstquellen für KI-Prüfungen")}
              <select
                aria-label={tr("Dienstquellen für KI-Prüfungen")}
                name="service_ids"
                multiple
                size={Math.min(5, Math.max(2, services.length))}
                defaultValue={(editing?.service_refs || []).map(
                  (r: any) => r.id,
                )}
              >
                {services.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.title} · {s.origin}
                  </option>
                ))}
              </select>
              <small>
                {tr(
                  "Nur ausgewählte, dauerhaft freigegebene Dienste. Routinen verwenden ausschließlich lesende Aktionen.",
                )}
              </small>
            </label>
          )}
          {editing && (
            <p className="full muted">
              {tr(
                "Änderungen pausieren die Routine. Prüfe die Vorschau und aktiviere sie anschließend wieder.",
              )}
            </p>
          )}
          <button className="primary" disabled={space.role === "reader"}>
            <Plus size={17} />
            {editing ? tr("Änderungen speichern") : tr("Routine anlegen")}
          </button>
          <button
            type="button"
            onClick={(e) => {
              const form = e.currentTarget.form;
              if (form && form.reportValidity())
                action(async () =>
                  setPreview(
                    (await api("/routines/preview", body(form))).next_runs,
                  ),
                );
            }}
          >
            {tr("Termine prüfen")}
          </button>
          {editing && (
            <button
              type="button"
              onClick={() => {
                setEditing(null);
                setPreview([]);
              }}
            >
              {tr("Bearbeiten abbrechen")}
            </button>
          )}
          {preview.length > 0 && (
            <p className="full muted" role="status">
              {tr("Nächste Prüftermine:")}{" "}
              {preview.map((t) => new Date(t).toLocaleString()).join(" · ")}
              {tr("· Server · maximal 24 Läufe pro Tag")}
            </p>
          )}
        </form>
      </section>
      <section className="panel">
        {rows.length ? (
          rows.map((r) => (
            <div className="list-row" key={r.id}>
              <Clock />
              <span>
                <strong>{r.name}</strong>
                <small>
                  {r.enabled ? tr("Aktiv") : tr("Pausiert")} ·{" "}
                  {r.trigger === "schedule"
                    ? r.cron
                    : r.trigger === "interval"
                      ? tr("Alle ") + r.interval_minutes + tr(" Minuten")
                      : tr("Bei ") + r.trigger}
                </small>
                <small>
                  Server ·{" "}
                  {r.enabled
                    ? tr("Nächster Lauf: ") +
                      new Date(r.next_run).toLocaleString()
                    : tr("Kein geplanter Lauf")}
                </small>
              </span>
              <button
                onClick={() => {
                  setEditing(r);
                  setPreview([]);
                  document
                    .querySelector(".form-panel")
                    ?.scrollIntoView({ behavior: "smooth" });
                }}
              >
                {tr("Bearbeiten")}
              </button>
              <button
                onClick={() =>
                  action(async () =>
                    setHistory({
                      name: r.name,
                      runs: await api("/routines/" + r.id + "/history"),
                      findings: await api("/routines/" + r.id + "/findings"),
                    }),
                  )
                }
              >
                {tr("Verlauf")}
              </button>
              <button
                className="secondary"
                onClick={() =>
                  action(async () => {
                    await api(
                      "/routines/" + r.id,
                      { enabled: !r.enabled, revision: r.revision },
                      "PATCH",
                    );
                    await load();
                  })
                }
              >
                {r.enabled ? tr("Pausieren") : tr("Aktivieren")}
              </button>
              <button
                aria-label={tr("Routine löschen")}
                onClick={() =>
                  action(async () => {
                    if (confirm(tr("Routine löschen?"))) {
                      await api("/routines/" + r.id, undefined, "DELETE");
                      await load();
                    }
                  })
                }
              >
                <Trash2 size={17} />
              </button>
            </div>
          ))
        ) : (
          <Empty
            icon={Clock}
            title={tr("Dein Rhythmus. Deine Regeln.")}
            text={tr(
              "Neue Routinen starten pausiert. Aktiviere sie, wenn alles passt.",
            )}
          />
        )}
      </section>
      {history && (
        <section className="panel">
          <div className="section-title">
            <h2>{history.name}</h2>
            <button
              aria-label={tr("Verlauf schließen")}
              onClick={() => setHistory(null)}
            >
              <X />
            </button>
          </div>
          {history.findings.map((f: any) => (
            <article key={f.key}>
              <h3>{f.title}</h3>
              <p>{f.detail}</p>
              {f.due && (
                <small>
                  {tr("Fällig:")}
                  {new Date(f.due).toLocaleString()}
                </small>
              )}
            </article>
          ))}
          {history.runs.length === 0 && <p>{tr("Noch keine Ausführung.")}</p>}
          {history.runs.map((run: any) => (
            <div className="list-row" key={run.id}>
              <span>
                {new Date(run.created).toLocaleString()} ·{" "}
                {tr(states[run.state]) || run.state}
                {run.error && <small>{run.error}</small>}
              </span>
              {run.artifact_id && (
                <a href={"/api/files/" + run.artifact_id + "/content"}>
                  {tr("Ergebnis")}
                </a>
              )}
            </div>
          ))}
        </section>
      )}
    </>
  );
}
export function SettingsPage({
  profile,
  space,
  reload,
  action,
  spacesOnly,
  onDirty,
}: {
  profile: Profile;
  space: Space;
  reload: () => Promise<void>;
  action: Action;
  spacesOnly: boolean;
  onDirty: (dirty: boolean) => void;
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
      <PageTitle
        eyebrow={
          spacesOnly
            ? tr("GEMEINSAM WEITERDENKEN")
            : tr("SO WIE DU ES BRAUCHST")
        }
        title={spacesOnly ? tr("Arbeitsräume") : tr("Einstellungen")}
      />
      {!spacesOnly && (
        <ProviderSetup
          key={space.id}
          workspace={space.id}
          admin={profile.user.admin}
        />
      )}
      {!spacesOnly && <StorageUsage workspace={space.id} />}
      {!spacesOnly && profile.user.admin && <StorageSettings />}
      {!spacesOnly && <AccountSecurity action={action} />}
      {!spacesOnly && <PersonaSettings onDirty={onDirty} />}
      {!spacesOnly && space.private && (
        <Services
          key={space.id}
          space={space}
          admin={profile.user.admin}
          action={action}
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

function AccountSecurity({ action }: { action: Action }) {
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
