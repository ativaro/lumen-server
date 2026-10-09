import { VaultPage } from "./vault";
import { NotificationBell, Notifications } from "./notifications";
import { TaskCenter } from "./task-center";
import { Dictation } from "./dictation";
import { tr, useLanguage, LanguageSwitch } from "./i18n";
import { NativeSystem } from "./native-apps";
import { Media } from "./media";
import { Household } from "./household";
import { Inbox } from "./inbox";
import { Translate } from "./translate";
import { Projects } from "./projects";
import { ContextPicker, type Attachment } from "./context-picker";
import { Dashboard, AppCatalog } from "./dashboard";
import { Empty, PageTitle } from "./ui";
import type { PhotoNavigation } from "./photos";

import React, { useEffect, useState } from "react";
import { Answer, RecentConversations } from "./conversations";
import { createRoot } from "react-dom/client";
import {
  Sparkles,
  House,
  MessageCircle,
  ShieldCheck,
  Monitor,
  Settings,
  LogOut,
  ArrowUpRight,
  LoaderCircle,
  X,
  ChevronRight,
  Layers,
  Search,
  Grid2X2,
  Send,
} from "lucide-react";
import { api, setCsrf, Profile, Task } from "./api";
import { PersonaChoice } from "./persona";
import { Documents, Files, SettingsPage, Devices, Routines } from "./pages";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "./style.css";
const Photos = React.lazy(() => import("./photos"));
const Reader = React.lazy(() => import("./reader"));
const nav = [
  ["home", "Übersicht", House],
  ["apps", "Apps", Grid2X2],
  ["tasks", "Aufträge", MessageCircle],
  ["vault", "Vault", ShieldCheck],
  ["devices", "Geräte", Monitor],
] as const;
function Logo() {
  return <span className="brandmark" aria-hidden="true" />;
}
function Auth({ done }: { done: () => void }) {
  const [ready, setReady] = useState<boolean | null>(null),
    [invite, setInvite] = useState(false),
    [recover, setRecover] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    api("/status")
      .then((s) => setReady(s.ready))
      .catch((e) => setError(e.message));
  }, []);
  const registering = ready === false || invite;
  return (
    <main className="auth">
      <div className="auth-story">
        <Logo />
        <span className="eyebrow">LUMEN SERVER</span>
        <h1>
          {tr("Ein Zuhause.")}
          <br />
          {tr("Für alles,")}
          <br />
          {tr("was du vorhast.")}
        </h1>
        <p>
          {tr("Dein Wissen. Deine Geräte. Dein Lumen.")}
          <br />
          {tr("Verbunden auf deinem eigenen Server.")}
        </p>
        <div className="orbit">
          <Sparkles size={64} />
          <span />
          <span />
        </div>
      </div>
      <section className="auth-form">
        <LanguageSwitch />
        <span className="eyebrow">{tr("DEIN PERSÖNLICHER BEREICH")}</span>
        <h2>
          {ready === false
            ? tr("Willkommen zu Hause.")
            : invite
              ? tr("Schön, dass du da bist.")
              : tr("Willkommen zurück.")}
        </h2>
        <p>
          {registering
            ? tr("Lege dein Konto und deinen privaten Arbeitsraum an.")
            : tr("Melde dich an, um mit Lumen weiterzumachen.")}
        </p>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            const fields = Object.fromEntries(new FormData(e.currentTarget));
            try {
              await api(
                recover
                  ? "/auth/recover"
                  : ready === false
                    ? "/auth/setup"
                    : invite
                      ? "/auth/accept"
                      : "/auth/login",
                fields,
              );
              if (recover) {
                setRecover(false);
                setError(tr("Passwort erneuert. Bitte neu anmelden."));
              } else done();
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          {registering && (
            <>
              <label>
                {ready === false
                  ? tr("Einrichtungsschlüssel")
                  : tr("Einladungscode")}
                <input
                  name="token"
                  required
                  type="password"
                  autoComplete="off"
                />
              </label>
              <label>
                {tr("Dein Name")}
                <input
                  name="name"
                  required
                  maxLength={80}
                  autoComplete="name"
                />
              </label>
            </>
          )}
          <label>
            {tr("E-Mail")}
            <input name="email" type="email" required autoComplete="username" />
          </label>
          <label>
            {recover ? tr("Neues Passwort") : tr("Passwort")}
            <input
              name="password"
              type="password"
              required
              minLength={registering || recover ? 14 : 1}
              autoComplete={registering ? "new-password" : "current-password"}
            />
          </label>
          {!registering && (
            <label>
              {recover
                ? tr("Wiederherstellungscode")
                : tr("Zweiter Faktor (falls aktiviert)")}
              <input
                name="code"
                autoComplete="one-time-code"
                required={recover}
                placeholder={
                  recover
                    ? tr("Dein gespeicherter Wiederherstellungscode")
                    : tr("6-stelliger Code oder Wiederherstellungscode")
                }
              />
            </label>
          )}
          {registering && (
            <small>
              {tr("Mindestens 14 Zeichen. Ein längerer Satz funktioniert gut.")}
            </small>
          )}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <button className="primary wide" disabled={busy || ready === null}>
            {busy ? (
              <LoaderCircle className="spin" />
            ) : recover ? (
              tr("Passwort wiederherstellen")
            ) : registering ? (
              tr("Konto erstellen")
            ) : (
              tr("Anmelden")
            )}
            <ArrowUpRight size={18} />
          </button>
        </form>
        {ready && (
          <button
            className="text-button"
            onClick={() => {
              setInvite(!invite);
              setRecover(false);
            }}
          >
            {invite ? tr("Zur Anmeldung") : tr("Ich habe eine Einladung")}
          </button>
        )}
        <button
          className="text-button"
          onClick={() => {
            setRecover(!recover);
            setInvite(false);
          }}
        >
          {recover ? tr("Zur Anmeldung") : tr("Zugang wiederherstellen")}
        </button>
        <footer>
          <ShieldCheck size={16} />
          {tr("Dein Bereich ist nur für dich sichtbar.")}
        </footer>
      </section>
    </main>
  );
}
function App() {
  const [taskKind, setTaskKind] = useState("assistant");
  const [taskLimit, setTaskLimit] = useState(100);
  const [routineKind, setRoutineKind] = useState<string | undefined>();
  useLanguage();
  const [attachments, setAttachments] = useState<Attachment[]>([]);

  const [profile, setProfile] = useState<Profile | null>(null),
    [loading, setLoading] = useState(true),
    [space, setSpace] = useState(new URLSearchParams(location.search).get("workspace") ?? ""),
    [page, setPage] = useState(
      new URLSearchParams(location.search).has("device") ? "devices" : (["projects", "files", "note", "notifications", "photos", "settings"].includes(new URLSearchParams(location.search).get("app") ?? "") ? new URLSearchParams(location.search).get("app")! : "home"),
    ),
    [tasks, setTasks] = useState<Task[]>([]),
    [selected, setSelected] = useState<Task | null>(null),
    [prompt, setPrompt] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [unsaved, setUnsaved] = useState(false),
    [connected, setConnected] = useState(true),
    [workerReady, setWorkerReady] = useState(true),
    [matches, setMatches] = useState<
      { id: string; title: string; kind: string }[]
    >([]),
    [jump, setJump] = useState<{ id: string; kind: string } | null>(null);
  useEffect(() => {
    let active = true;
    if (!space || prompt.trim().length < 2) {
      setMatches([]);
      return;
    }
    const timer = setTimeout(
      () =>
        api(
          "/search?workspace=" +
            space +
            "&q=" +
            encodeURIComponent(prompt.trim().slice(0, 200)),
        )
          .then((rows) => {
            if (active) setMatches(rows);
          })
          .catch(() => {}),
      200,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [space, prompt]);
  useEffect(() => {
    setAttachments([]);
    setTaskLimit(100);
    setTaskKind("assistant");
  }, [space]);
  async function load() {
    try {
      const p = await api<Profile>("/me");
      setCsrf(p.user.csrf);
      setProfile(p);
      setSpace((s) =>
        p.workspaces.some((w) => w.id === s) ? s : p.workspaces[0].id,
      );
      const requestedTask=new URLSearchParams(location.search).get("task");
      const requestedDocument=new URLSearchParams(location.search).get("document");
      if (requestedDocument && /^[0-9a-f-]{36}$/i.test(requestedDocument)) {
        try {
          const doc=await api<{id:string;kind:string;workspace_id:string}>("/documents/"+requestedDocument);
          if (doc.kind === "note" || doc.kind === "memory") {
            setSpace(doc.workspace_id);setJump({id:doc.id,kind:doc.kind});setPage("note");
          }
        } catch(e) {setError((e as Error).message);}
      }
      if(requestedTask && /^[0-9a-f-]{36}$/i.test(requestedTask)) {
        try {
          const task=await api<Task>("/tasks/"+requestedTask);
          if(task.workspace_id)setSpace(task.workspace_id);
          setSelected(task);setPage("tasks");
        } catch(e) {setError((e as Error).message);}
      }
    } catch {
      setProfile(null);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    load();
  }, []);
  async function refresh() {
    if (space) {
      const rows = await api<Task[]>(
        "/tasks?workspace=" +
          space +
          "&include_dismissed=true&limit=" +
          taskLimit,
      );
      setTasks(rows);
      setSelected((s) => (s ? (rows.find((t) => t.id === s.id) ?? s) : null));
    }
  }
  useEffect(() => {
    let active = true;
    const poll = () =>
      Promise.all([
        api<Task[]>(
          "/tasks?workspace=" +
            space +
            "&include_dismissed=true&limit=" +
            taskLimit,
        ),
        api<{ worker: boolean }>("/health"),
        api<Profile>("/me"),
      ])
        .then(([rows, health, updatedProfile]) => {
          if (active) {
            setConnected(true);
            setProfile(updatedProfile);
            setWorkerReady(health.worker);
            setTasks(rows);
            setSelected((s) =>
              s ? (rows.find((t) => t.id === s.id) ?? s) : null,
            );
          }
        })
        .catch((e) => {
          if (active) {
            if (e.status === 401) {
              setProfile(null);
              setSpace("");
              setCsrf("");
              return;
            }
            setConnected(false);
            setError(e.message);
          }
        });
    if (space && profile) {
      poll();
      const events = new EventSource(
        "/api/events/stream?workspace=" + encodeURIComponent(space),
      );
      events.onmessage = () => poll();
      events.addEventListener("revoked", () => {
        events.close();
        poll();
      });
      const timer = setInterval(poll, 4000);
      return () => {
        active = false;
        clearInterval(timer);
        events.close();
      };
    }
  }, [space, profile?.user.id, taskLimit]);
  function go(next: string) {
    if (
      next !== page &&
      unsaved &&
      !confirm(tr("Ungespeicherte Änderungen verwerfen?"))
    )
      return;
    document
      .querySelector<HTMLDetailsElement>(".account-menu")
      ?.removeAttribute("open");
    setRoutineKind(undefined);
    setPage(next);
    setJump(null);
    setSelected(null);
    setError("");
  }
  async function submit(
    kind = "assistant",
    parent_id?: string,
    persona_choice?: string,
  ) {
    if (!prompt.trim() && kind === "assistant") return;
    setBusy(true);
    try {
      const t = await api<Task>("/tasks", {
        workspace_id: space,
        prompt: prompt.trim() || tr("Meine Notizen im Überblick"),
        kind,
        attachments: attachments.map(({ id, kind, revision, mode }) => ({
          id,
          kind,
          revision,
          mode,
        })),
        ...(parent_id ? { parent_id } : {}),
        ...(persona_choice !== undefined ? { persona_choice } : {}),
        idempotency_key: crypto.randomUUID(),
      });
      setPrompt("");
      setAttachments([]);
      setSelected(t);
      setPage("tasks");
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const action = async (fn: () => Promise<unknown>) => {
    try {
      setError("");
      await fn();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const photoNavigation = React.useMemo<{ current: PhotoNavigation | null }>(() => ({ current: null }), [profile?.user.id, space]);
  if (loading)
    return (
      <div className="loading">
        <Logo />
        <p>{tr("Lumen wird geladen …")}</p>
      </div>
    );
  if (!profile) return <Auth done={load} />;
  const current = profile.workspaces.find((w) => w.id === space)!;
  return (
    <div className={page === "settings" ? "shell settings-active" : "shell"}>
      <a href="#main-content" className="skip-link">
        {tr("Zum Inhalt")}
      </a>
      <header className="server-nav">
        <a
          className="brand"
          href="#"
          onClick={(e) => {
            e.preventDefault();
            go("home");
          }}
        >
          <Logo />
          <span>LUMEN SERVER</span>
        </a>
        <nav aria-label={tr("Hauptnavigation")}>
          {nav.map(([id, name]) => (
            <button
              key={id}
              aria-current={page === id ? "page" : undefined}
              className={page === id ? "active" : ""}
              onClick={() => go(id)}
            >
              {tr(name)}
            </button>
          ))}
        </nav>
        <div className="nav-tools">
          <LanguageSwitch />
          <NotificationBell open={()=>go("notifications")}/>
          <button
            aria-label={tr("Suchen")}
            title={tr("Suchen")}
            onClick={() => {
              go("home");
              requestAnimationFrame(() =>
                document
                  .querySelector<HTMLTextAreaElement>(".composer textarea")
                  ?.focus(),
              );
            }}
          >
            <Search size={21} />
          </button>
          <button
            aria-label={tr("Einstellungen")}
            title={tr("Einstellungen")}
            onClick={() => go("settings")}
          >
            <Settings size={21} />
          </button>
          <details className="account-menu">
            <summary aria-label={tr("Konto und Arbeitsraum")}>
              <span className="avatar">
                {profile.user.name.slice(0, 2).toUpperCase()}
              </span>
            </summary>
            <div className="account-popover">
              <strong>{profile.user.name}</strong>
              <small>{profile.user.email}</small>
              <label>
                {tr("Arbeitsraum")}
                <select
                  value={space}
                  onChange={(e) => {
                    if (
                      unsaved &&
                      !confirm(tr("Ungespeicherte Änderungen verwerfen?"))
                    )
                      return;
                    setSpace(e.target.value);
                    setSelected(null);
                  }}
                >
                  {profile.workspaces.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.title}
                    </option>
                  ))}
                </select>
              </label>
              <button className="text-button" onClick={() => go("spaces")}>
                <Layers size={16} />
                {tr("Arbeitsräume verwalten")}
              </button>
              <button
                className="text-button"
                onClick={() =>
                  action(async () => {
                    await api("/auth/logout", {});
                    setCsrf("");
                    setProfile(null);
                  })
                }
              >
                <LogOut size={16} />
                {tr("Abmelden")}
              </button>
            </div>
          </details>
        </div>
      </header>
      <div className="main">
        <main
          id="main-content"
          className={page === "home" ? "content dashboard-content" : page === "settings" ? "content settings-content" : "content"}
          key={space}
        >
          {error && (
            <div className="error notice" role="alert">
              {error}
              <button
                aria-label={tr("Meldung schließen")}
                onClick={() => setError("")}
              >
                <X size={16} />
              </button>
            </div>
          )}
          {page === "home" && (
            <Dashboard
              workspace={space}
              openNote={id => { go("note"); setJump({id, kind: "note"}); }}
              tasks={tasks.filter((t) => !t.dismissed)}
              connected={connected}
              workerReady={workerReady}
              go={go}
              selectTask={(t) => {
                go("tasks");
                setSelected(t);
              }}
            >
              <Composer
                workspace={space}
                attachments={attachments}
                setAttachments={setAttachments}
                prompt={prompt}
                setPrompt={setPrompt}
                busy={busy}
                submit={(choice) => submit("assistant", undefined, choice)}
              />
              {matches.length > 0 && (
                <div
                  className="search-results"
                  aria-label={tr("Suchergebnisse")}
                >
                  {matches.map((m) => (
                    <button
                      key={m.id}
                      onClick={() => {
                        go(m.kind === "file" ? "files" : "note");
                        setJump({ id: m.id, kind: m.kind });
                        setPrompt("");
                      }}
                    >
                      <span>
                        <strong>{m.title}</strong>
                        <small>
                          {m.kind === "file"
                            ? "Drive"
                            : m.kind === "memory"
                              ? tr("Erinnerung")
                              : tr("Notiz")}
                        </small>
                      </span>
                      <ChevronRight size={16} />
                    </button>
                  ))}
                </div>
              )}
              <RecentConversations
                workspace={space}
                open={(t) => {
                  go("tasks");
                  setSelected(t);
                }}
              />
            </Dashboard>
          )}
          {page === "apps" && (
            <>
              <PageTitle
                eyebrow={tr("DEIN LUMEN IM BROWSER")}
                title={tr("Deine Apps")}
              />
              <AppCatalog go={go} />
            </>
          )}
          {page === "tasks" && (
            <TaskCenter
              key={space}
              tasks={tasks}
              selected={selected}
              select={(task) => {
                setSelected(task);
                setTaskKind("assistant");
              }}
              refresh={refresh}
              writable={
                profile.workspaces.find((w) => w.id === space)?.role !==
                "reader"
              }
              userId={profile.user.id}
              openSource={go}
              newTask={() => {
                setSelected(null);
                setPrompt("");
                setAttachments([]);
                setTaskKind("assistant");
                requestAnimationFrame(() =>
                  document
                    .querySelector<HTMLTextAreaElement>(
                      ".task-compose textarea",
                    )
                    ?.focus(),
                );
              }}
              loadMore={
                tasks.length >= taskLimit && taskLimit < 500
                  ? () => setTaskLimit(taskLimit + 100)
                  : undefined
              }
            >
              {!selected && (
                <label>
                  {tr("Auftragsart")}
                  <select
                    value={taskKind}
                    onChange={(e) => setTaskKind(e.target.value)}
                  >
                    <option value="assistant">{tr("Auftrag an Lumen")}</option>
                    <option value="summary">
                      {tr("Notizbericht erstellen")}
                    </option>
                    {profile.workspaces.find((w) => w.id === space)
                      ?.private && (
                      <option value="backup_check">
                        {tr("Sicherungen prüfen")}
                      </option>
                    )}
                  </select>
                </label>
              )}
              <Composer
                workspace={space}
                initialPersona={
                  selected?.kind === "assistant" &&
                  selected.state === "completed"
                    ? selected.persona_choice
                    : ""
                }
                parent={
                  selected?.kind === "assistant" &&
                  selected.state === "completed"
                    ? selected.id
                    : undefined
                }
                attachments={attachments}
                setAttachments={setAttachments}
                prompt={prompt}
                setPrompt={setPrompt}
                busy={busy}
                label={tr(
                  selected ? "Folgeauftrag starten" : "Auftrag starten",
                )}
                submit={(choice) =>
                  submit(
                    selected ? "assistant" : taskKind,
                    selected?.kind === "assistant" &&
                      selected.state === "completed"
                      ? selected.id
                      : undefined,
                    choice,
                  )
                }
              />
            </TaskCenter>
          )}
          {page === "notifications" && <Notifications openTask={async(id,workspace)=>{
            const task=await api<Task>("/tasks/"+id);
            setSpace(workspace);
            if (task.watch_snapshot) go("home");
            else {setPage("tasks");setSelected(task);}
          }}/>}
          {page === "note" && (
            <Documents
              space={current}
              action={action}
              onDirty={setUnsaved}
              initial={jump}
            />
          )}
          {page === "files" && (
            <Files
              space={current}
              action={action}
              initialId={jump?.kind === "file" ? jump.id : undefined}
              openPhotos={(id) => { setJump({ id, kind: "photo" }); setPage("photos"); }}
              summarize={(attachment) => {
                go("home");
                setAttachments([attachment]);
                setPrompt(tr("Bitte fasse diese Datei zusammen."));
              }}
              openReader={(id) => {
                setJump({ id, kind: "reader" });
                setPage("reader");
              }}
            />
          )}
          {page === "photos" && <React.Suspense fallback={<p role="status">{tr("Fotos werden geladen …")}</p>}>
            <Photos key={profile.user.id + ":" + space} space={current} user={profile.user.id} navigation={photoNavigation}
              initialId={jump?.kind === "photo" ? jump.id : new URLSearchParams(location.search).get("photo") ?? undefined}
              openProject={id => { setJump({id, kind: "project"}); setPage("projects"); }}
              openDrive={(id) => { setJump(id ? { id, kind: "file" } : null); setPage("files"); }}
              openTask={(task) => { setSelected(task); setPage("tasks"); }} />
          </React.Suspense>}
          {page === "reader" && (
            <React.Suspense
              fallback={<p role="status">{tr("Reader wird geladen …")}</p>}
            >
              <Reader
                key={space}
                space={current}
                initialId={jump?.kind === "reader" ? jump.id : undefined}
                back={(id) => {
                  setJump(id ? { id, kind: "file" } : null);
                  setPage("files");
                }}
              />
            </React.Suspense>
          )}
          {page === "media" && (
            <Media
              key={space}
              space={current}
              admin={profile.user.admin}
              onDirty={setUnsaved}
              openTask={(task) => {
                setSelected(task);
                setPage("tasks");
              }}
            />
          )}
          {page === "inbox" && (
            <Inbox
              key={space}
              space={current}
              admin={profile.user.admin}
              onDirty={setUnsaved}
            />
          )}
          {page === "household" && (
            <Household
              key={space}
              space={current}
              onDirty={setUnsaved}
              routines={() => {
                setRoutineKind("household_check");
                setPage("routines");
              }}
            />
          )}
          {page === "translate" && (
            <Translate
              key={space}
              space={current}
              openTask={(task) => {
                setSelected(task);
                setPage("tasks");
              }}
            />
          )}
          {page === "projects" && (
            <Projects
              initialId={jump?.kind === "project" ? jump.id : undefined}
              openPhoto={id => { setJump({id, kind: "photo"}); setPage("photos"); }}
              openNote={id => { setJump({id, kind: "note"}); setPage("note"); }}
              key={current.id}
              profile={profile}
              space={current}
              onDirty={setUnsaved}
              reload={load}
              select={(id) => {
                setSpace(id);
                setSelected(null);
                setAttachments([]);
              }}
              go={go}
              openTask={(task) => {
                setSelected(task);
                setPage("tasks");
              }}
            />
          )}
          {page === "desktop-system" && <NativeSystem />}
          {page === "devices" && <Devices action={action} />}
          {(page === "vault" || page === "backups") && (
            <VaultPage
              dirty={setUnsaved}
              key={page}
              userId={profile.user.id}
              action={action}
              backups={page === "backups"}
            />
          )}
          {page === "routines" && (
            <Routines
              space={current}
              action={action}
              initialKind={routineKind}
            />
          )}
          {["settings", "spaces"].includes(page) && (
            <SettingsPage
              navigate={go}
              profile={profile}
              space={current}
              reload={load}
              action={action}
              spacesOnly={page === "spaces"}
              onDirty={setUnsaved}
            />
          )}
        </main>
        <footer className="statusbar">
          <span>
            <i className={connected && workerReady ? "dot" : "dot warning"} />
            {connected
              ? workerReady
                ? tr("Verbunden mit deinem Server")
                : tr("Auftragsdienst ist nicht bereit")
              : tr("Verbindung unterbrochen")}
          </span>
          <span>
            L U M E N <span className="footer-divider">|</span>
            {tr("Mehr Freiheit für deine Daten.")}
          </span>
        </footer>
      </div>
    </div>
  );
}
function Composer({
  workspace,
  label,
  parent,
  initialPersona = "",
  attachments,
  setAttachments,
  prompt,
  setPrompt,
  busy,
  submit,
}: {
  workspace: string;
  label?: string;
  parent?: string;
  initialPersona?: string;
  attachments: Attachment[];
  setAttachments: (value: Attachment[]) => void;
  prompt: string;
  setPrompt: (v: string) => void;
  busy: boolean;
  submit: (choice: string) => void;
}) {
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [personaChoice, setPersonaChoice] = useState(initialPersona);
  useEffect(() => {
    setPersonaChoice(initialPersona);
  }, [parent, workspace, initialPersona]);
  return (
    <>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && !voiceBusy) submit(personaChoice);
        }}
      >
        <Sparkles size={24} />
        <textarea
          aria-label={tr("Nachricht an Lumen")}
          placeholder={tr("Suchen oder Lumen fragen …")}
          rows={1}
          disabled={voiceBusy}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (
              e.key === "Enter" &&
              !e.shiftKey &&
              !e.nativeEvent.isComposing
            ) {
              e.preventDefault();
              if (!busy && !voiceBusy) submit(personaChoice);
            }
          }}
        />
        <span inert={voiceBusy}>
          <ContextPicker
            workspace={workspace}
            value={attachments}
            change={setAttachments}
          />
        </span>
        <Dictation
          workspace={workspace}
          attachments={attachments}
          parent={parent}
          disabled={busy}
          onBusy={setVoiceBusy}
          onText={(text) => {
            setPrompt((prompt ? prompt + "\n" : "") + text);
            requestAnimationFrame(() =>
              document
                .querySelector<HTMLTextAreaElement>(".composer textarea")
                ?.focus(),
            );
          }}
        />
        <button
          className="send"
          disabled={busy || voiceBusy || !prompt.trim()}
          aria-label={label || tr("Auftrag starten")}
        >
          {busy ? (
            <LoaderCircle className="spin" size={22} />
          ) : (
            <Send size={21} />
          )}
          {label}
        </button>
      </form>
      <PersonaChoice
        value={personaChoice}
        change={setPersonaChoice}
        disabled={busy || voiceBusy}
      />
    </>
  );
}
createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
