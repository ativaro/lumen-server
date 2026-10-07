import { useEffect, useState } from "react";
import { CalendarDays, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import { api, type Space } from "./api";
import { tr, locale } from "./i18n";
import { Empty } from "./ui";

type Account = { id: string; title: string };
type Collection = { path: string; name: string };
type Appointment = {
  path?: string;
  etag?: string;
  title: string;
  start: string;
  end: string;
  description: string;
  location: string;
  recurring?: boolean;
  invited?: boolean;
};
type Proposal = {
  id: string;
  account_id: string;
  before: Appointment | null;
  after: Appointment;
  state: string;
  expires: string;
};
const states: Record<string, string> = {
  pending: "Freigabe erforderlich",
  sending: "Wird gespeichert",
  accepted: "Im Kalender gespeichert",
  conflict: "Termin inzwischen geändert – neu laden",
  uncertain: "Speicherung unklar – im Kalender prüfen",
  declined: "Abgelehnt",
};
function display(value: string) {
  return value.length === 10
    ? new Date(value + "T12:00:00").toLocaleDateString(locale())
    : new Date(value).toLocaleString(locale());
}
function localInput(value: string) {
  if (value.length === 10) return value;
  const d = new Date(value);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}

export function CalendarView({
  space,
  onDirty,
}: {
  space: Space;
  onDirty: (value: boolean) => void;
}) {
  const [accounts, setAccounts] = useState<Account[]>([]),
    [account, setAccount] = useState("");
  const [collections, setCollections] = useState<Collection[]>([]),
    [collection, setCollection] = useState("");
  const [targets, setTargets] = useState<
    { id: string; host: string; port: number; protocol: string }[]
  >([]);
  const [events, setEvents] = useState<Appointment[]>([]),
    [selected, setSelected] = useState<Appointment | null>(null);
  const [proposals, setProposals] = useState<Proposal[]>([]),
    [proposal, setProposal] = useState<Proposal | null>(null);
  const [editing, setEditing] = useState<Appointment | null>(null),
    [requestId, setRequestId] = useState(crypto.randomUUID());
  const [allDay, setAllDay] = useState(false);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [start, setStart] = useState(new Date().toISOString().slice(0, 10));
  const [end, setEnd] = useState(
    new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10),
  );
  useEffect(() => {
    onDirty(!!editing);
    const warn = (e: BeforeUnloadEvent) => {
      if (editing) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [editing, onDirty]);
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function refresh() {
    const [a, p, t] = await Promise.all([
      api("/calendar/accounts?workspace=" + space.id),
      api("/calendar/proposals?workspace=" + space.id),
      api("/inbox/targets"),
    ]);
    setAccounts(a);
    setTargets(t.filter((v: { protocol: string }) => v.protocol === "caldav"));
    setProposals(p);
    setAccount((old) =>
      a.some((v: Account) => v.id === old) ? old : a[0]?.id || "",
    );
    setProposal((old) =>
      old ? p.find((v: Proposal) => v.id === old.id) || null : null,
    );
  }
  useEffect(() => {
    void run(refresh);
  }, [space.id]);
  useEffect(() => {
    setCollections([]);
    setCollection("");
    setEvents([]);
    setSelected(null);
  }, [account]);
  useEffect(() => {
    setEvents([]);
    setSelected(null);
  }, [collection, start, end]);
  function edit(value: Appointment) {
    setAllDay(value.start.length === 10);
    setRequestId(crypto.randomUUID());
    setProposal(null);
    setEditing({
      ...value,
      start: localInput(value.start),
      end: localInput(value.end),
    });
  }
  return (
    <>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="inbox-toolbar">
        <label>
          {tr("Kalenderkonto")}
          <select
            value={account}
            disabled={busy || !!editing}
            onChange={(e) => setAccount(e.target.value)}
          >
            <option value="">{tr("Konto auswählen")}</option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.title}
              </option>
            ))}
          </select>
        </label>
        <button
          disabled={busy || !account || !!editing}
          onClick={() =>
            run(async () => {
              const c = await api(`/calendar/accounts/${account}/calendars`);
              setCollections(c);
              setCollection(c[0]?.path || "");
            })
          }
        >
          <RefreshCw size={16} />
          {tr("Kalender finden")}
        </button>
        <label>
          {tr("Kalender")}
          <select
            value={collection}
            disabled={busy || !!editing}
            onChange={(e) => setCollection(e.target.value)}
          >
            <option value="">{tr("Kalender auswählen")}</option>
            {collections.map((c) => (
              <option key={c.path} value={c.path}>
                {c.name}
              </option>
            ))}
          </select>
        </label>
        <button
          className="primary"
          disabled={busy || !collection || !!editing}
          onClick={() =>
            edit({
              title: "",
              start: start + "T10:00:00",
              end: start + "T11:00:00",
              description: "",
              location: "",
            })
          }
        >
          <Plus size={16} />
          {tr("Neuer Termin")}
        </button>
      </div>
      <div className="inbox-columns">
        <section className="panel inbox-list">
          <div className="panel-heading">
            <h2>{tr("Termine")}</h2>
            <button
              disabled={busy || !collection || !!editing}
              onClick={() =>
                run(async () => {
                  setEvents(
                    await api(
                      `/calendar/accounts/${account}/events?calendar=${encodeURIComponent(collection)}&start=${start}&end=${end}`,
                    ),
                  );
                  setSelected(null);
                })
              }
            >
              {tr("Laden")}
            </button>
          </div>
          <div className="inbox-folder-controls">
            <label>
              {tr("Von")}
              <input
                type="date"
                value={start}
                disabled={busy || !!editing}
                onChange={(e) => setStart(e.target.value)}
              />
            </label>
            <label>
              {tr("Bis")}
              <input
                type="date"
                value={end}
                disabled={busy || !!editing}
                onChange={(e) => setEnd(e.target.value)}
              />
            </label>
          </div>
          {!events.length && (
            <p className="muted">
              {tr("Wähle einen Kalender und lade bis zu 90 Tage.")}
            </p>
          )}
          {events.map((e) => (
            <button
              key={e.path + e.start}
              className={"inbox-message " + (selected === e ? "active" : "")}
              disabled={busy || !!editing}
              onClick={() => {
                setSelected(e);
                setProposal(null);
              }}
            >
              <strong>{e.title || tr("(Ohne Titel)")}</strong>
              <span>{display(e.start)}</span>
              <small>{e.location}</small>
            </button>
          ))}
          <div className="panel-heading">
            <h3>{tr("Änderungen prüfen")}</h3>
            <button
              disabled={busy || !!editing}
              aria-label={tr("Aktualisieren")}
              onClick={() => run(refresh)}
            >
              <RefreshCw size={16} />
            </button>
          </div>
          {proposals.map((p) => (
            <button
              className={
                "inbox-message " + (proposal?.id === p.id ? "active" : "")
              }
              key={p.id}
              disabled={busy || !!editing}
              onClick={() => {
                setProposal(p);
                setSelected(null);
              }}
            >
              <strong>{p.after.title}</strong>
              <span>{tr(states[p.state])}</span>
            </button>
          ))}
        </section>
        <section className="panel inbox-reading">
          {editing ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(async () => {
                  const saved = await api("/calendar/proposals", {
                    ...editing,
                    id: requestId,
                    account_id: account,
                    calendar: collection,
                    start:
                      editing.start.length === 10
                        ? editing.start
                        : new Date(editing.start).toISOString(),
                    end:
                      editing.end.length === 10
                        ? editing.end
                        : new Date(editing.end).toISOString(),
                  });
                  setEditing(null);
                  await refresh();
                  setProposal(saved);
                });
              }}
            >
              <fieldset disabled={busy} className="calendar-fields">
                <h2>
                  {tr(editing.path ? "Termin bearbeiten" : "Neuer Termin")}
                </h2>
                <label>
                  {tr("Titel")}
                  <input
                    required
                    maxLength={500}
                    value={editing.title}
                    onChange={(e) =>
                      setEditing({ ...editing, title: e.target.value })
                    }
                  />
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={allDay}
                    onChange={(e) => {
                      setAllDay(e.target.checked);
                      setEditing({
                        ...editing,
                        start: e.target.checked
                          ? editing.start.slice(0, 10) || start
                          : (editing.start || start) + "T10:00",
                        end: e.target.checked
                          ? new Date(
                              Date.parse(editing.start.slice(0, 10) || start) +
                                86400000,
                            )
                              .toISOString()
                              .slice(0, 10)
                          : (editing.end || end) + "T11:00",
                      });
                    }}
                  />
                  {tr("Ganztägig")}
                </label>
                <label>
                  {tr("Beginn")}
                  <input
                    required
                    type={allDay ? "date" : "datetime-local"}
                    value={editing.start}
                    onChange={(e) =>
                      setEditing({ ...editing, start: e.target.value })
                    }
                  />
                </label>
                <label>
                  {tr("Ende · bei ganztägigen Terminen exklusiv")}
                  <input
                    required
                    type={allDay ? "date" : "datetime-local"}
                    value={editing.end}
                    onChange={(e) =>
                      setEditing({ ...editing, end: e.target.value })
                    }
                  />
                </label>
                <p className="muted">
                  {tr(
                    "Uhrzeiten werden in deiner Browser-Zeitzone eingegeben.",
                  )}
                </p>
                <label>
                  {tr("Ort")}
                  <input
                    maxLength={500}
                    value={editing.location}
                    onChange={(e) =>
                      setEditing({ ...editing, location: e.target.value })
                    }
                  />
                </label>
                <label>
                  {tr("Beschreibung")}
                  <textarea
                    rows={6}
                    maxLength={12000}
                    value={editing.description}
                    onChange={(e) =>
                      setEditing({ ...editing, description: e.target.value })
                    }
                  />
                </label>
                <div className="inline-actions">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      if (
                        confirm(tr("Diesen ungespeicherten Entwurf verwerfen?"))
                      )
                        setEditing(null);
                    }}
                  >
                    {tr("Verwerfen")}
                  </button>
                  <button disabled={busy} className="primary">
                    {tr("Änderung zur Prüfung speichern")}
                  </button>
                </div>
              </fieldset>
            </form>
          ) : proposal ? (
            <>
              <span className="eyebrow">{tr(states[proposal.state])}</span>
              <h2>{proposal.after.title}</h2>
              {proposal.before && (
                <div className="inbox-send-review">
                  <h3>{tr("Bisher")}</h3>
                  <p>{proposal.before.title}</p>
                  <p>
                    {display(proposal.before.start)} –{" "}
                    {display(proposal.before.end)}
                  </p>
                  <p>{proposal.before.location}</p>
                  <div className="inbox-body">
                    {proposal.before.description}
                  </div>
                </div>
              )}
              <h3>{tr("Vorgeschlagen")}</h3>
              <p>
                {display(proposal.after.start)} – {display(proposal.after.end)}
              </p>
              <p>{proposal.after.location}</p>
              <div className="inbox-body">{proposal.after.description}</div>
              {proposal.state === "pending" && (
                <div className="inbox-send-review">
                  <p>
                    <ShieldCheck size={18} />
                    {tr("Nur diese geprüfte Terminänderung wird gespeichert.")}
                  </p>
                  <div className="inline-actions">
                    {["decline", "approve"].map((action) => (
                      <button
                        key={action}
                        className={action === "approve" ? "primary" : ""}
                        disabled={
                          busy || Date.parse(proposal.expires) <= Date.now()
                        }
                        onClick={() =>
                          run(async () => {
                            await api(
                              `/calendar/proposals/${proposal.id}/${action}`,
                              {},
                            );
                            await refresh();
                            setEvents([]);
                            setSelected(null);
                          })
                        }
                      >
                        {tr(
                          action === "approve"
                            ? "Im Kalender speichern"
                            : "Ablehnen",
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : selected ? (
            <>
              <span className="eyebrow">{tr("TERMIN")}</span>
              <h2>{selected.title}</h2>
              <p>
                {display(selected.start)} – {display(selected.end)}
              </p>
              <p>{selected.location}</p>
              <hr />
              <div className="inbox-body">{selected.description}</div>
              {selected.recurring || selected.invited ? (
                <p>
                  {tr(
                    "Serien und Einladungen bitte im ursprünglichen Kalender bearbeiten.",
                  )}
                </p>
              ) : (
                <button
                  disabled={busy || !selected.etag}
                  onClick={() => edit(selected)}
                >
                  {tr("Bearbeiten")}
                </button>
              )}
            </>
          ) : (
            <Empty
              title={tr("Dein Kalender. Dein Überblick.")}
              text={tr(
                "Termine werden nicht automatisch als Lumen-Gedächtnis gespeichert.",
              )}
              icon={CalendarDays}
            />
          )}
        </section>
      </div>
      <section className="panel inbox-accounts">
        <details>
          <summary>{tr("Kalenderkonten verwalten")}</summary>
          {accounts.map((a) => (
            <div key={a.id} className="list-row">
              <strong>{a.title}</strong>
              <button
                disabled={busy || !!editing}
                onClick={() => {
                  if (
                    confirm(
                      tr(
                        "Kalenderkonto entfernen? Termine beim Anbieter bleiben erhalten.",
                      ),
                    )
                  )
                    void run(async () => {
                      await api(
                        "/calendar/accounts/" + a.id,
                        undefined,
                        "DELETE",
                      );
                      await refresh();
                    });
                }}
              >
                {tr("Entfernen")}
              </button>
            </div>
          ))}
          <p>
            {tr(
              "Zugangsdaten werden mit dem separaten Serverschlüssel verschlüsselt gespeichert. Der Serverbetreiber kann sie entschlüsseln.",
            )}
          </p>
          {!targets.length && (
            <p>
              {tr(
                "Erlaube zuerst einen CalDAV-Server unter Konten · Administration (HTTPS, Port 443).",
              )}
            </p>
          )}
          <form
            className="inbox-account-form"
            onSubmit={(e) => {
              e.preventDefault();
              const form = e.currentTarget;
              const values = Object.fromEntries(new FormData(form));
              void run(async () => {
                await api("/calendar/accounts", {
                  ...values,
                  id: crypto.randomUUID(),
                  workspace_id: space.id,
                  store_credentials: true,
                });
                form.reset();
                await refresh();
              });
            }}
          >
            <label>
              {tr("Name")}
              <input name="title" required maxLength={100} />
            </label>
            <label>
              {tr("Freigegebenen Server wählen")}
              <select name="target_id" required>
                {targets.map((t) => (
                  <option value={t.id} key={t.id}>
                    {t.host}:{t.port}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {tr("Kalenderpfad")}
              <input name="path" required defaultValue="/" maxLength={2000} />
            </label>
            <p className="muted">
              {tr(
                "Verwende den direkten CalDAV-Pfad deines Anbieters. Weiterleitungen werden nicht verfolgt.",
              )}
            </p>
            <label>
              {tr("Benutzername")}
              <input
                name="username"
                required
                maxLength={300}
                autoComplete="off"
              />
            </label>
            <label>
              {tr("Passwort / App-Passwort")}
              <input
                name="password"
                required
                type="password"
                maxLength={4000}
                autoComplete="new-password"
              />
            </label>
            <label className="check">
              <input type="checkbox" required />
              {tr("Zugang dauerhaft auf diesem Server speichern.")}
            </label>
            <button
              className="primary"
              disabled={busy || !!editing || !targets.length}
            >
              {tr("Konto speichern")}
            </button>
          </form>
        </details>
      </section>
    </>
  );
}
