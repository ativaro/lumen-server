import { useEffect, useState } from "react";
import {
  Mail,
  Plus,
  RefreshCw,
  Send,
  ShieldCheck,
  ArrowLeft,
  Download,
} from "lucide-react";
import { CalendarView } from "./calendar";
import { ContextTranslation } from "./context-translation";
import { api, type Space } from "./api";
import { tr } from "./i18n";
import { PageTitle, Empty } from "./ui";

type Account = { id: string; title: string; address: string };
type Target = {
  id: string;
  host: string;
  port: number;
  protocol: string;
  tls: string;
};
type Message = {
  folder?: string;
  uid: number;
  validity: string;
  subject: string;
  sender: string;
  sent: string;
  to: string;
  body?: string;
  truncated?: boolean;
  attachments?: { id: number; name: string; size: number }[];
};
type Draft = {
  id: string;
  account_id: string;
  recipients: string[];
  subject: string;
  body: string;
  state: string;
  expires: string;
};
const status: Record<string, string> = {
  pending: "Freigabe erforderlich",
  sending: "Wird gesendet",
  accepted: "Vom Mailserver angenommen",
  uncertain: "Versand unklar – im Mailprogramm prüfen",
  declined: "Abgelehnt",
};

export function Inbox({
  space,
  admin,
  onDirty,
}: {
  space: Space;
  admin: boolean;
  onDirty: (dirty: boolean) => void;
}) {
  const [accounts, setAccounts] = useState<Account[]>([]),
    [targets, setTargets] = useState<Target[]>([]),
    [drafts, setDrafts] = useState<Draft[]>([]);
  const [account, setAccount] = useState(""),
    [view, setView] = useState("mail"),
    [messages, setMessages] = useState<Message[]>([]),
    [message, setMessage] = useState<Message | null>(null),
    [before, setBefore] = useState<number | null>(null);
  const [selected, setSelected] = useState<Draft | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [folder, setFolder] = useState("INBOX"),
    [folders, setFolders] = useState<{ id: string; name: string }[]>([]),
    [folderLimit, setFolderLimit] = useState(false);
  const [calendarDirty, setCalendarDirty] = useState(false);
  const [compose, setCompose] = useState({
    id: crypto.randomUUID(),
    recipients: "",
    subject: "",
    body: "",
  });
  const dirty =
    calendarDirty || !!(compose.recipients || compose.subject || compose.body);
  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => {
      if (dirty) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [dirty]);
  useEffect(() => {
    onDirty(dirty);
    return () => onDirty(false);
  }, [dirty, onDirty]);
  async function refresh() {
    const [a, t, d] = await Promise.all([
      api("/inbox/accounts?workspace=" + space.id),
      api("/inbox/targets"),
      api("/inbox/drafts?workspace=" + space.id),
    ]);
    setAccounts(a);
    setTargets(t);
    setDrafts(d);
    setAccount((old) =>
      a.some((x: Account) => x.id === old) ? old : a[0]?.id || "",
    );
    setSelected((old) =>
      old ? d.find((x: Draft) => x.id === old.id) || null : null,
    );
  }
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
  useEffect(() => {
    if (space.private) void run(refresh);
  }, [space.id]);
  useEffect(() => {
    setFolder("INBOX");
    setFolders([]);
    setFolderLimit(false);
  }, [account]);
  useEffect(() => {
    setMessages([]);
    setMessage(null);
    setBefore(null);
  }, [account, folder]);
  async function load(older = false) {
    await run(async () => {
      const result = await api(
        "/inbox/accounts/" +
          account +
          "/messages?folder=" +
          encodeURIComponent(folder) +
          (older && before ? "&before=" + before : ""),
      );
      setMessages((old) =>
        older ? [...old, ...result.messages] : result.messages,
      );
      setBefore(result.before);
      setMessage(null);
    });
  }
  if (!space.private)
    return (
      <Empty
        title={tr("Deine Post bleibt privat.")}
        text={tr("Wechsle für Inbox in dein privates Projekt.")}
        icon={Mail}
      />
    );
  return (
    <>
      <PageTitle
        eyebrow="LUMEN INBOX"
        title={tr("Deine Post. In deinem Bereich.")}
      />
      <div className="inbox-toolbar">
        {view !== "calendar" && (
          <label>
            {tr("Mailkonto")}
            <select
              value={account}
              disabled={busy}
              onChange={(e) => setAccount(e.target.value)}
            >
              <option value="">{tr("Konto auswählen")}</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.title} · {a.address}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="segmented" aria-label={tr("Inbox-Ansichten")}>
          {[
            ["mail", "Posteingang"],
            ["drafts", "Entwürfe"],
            ["calendar", "Kalender"],
            ["accounts", "Konten"],
          ].map(([id, title]) => (
            <button
              key={id}
              aria-pressed={view === id}
              disabled={calendarDirty || busy}
              onClick={() => setView(id)}
            >
              {tr(title)}
            </button>
          ))}
        </div>
        {view !== "calendar" && (
          <button
            className="primary"
            disabled={!account || busy}
            onClick={() => {
              setSelected(null);
              setView("new");
            }}
          >
            <Plus size={17} />
            {tr("Neue Nachricht")}
          </button>
        )}
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {busy && <p role="status">{tr("Verbindung wird geprüft …")}</p>}
      {view === "calendar" && (
        <CalendarView space={space} onDirty={setCalendarDirty} />
      )}
      {view === "mail" && (
        <div className="inbox-columns">
          <section className="panel inbox-list">
            <div className="panel-heading">
              <h2>
                {folder === "INBOX"
                  ? tr("Posteingang")
                  : folders.find((item) => item.id === folder)?.name ||
                    tr("Mailordner")}
              </h2>
              <button disabled={!account || busy} onClick={() => load()}>
                <RefreshCw size={16} />
                {tr("Laden")}
              </button>
            </div>
            <div className="inbox-folder-controls">
              <label>
                {tr("Mailordner")}
                <select
                  aria-label={tr("Mailordner")}
                  value={folder}
                  disabled={busy}
                  onChange={(event) => setFolder(event.target.value)}
                >
                  <option value="INBOX">{tr("Posteingang")}</option>
                  {folders
                    .filter((item) => item.id !== "INBOX")
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}
                      </option>
                    ))}
                </select>
              </label>
              <button
                disabled={busy || !account}
                onClick={() =>
                  run(async () => {
                    const result = await api(
                      `/inbox/accounts/${account}/folders`,
                    );
                    setFolders(result.folders);
                    setFolderLimit(result.truncated);
                  })
                }
              >
                {tr("Ordner laden")}
              </button>
            </div>
            {folderLimit && (
              <p className="muted">
                {tr("Die ersten 200 Ordner werden angezeigt.")}
              </p>
            )}
            {!messages.length && (
              <p>
                {tr("Lade die letzten Nachrichten deines gewählten Kontos.")}
              </p>
            )}
            {messages.map((m) => (
              <button
                className={
                  "inbox-message " + (message?.uid === m.uid ? "active" : "")
                }
                key={m.validity + ":" + m.uid}
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    setMessage(
                      await api(
                        "/inbox/accounts/" +
                          account +
                          "/messages/" +
                          m.uid +
                          "?validity=" +
                          m.validity +
                          "&folder=" +
                          encodeURIComponent(folder),
                      ),
                    );
                  })
                }
              >
                <strong>{m.subject || tr("(Ohne Betreff)")}</strong>
                <span>{m.sender}</span>
                <small>{m.sent}</small>
              </button>
            ))}
            {before && (
              <button disabled={busy} onClick={() => load(true)}>
                {tr("Ältere Nachrichten laden")}
              </button>
            )}
          </section>
          <section className="panel inbox-reading">
            {message ? (
              <>
                <span className="eyebrow">{tr("NACHRICHT")}</span>
                <h2>{message.subject || tr("(Ohne Betreff)")}</h2>
                <p>{message.sender}</p>
                <small>{message.sent}</small>
                <hr />
                <ContextTranslation key={[account, folder, message.validity, message.uid].join(":")} space={space} source={message.subject}>
                  <div className="inbox-body">{message.body}</div>
                </ContextTranslation>
                {message.truncated && (
                  <p>
                    {tr(
                      "Text gekürzt. Die vollständige Nachricht bleibt im Mailprogramm verfügbar.",
                    )}
                  </p>
                )}
                {!!message.attachments?.length && (
                  <section
                    aria-label={tr("Anhänge")}
                    className="inbox-attachments"
                  >
                    <h3>{tr("Anhänge")}</h3>
                    {message.attachments.map((part) => (
                      <button
                        key={part.id}
                        disabled={busy}
                        onClick={() =>
                          run(async () => {
                            const response = await fetch(
                              `/api/inbox/accounts/${account}/messages/${message.uid}/attachments/${part.id}?validity=${message.validity}&folder=${encodeURIComponent(message.folder || folder)}`,
                            );
                            if (!response.ok) {
                              const failure = await response
                                .json()
                                .catch(() => ({}));
                              throw new Error(
                                tr(
                                  typeof failure.detail === "string"
                                    ? failure.detail
                                    : "Der Anhang konnte nicht geladen werden.",
                                ),
                              );
                            }
                            const url = URL.createObjectURL(
                              await response.blob(),
                            );
                            const link = document.createElement("a");
                            link.href = url;
                            link.download =
                              part.name.replace(/^.*[\\/]/, "") || "attachment";
                            link.click();
                            setTimeout(() => URL.revokeObjectURL(url), 1000);
                          })
                        }
                      >
                        <Download size={17} />
                        <span>{part.name}</span>
                        <small>{Math.ceil(part.size / 1024)} KB</small>
                      </button>
                    ))}
                  </section>
                )}
                <p className="muted">
                  {tr("Externe Bilder werden nicht automatisch geladen.")}
                </p>
              </>
            ) : (
              <Empty
                title={tr("Wähle eine Nachricht.")}
                text={tr(
                  "Deine Mails werden nicht automatisch als Lumen-Gedächtnis gespeichert.",
                )}
                icon={Mail}
              />
            )}
          </section>
        </div>
      )}
      {view === "drafts" && (
        <div className="inbox-columns">
          <section className="panel inbox-list">
            <div className="panel-heading">
              <h2>{tr("Entwürfe")}</h2>
              <button disabled={busy} onClick={() => run(refresh)}>
                {tr("Aktualisieren")}
              </button>
            </div>
            {!drafts.length && <p>{tr("Noch keine Entwürfe.")}</p>}
            {drafts.map((d) => (
              <button
                className={
                  "inbox-message " + (selected?.id === d.id ? "active" : "")
                }
                key={d.id}
                onClick={() => setSelected(d)}
              >
                <strong>{d.subject}</strong>
                <span>{d.recipients.join(", ")}</span>
                <small>{tr(status[d.state] || d.state)}</small>
              </button>
            ))}
          </section>
          <section className="panel inbox-reading">
            {selected ? (
              <>
                <span className="eyebrow">
                  {tr(status[selected.state] || selected.state)}
                </span>
                <h2>{selected.subject}</h2>
                <p>
                  {tr("Von")}:{" "}
                  {accounts.find((a) => a.id === selected.account_id)
                    ?.address || tr("Entferntes Konto")}
                </p>
                <p>
                  {tr("An")}: {selected.recipients.join(", ")}
                </p>
                <hr />
                <div className="inbox-body">{selected.body}</div>
                {selected.state === "pending" && (
                  <div className="inbox-send-review">
                    <p>
                      <ShieldCheck size={18} />
                      {tr(
                        "Prüfe Empfänger und Inhalt. Nur diese Nachricht wird gesendet.",
                      )}
                    </p>
                    <div className="inline-actions">
                      <button
                        disabled={busy}
                        onClick={() =>
                          run(async () => {
                            await api(
                              "/inbox/drafts/" + selected.id + "/decline",
                              {},
                            );
                            await refresh();
                          })
                        }
                      >
                        {tr("Ablehnen")}
                      </button>
                      <button
                        className="primary"
                        disabled={
                          busy || Date.parse(selected.expires) <= Date.now()
                        }
                        onClick={() =>
                          run(async () => {
                            await api(
                              "/inbox/drafts/" + selected.id + "/approve",
                              {},
                            );
                            await refresh();
                          })
                        }
                      >
                        <Send size={16} />
                        {tr("Diese Nachricht senden")}
                      </button>
                    </div>
                  </div>
                )}
                {selected.state === "uncertain" && (
                  <p role="status">
                    {tr(
                      "Bitte prüfe dein Mailkonto. Dieser Entwurf wird nicht erneut gesendet.",
                    )}
                  </p>
                )}
              </>
            ) : (
              <Empty
                title={tr("Vor dem Senden prüfen.")}
                text={tr(
                  "Auch von Lumen vorgeschlagene Nachrichten warten hier auf deine Freigabe.",
                )}
                icon={ShieldCheck}
              />
            )}
          </section>
        </div>
      )}
      {view === "new" && (
        <section className="panel inbox-compose">
          <button className="text-button" onClick={() => setView("drafts")}>
            <ArrowLeft size={16} />
            {tr("Entwürfe")}
          </button>
          <h2>{tr("Neue Nachricht")}</h2>
          <p>
            {tr("Von")}: {accounts.find((a) => a.id === account)?.address}
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                const saved = await api("/inbox/drafts", {
                  ...compose,
                  account_id: account,
                  recipients: compose.recipients
                    .split(",")
                    .map((v) => v.trim()),
                });
                setCompose({
                  id: crypto.randomUUID(),
                  recipients: "",
                  subject: "",
                  body: "",
                });
                setSelected(saved);
                await refresh();
                setView("drafts");
              });
            }}
          >
            <label>
              {tr("Empfänger · mehrere mit Komma trennen")}
              <input
                value={compose.recipients}
                required
                maxLength={2550}
                onChange={(e) =>
                  setCompose({ ...compose, recipients: e.target.value })
                }
              />
            </label>
            <label>
              {tr("Betreff")}
              <input
                value={compose.subject}
                required
                maxLength={200}
                onChange={(e) =>
                  setCompose({ ...compose, subject: e.target.value })
                }
              />
            </label>
            <label>
              {tr("Nachricht")}
              <textarea
                value={compose.body}
                required
                maxLength={60000}
                rows={12}
                onChange={(e) =>
                  setCompose({ ...compose, body: e.target.value })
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
                  ) {
                    setCompose({
                      id: crypto.randomUUID(),
                      recipients: "",
                      subject: "",
                      body: "",
                    });
                    setView("drafts");
                  }
                }}
              >
                {tr("Verwerfen")}
              </button>
              <button className="primary" disabled={busy || !account}>
                {tr("Entwurf zur Prüfung speichern")}
              </button>
            </div>
          </form>
        </section>
      )}
      {view === "accounts" && (
        <section className="panel inbox-accounts">
          <h2>{tr("Mailkonten")}</h2>
          {accounts.map((a) => (
            <div className="list-row" key={a.id}>
              <div>
                <strong>{a.title}</strong>
                <p>{a.address}</p>
              </div>
              <button
                disabled={busy}
                onClick={() => {
                  if (
                    confirm(
                      tr(
                        "Mailkonto entfernen? Der gespeicherte Zugang wird gelöscht; Mails beim Anbieter bleiben erhalten.",
                      ),
                    )
                  )
                    void run(async () => {
                      await api("/inbox/accounts/" + a.id, undefined, "DELETE");
                      await refresh();
                      setMessage(null);
                      setMessages([]);
                    });
                }}
              >
                {tr("Entfernen")}
              </button>
            </div>
          ))}
          <details>
            <summary>{tr("Mailkonto hinzufügen")}</summary>
            <p>
              {tr(
                "Zugangsdaten werden mit dem separaten Serverschlüssel verschlüsselt gespeichert. Der Serverbetreiber kann sie entschlüsseln.",
              )}
            </p>
            <p>
              {tr(
                "Für Proton Mail ist eine erreichbare Bridge mit gültigem TLS-Zertifikat nötig.",
              )}
            </p>
            <form
              className="inbox-account-form"
              onSubmit={(e) => {
                e.preventDefault();
                const form = e.currentTarget;
                const values = Object.fromEntries(new FormData(form));
                void run(async () => {
                  await api("/inbox/accounts", {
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
                {tr("E-Mail-Adresse")}
                <input name="address" type="email" required maxLength={254} />
              </label>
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
                  type="password"
                  required
                  maxLength={4000}
                  autoComplete="new-password"
                />
              </label>
              {["imap", "smtp"].map((protocol) => (
                <label key={protocol}>
                  {protocol.toUpperCase()}
                  <select name={protocol + "_target"} required defaultValue="">
                    <option value="">
                      {tr("Freigegebenen Server wählen")}
                    </option>
                    {targets
                      .filter((t) => t.protocol === protocol)
                      .map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.host}:{t.port} · {t.tls.toUpperCase()}
                        </option>
                      ))}
                  </select>
                </label>
              ))}
              <label className="check">
                <input type="checkbox" required />
                {tr("Zugang dauerhaft auf diesem Server speichern.")}
              </label>
              <button className="primary" disabled={busy}>
                {tr("Konto speichern")}
              </button>
            </form>
          </details>
          {admin && (
            <details>
              <summary>{tr("Mailserver erlauben · Administration")}</summary>
              <form
                className="inbox-account-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  const form = e.currentTarget;
                  const values = Object.fromEntries(new FormData(form));
                  void run(async () => {
                    await api("/inbox/targets", {
                      ...values,
                      port: Number(values.port),
                    });
                    form.reset();
                    await refresh();
                  });
                }}
              >
                <label>
                  {tr("Hostname")}
                  <input name="host" required placeholder="mail.example.org" />
                </label>
                <label>
                  {tr("Port")}
                  <input
                    name="port"
                    required
                    type="number"
                    min={1}
                    max={65535}
                    defaultValue={993}
                  />
                </label>
                <label>
                  {tr("Protokoll")}
                  <select name="protocol">
                    <option value="imap">IMAP</option>
                    <option value="smtp">SMTP</option>
                    <option value="caldav">CalDAV · HTTPS</option>
                  </select>
                </label>
                <label>
                  TLS
                  <select name="tls">
                    <option value="ssl">TLS</option>
                    <option value="starttls">STARTTLS</option>
                  </select>
                </label>
                <button disabled={busy}>{tr("Mailserver erlauben")}</button>
              </form>
              {targets.map((t) => (
                <div className="list-row" key={t.id}>
                  <span>
                    {t.protocol.toUpperCase()} · {t.host}:{t.port} ·{" "}
                    {t.tls.toUpperCase()}
                  </span>
                  <button
                    disabled={busy}
                    onClick={() => {
                      if (
                        confirm(
                          tr("Diesen Mailserver für alle Konten sperren?"),
                        )
                      )
                        void run(async () => {
                          await api(
                            "/inbox/targets/" + t.id,
                            undefined,
                            "DELETE",
                          );
                          await refresh();
                        });
                    }}
                  >
                    {tr("Sperren")}
                  </button>
                </div>
              ))}
            </details>
          )}
        </section>
      )}
    </>
  );
}
