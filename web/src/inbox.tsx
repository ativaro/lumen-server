import { useEffect, useRef, useState } from "react";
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
import { api } from "./api";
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
  canCreate,
  admin,
  onDirty,
  embedded = false,
}: {
  canCreate: boolean;
  admin: boolean;
  onDirty: (dirty: boolean) => void;
  embedded?: boolean;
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
  const [taskDirty, setTaskDirty] = useState(false);
  const [compose, setCompose] = useState({
    id: crypto.randomUUID(),
    recipients: "",
    subject: "",
    body: "",
  });
  const dirty =
    calendarDirty || taskDirty || !!(compose.recipients || compose.subject || compose.body);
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
      api("/inbox/accounts"),
      api("/inbox/targets"),
      api("/inbox/drafts"),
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
    void run(refresh);
  }, []);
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
  return (
    <>
      <PageTitle
        eyebrow="LUMEN INBOX"
        title={tr(view === "tasks" ? "Deine Aufgaben. In deiner Inbox." : "Deine Post. In deinem Bereich.")}
      />
      <div className="inbox-toolbar">
        {view !== "calendar" && view !== "tasks" && (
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
            ["tasks", "Aufgaben"],
            ["accounts", "Konten"],
          ].map(([id, title]) => (
            <button
              key={id}
              aria-pressed={view === id}
              disabled={calendarDirty || taskDirty || busy}
              onClick={() => setView(id)}
            >
              {tr(title)}
            </button>
          ))}
        </div>
        {view !== "calendar" && view !== "tasks" && (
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
        <CalendarView canCreate={canCreate} onDirty={setCalendarDirty} />
      )}
      {view === "tasks" && <InboxTasks canCreate={canCreate} onDirty={setTaskDirty}/>}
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
                <ContextTranslation key={[account, folder, message.validity, message.uid].join(":")} canCreate={canCreate && !embedded} source={message.subject} unavailable={embedded ? tr("Lumen Compose ist in Lumen Desktop verfügbar. Diese Inbox-Sitzung hat ausschließlich Zugriff auf Inbox.") : undefined}>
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

type InboxTask = {id:string;operation_id:string;title:string;due:string|null;done:boolean;trashed:boolean;state:'pending'|'ready';revision:number};
const emptyTask = () => ({operation_id:crypto.randomUUID(),title:'',body:'',due:''});

function InboxTasks({canCreate,onDirty}:{canCreate:boolean;onDirty:(value:boolean)=>void}) {
  const [rows,setRows]=useState<InboxTask[]>([]),[next,setNext]=useState<number|null>(null),[trash,setTrash]=useState(false);
  const [selected,setSelected]=useState<InboxTask|null>(null),[body,setBody]=useState(''),[bodyError,setBodyError]=useState(''),[reading,setReading]=useState(false),[reload,setReload]=useState(0);
  const [creating,setCreating]=useState(false),[draft,setDraft]=useState(emptyTask),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const alive=useRef(true),pending=useRef(false);
  const dirty=creating&&!!(draft.title||draft.body||draft.due);
  useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
  useEffect(()=>{onDirty(dirty||busy);return()=>onDirty(false);},[dirty,busy,onDirty]);
  async function act(fn:()=>Promise<void>){
    if(pending.current)return;pending.current=true;setBusy(true);setError('');
    try{await fn();}catch(e){if(alive.current)setError((e as Error).message);}
    finally{pending.current=false;if(alive.current)setBusy(false);}
  }
  async function load(value=trash,offset=0){
    const page=await api<{items:InboxTask[];next:number|null}>('/inbox/tasks?trash='+value+'&offset='+offset);
    if(!alive.current)return;
    setTrash(value);setRows(old=>offset?[...old,...page.items]:page.items);setNext(page.next);
    if(!offset)setSelected(old=>old?page.items.find(t=>t.id===old.id)||null:null);
  }
  useEffect(()=>{void act(()=>load(false));},[]);
  useEffect(()=>{
    setBody('');setBodyError('');setReading(false);
    if(!selected||selected.state!=='ready')return;
    const c=new AbortController();setReading(true);
    void api<{body:string}>('/inbox/tasks/'+selected.id+'/content',undefined,undefined,c.signal).then(v=>{if(!c.signal.aborted)setBody(v.body);}).catch(e=>{if(!c.signal.aborted)setBodyError(e.message);}).finally(()=>{if(!c.signal.aborted)setReading(false);});
    return()=>c.abort();
  },[selected?.id,selected?.state,reload]);
  async function change(values:{done?:boolean;trashed?:boolean}){
    if(!selected)return;
    const value=await api<InboxTask>('/inbox/tasks/'+selected.id,{revision:selected.revision,done:selected.done,trashed:selected.trashed,...values},'PATCH');
    if(!alive.current)return;
    setSelected(value);setRows(old=>value.trashed===trash?old.map(t=>t.id===value.id?value:t):old.filter(t=>t.id!==value.id));
  }
  return <section aria-label={tr('Persönliche Inbox-Aufgaben')}>
    <p className="muted">{tr('Deine persönlichen Aufgaben auf diesem Lumen-Server. Du brauchst dafür kein Mailkonto. Lokale Desktop-Aufgaben bleiben auf deinem Gerät.')}</p>
    <div className="inbox-toolbar">
      <div className="segmented" aria-label={tr('Aufgabenansichten')}>
        <button disabled={busy||creating} aria-pressed={!trash} onClick={()=>void act(()=>load(false))}>{tr('Aufgaben')}</button>
        <button disabled={busy||creating} aria-pressed={trash} onClick={()=>void act(()=>load(true))}>{tr('Papierkorb')}</button>
      </div>
      <button disabled={busy||creating} onClick={()=>void act(async()=>{await load();if(selected){const value=await api<InboxTask>('/inbox/tasks/'+selected.id);if(alive.current){setSelected(value);setReload(v=>v+1);}}})}><RefreshCw size={16}/>{tr('Aktualisieren')}</button>
      <button disabled={busy||creating||!canCreate} onClick={()=>{setDraft(emptyTask());setCreating(true);setError('');}}><Plus size={16}/>{tr('Neue Aufgabe')}</button>
    </div>
    {error&&<p className="error" role="alert">{tr(error)}</p>}
    {busy&&<p role="status">{tr('Aufgaben werden gespeichert oder geladen …')}</p>}
    {creating?<section className="panel inbox-compose"><h2>{tr('Neue Inbox-Aufgabe')}</h2><form onSubmit={event=>{event.preventDefault();void act(async()=>{
      if([...draft.title].length>300)throw Error(tr('Titel: höchstens 300 Zeichen.'));
      if([...draft.body].length>12000||new TextEncoder().encode(draft.body).length>48000)throw Error(tr('Aufgabeninhalt: höchstens 12.000 Zeichen und 48.000 UTF-8-Bytes.'));
      const value=await api<InboxTask>('/inbox/tasks',{...draft,due:draft.due||null});
      if(!alive.current)return;setDraft(emptyTask());setCreating(false);await load(false);if(alive.current)setSelected(value);
    });}}>
      <label>{tr('Titel der Aufgabe')}<input required maxLength={600} value={draft.title} disabled={busy} onChange={e=>setDraft({...draft,title:e.target.value})}/></label>
      <label>{tr('Aufgabeninhalt')}<textarea rows={6} maxLength={24000} value={draft.body} disabled={busy} onChange={e=>setDraft({...draft,body:e.target.value})}/></label>
      <p className="muted">{tr('Bis zu 12.000 Zeichen. Der Inhalt wird im eingerichteten Speicher für Anwendungsdaten abgelegt und bleibt nach der Anlage unverändert.')}</p>
      <label>{tr('Fällig am (optional)')}<input type="date" value={draft.due} disabled={busy} onChange={e=>setDraft({...draft,due:e.target.value})}/></label>
      <p className="muted">{tr('Bei einem Fehler bleiben deine Eingaben und dieselbe Anlagekennung für einen erneuten Versuch erhalten.')}</p>
      <div className="lc-actions"><button type="submit" disabled={busy||!draft.title.trim()}>{tr('Aufgabe speichern')}</button><button type="button" disabled={busy} onClick={()=>{if(!dirty||confirm(tr('Ungespeicherte Eingaben verwerfen? Eine bereits bestätigte Serveranlage bleibt erhalten.'))){setDraft(emptyTask());setCreating(false);setError('');}}}>{tr('Verwerfen')}</button></div>
    </form></section>:<div className="inbox-columns">
      <section className="panel inbox-list"><h2>{tr(trash?'Papierkorb':'Deine Aufgaben')}</h2>
        {!rows.length&&<p>{tr(trash?'Keine Aufgaben im Papierkorb.':'Noch keine persönlichen Inbox-Aufgaben.')}</p>}
        {rows.map(t=><button disabled={busy} className={'inbox-message'+(selected?.id===t.id?' active':'')} aria-pressed={selected?.id===t.id} key={t.id} onClick={()=>setSelected(t)}><strong>{t.title}</strong><span>{tr(t.state==='pending'?'Anlage unvollständig':t.done?'Erledigt':'Offen')}{t.due?' · '+t.due:''}</span></button>)}
        {next!==null&&<button disabled={busy} onClick={()=>void act(()=>load(trash,next))}>{tr('Mehr laden')}</button>}
        <p className="muted">{tr('Bis zu 500 Aufgaben einschließlich Papierkorb und begonnener Anlagen. Wiederholungen legen keine zweite Aufgabe an.')}</p>
      </section>
      <section className="panel inbox-reading" aria-label={tr('Aufgabendetails')}>
        {selected?<><h2>{selected.title}</h2><p role="status">{tr(selected.trashed?'Im Papierkorb':selected.state==='pending'?'Anlage unvollständig':selected.done?'Erledigt':'Offen')}</p>
          {selected.due&&<p>{tr('Fällig am')}: {selected.due}</p>}
          {selected.state==='pending'&&<p>{tr('Die Anlage wurde noch nicht abgeschlossen. Wiederhole den ursprünglichen Speichervorgang mit unveränderten Eingaben. Die Kennung bleibt reserviert.')}</p>}
          {reading?<p role="status">{tr('Aufgabeninhalt wird geladen …')}</p>:bodyError?<p className="error" role="alert">{tr(bodyError)} <button onClick={()=>setReload(v=>v+1)}>{tr('Erneut laden')}</button></p>:selected.state==='ready'&&<div className="inbox-body">{body||tr('Ohne weiteren Inhalt.')}</div>}
          <div className="lc-actions">{selected.state==='ready'&&!selected.trashed&&<button disabled={busy} onClick={()=>void act(()=>change({done:!selected.done}))}>{tr(selected.done?'Als offen markieren':'Als erledigt markieren')}</button>}
            <button disabled={busy} onClick={()=>{if(selected.trashed||confirm(tr('Diese Aufgabe in den Papierkorb verschieben? Inhalt und Fälligkeit bleiben erhalten.')))void act(()=>change({trashed:!selected.trashed}));}}>{tr(selected.trashed?'Wiederherstellen':'In den Papierkorb')}</button></div>
          <p className="muted">{tr('Aufgaben im Papierkorb bleiben erhalten und lassen sich wiederherstellen. Wiederherstellen führt nichts aus.')}</p>
        </>:<Empty icon={Mail} title={tr('Eine Aufgabe auswählen')} text={tr('Hier findest du Inhalt, Fälligkeit und Status deiner persönlichen Aufgabe.')}/>}</section>
    </div>}
  </section>;
}
