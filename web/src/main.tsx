import { readProgress } from "./running-answer";
import { setAccountZone } from "./account-zone.ts";
import {liveChanged, liveRefresh, liveStream} from "./live-refresh";
import {Loading} from "./loading";
import { desktopSessionApp, isDesktopApp, isDesktopPresentation, isMobilePresentation, readAppRoute, useAppHistory, useDesktopReferenceNavigation, useDesktopShare, type AppRoute } from "./app-routes";
import { refreshQueue } from "./refresh-queue";
import { invitationToken } from "./invitation-link";
import { useRestore } from "./server-restore";
import { recoveryCode, setupToken } from "./setup-link";
import { InstallationSetup } from "./installation-setup";
import { DeviceSetup, DeviceSetupLink } from "./device-setup";
import { AppIcon } from "./app-icon";
import { AppNavigation, serverApps as nav } from "./app-navigation";
import { accountLanguage, useAccountPreferences } from "./sync-preferences";
import { VaultPage } from "./vault";
import { VaultRequestPrompt } from "./vault-request-prompt";
import { clearCodeDrafts } from "./code-drafts";
import { NotificationBell, Notifications, type NoticeDraft } from "./notifications";
import { ChatRing } from "./chat-ring";
import { mayLeaveMeeting, stays } from "./meeting-keys";
import { ConversationPage, isConversation } from "./conversation-page";
import { LumenHalo } from "./lumen-halo";
import { TaskCenter } from "./task-center";
import {lockInboxOffline} from "./inbox-offline-store";
import { Media } from "./media";
import { Dictation } from "./dictation";
import { useLive, type LivePage } from "./live";
import { openSearch, Search } from "./search";
import { tr, useLanguage, LanguageSwitch, textsReady, browserLanguage, languageUser } from "./i18n";
import { NativeSystem } from "./native-apps";
import { Translate } from "./translate";
import type { ResourceKind } from "./project-collections";
import { ContextPicker, type Attachment } from "./context-picker";
import { Dashboard, AppCatalog, FirstSteps } from "./dashboard";
import { Empty, ErrorBoundary, later, PageTitle } from "./ui";
import type { PhotoNavigation } from "./photos";

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Answer, historyPath, RecentConversations } from "./conversations";
import { ConversationDelete } from "./conversation-delete";
import { ServiceQuestions } from "./service-question";
import { createRoot } from "react-dom/client";
import {
  Sparkles,
  House,
  MessageCircle,
  ShieldCheck,
  Settings,
  LogOut,
  ArrowUpRight,
  LoaderCircle,
  X,
  ChevronRight,
  Layers,
  Grid2X2,
  ArrowUp,
  Square,
} from "lucide-react";
import { changeAccount } from "./account-request";
import { startTurn, turnBody, api, csrf, serverConfigured, setCsrf, Profile, Task } from "./api";
import { keepApp } from "./app-offline";
import type { Shared } from "./chat-outbox";
import { forgetBrowser, renewBrowser } from "./web-push";
import { endSignedOut, forgetSignIn, noAnswer, remember, remembered, SessionAdmin, signingOut, unconfirmed } from "./signed-in";
import { PersonaChoice } from "./persona";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "./style.css";
import "./panorama.css";
import "./mobile-shell.css";
import "./appearance";
// An app whose code can be fetched ahead, and is waited for here: behind Suspense React holds code that has arrived
// for another 300 ms, so every first visit of an app stood that long for nothing.
function app<T extends React.ComponentType<any>>(load: () => Promise<{ default: T }>, label?: () => string) {
  let ready: T | undefined;
  const preload = () => load().then(module => { ready = module.default; return module; });
  // The browser remembers a file it could not fetch until the page is loaded again, whether that happened ahead or on
  // the click: `later` says so instead of leaving an empty page.
  const Late = later<React.ComponentType<any>>(preload);
  return Object.assign(function App(props: React.ComponentProps<T>) {
    // Chosen once per visit: another type while the app is open would mount it anew.
    const [Shown, show] = useState<React.ComponentType<any> | undefined>(() => ready);
    // Asked for while rendering: after it the page puts its pictures in, and the code would queue behind them.
    const [loading] = useState(() => ready ? undefined : preload().then(module => module.default, () => Late));
    useLayoutEffect(() => { void loading?.then(loaded => show(() => loaded)); }, []);
    return Shown ? <Shown {...props}/> : <Loading label={label?.()}/>;
  }, { preload });
}
const Photos = app(() => import("./photos"), () => tr("Fotos werden geladen …"));
const Reader = app(() => import("./reader"), () => tr("Reader wird geladen …"));
const CodeLibrary = app(() => import("./code-library").then(module => ({default: module.CodeLibrary})));
const Backups = app(() => import("./backups").then(module => ({default: module.Backups})));
const Household = app(() => import("./household").then(module => ({default: module.Household})));
const CalendarView = app(() => import("./calendar").then(module => ({default: module.CalendarView})));
const Inbox = app(() => import("./inbox").then(module => ({default: module.Inbox})));
const ProjectCollections = app(() => import("./project-collections").then(module => ({default: module.ProjectCollections})));
const Documents = app(() => import("./knowledge").then(module => ({default: module.Documents})));
const Files = app(() => import("./files").then(module => ({default: module.Files})));
const devicesSection = {kind: "settings", id: "devices"};
const SettingsPage = app(() => import("./settings").then(module => ({default: module.SettingsPage})));
const Routines = app(() => import("./pages").then(module => ({default: module.Routines})));
const Infrastructure = app(() => import("./infrastructure").then(module => ({default: module.Infrastructure})));
const Bookmarks = app(() => import("./bookmarks").then(module => ({default: module.Bookmarks})));
// Before the first chat shows: what the app around the page kept over its restart is back (nothing for a browser).
const Chat = app(() => import("./chat").then(async module => { await module.fromApp(); return {default: module.Chat}; }));
const Guest = app(() => import("./meeting-guest").then(module => ({default: module.Guest})));
const ShareIn = later(() => import("./share-in").then(module => ({default: module.ShareIn})));
// Loaded after the start page stands: it brings the words of the routines with it.
const Waiting = later(() => import("./today-waiting").then(module => ({default: module.Waiting})));
// Work that no first screen waits for runs once the browser has nothing else to do; the returned function cancels it.
function idle(run: () => void, within = 3000) {
  if (window.requestIdleCallback) { const id = window.requestIdleCallback(run, { timeout: within }); return () => window.cancelIdleCallback(id); }
  const id = setTimeout(run, 300);
  return () => clearTimeout(id);
}
function Logo() {
  return <AppIcon name="mark" size={32}/>;
}
function Auth({ done, token = "", setup = "", recovery = "", note }: { done: () => void; token?: string; setup?: string; recovery?: string; note?: React.ReactNode }) {
  const [ready, setReady] = useState<boolean | null>(null),
    [invite, setInvite] = useState(Boolean(token)),
    [recover, setRecover] = useState(Boolean(recovery)),
    // The code of a password link, gone from the form once it is used or left.
    [link, setLink] = useState(recovery),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useEffect(() => {
    serverConfigured()
      .then(setReady)
      .catch((e) => setError(e.message));
  }, []);
  const registering = ready === false || invite;
  const restore = useRestore(ready === false ? setup : "", () => setReady(true));
  return (
    <main className={ready === false ? "auth panorama installation-auth" : "auth"}>
      <div className="auth-story">
        <Logo />
        <span className="eyebrow">LUMEN SERVER</span>
        <h1>{ready === false ? tr("Lumen Server einrichten") : <>{tr("Ein Zuhause.")}<br/>{tr("Für alles,")}<br/>{tr("was du vorhast.")}</>}</h1>
        <p>
          {tr("Deine Ideen. Deine Geräte. Dein Lumen.")}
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
        {ready === false && restore.panel || <>
        <span className="eyebrow">{tr("DEIN PERSÖNLICHER BEREICH")}</span>
        <h2>
          {ready === false
            ? tr("Dein Administratorkonto")
            : invite
              ? tr("Schön, dass du da bist.")
              : recover
                ? tr("Neues Passwort festlegen")
                : tr("Willkommen zurück.")}
        </h2>
        <p>
          {ready === false && restore.choice
            ? tr("Lege dein persönliches Lumen-Konto an. Willst du eine Sicherung zurückholen, dann lege keines an.")
            : registering
            ? tr("Lege dein persönliches Lumen-Konto an.")
            : recover
              ? tr("Danach wirst du überall abgemeldet, verbundene Geräte werden getrennt, zweiter Faktor und alte Codes verfallen; dein Tresor behält seine eigene Passphrase.")
              : tr("Melde dich an, um mit Lumen weiterzumachen.")}
        </p>
        {note}
        {restore.notice}
        <DeviceSetupLink />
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
                setLink("");
                setRecover(false);
                setError(tr("Passwort erneuert. Bitte neu anmelden."));
              } else done();
            } catch (e) {
              // The server refuses a mistyped address and a dead link alike; the link stays for a second try.
              setError(recover && link && (e as { status?: number }).status === 403
                ? tr("Stimmt die E-Mail-Adresse? Dann ist der Link abgelaufen oder schon benutzt; lass dir einen neuen erzeugen.")
                : (e as Error).message);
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
                {ready === false && setup && <p role="status">{tr("Geschützter Einrichtungslink erkannt.")}</p>}
                <input
                  name="token"
                  defaultValue={ready === false ? setup : token}
                  required
                  type="password"
                  autoComplete="off"
                  hidden={ready === false && Boolean(setup)}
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
              autoComplete={registering || recover ? "new-password" : "current-password"}
            />
          </label>
          {recover && link ? <input type="hidden" name="code" value={link} /> : !registering && (
            <label key={recover ? "code" : "factor"}>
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
                    : tr("Code oder Wiederherstellungscode")
                }
              />
            </label>
          )}
          {(registering || recover) && (
            <small>
              {tr("Mindestens 14 Zeichen. Ein längerer Satz funktioniert gut.")}
            </small>
          )}
          {recover && !link && <small>{tr("Kein Code? Wer deinen Server betreut, kann dir einen Link für ein neues Passwort erzeugen.")}</small>}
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
        {ready === false && restore.choice}
        {ready && (
          <button
            className="text-button"
            onClick={() => {
              setInvite(!invite);
              setRecover(false);
              setLink("");
            }}
          >
            {invite ? tr("Zur Anmeldung") : tr("Ich habe eine Einladung")}
          </button>
        )}
        {ready !== false && <button
          className="text-button"
          onClick={() => {
            // Leaving the form of a password link drops the link; who is signed in is back in her app.
            if (recover && link) return done();
            setRecover(!recover);
            setInvite(false);
          }}
        >
          {recover ? tr("Zur Anmeldung") : tr("Zugang wiederherstellen")}
        </button>}
        </>}
        <footer>
          <ShieldCheck size={16} />
          {tr("Dein Bereich ist nur für dich sichtbar.")}
          <a href="/notices/SOURCE.txt" target="_blank" rel="noopener noreferrer">{tr("Quellcode")}</a>
        </footer>
      </section>
    </main>
  );
}

// A phone keyboard may resize only the visual viewport. Keep the focused field in the
// visible part of a scrolling panel even then. Leave pinch zoom and manual scrolling alone.
function usePhoneKeyboard() {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const narrow = matchMedia("(max-width: 760px)");
    const root = document.documentElement;
    let frame = 0;
    let height = innerHeight;
    const phone = () => narrow.matches && viewport.scale === 1;
    const visible = () => viewport.offsetTop + viewport.height;
    const show = (page = innerHeight) => {
      cancelAnimationFrame(frame);
      const field = document.activeElement;
      // Rich text (a note, a letter) stays where she reads: the browser follows the caret there.
      if (!phone() || !(field instanceof HTMLElement) || !field.matches("textarea, input")) return;
      frame = requestAnimationFrame(() => {
        if (field !== document.activeElement) return;
        const target = field.closest(".composer, .ch-input") ?? field;
        const rect = target.getBoundingClientRect();
        // A field taller than what is visible stays put as well, and one she scrolled away from stays away.
        if (rect.height > viewport.height || rect.bottom <= 0 || rect.top >= page) return;
        // "nearest" only considers the layout viewport. A keyboard can cover part of it.
        const covered = rect.bottom > visible() || rect.top < viewport.offsetTop;
        target.scrollIntoView({ block: covered ? "start" : "nearest" });
      });
    };
    // Only the viewport sets the height: focus moves between press and release of a tap, and the page must not.
    const resize = () => {
      if (phone() && visible() < innerHeight) root.style.setProperty("--visible-height", visible() + "px");
      else root.style.removeProperty("--visible-height");
      // A keyboard may take its room from the page itself: what lay in the page before it came is still wanted.
      const before = height;
      height = innerHeight;
      show(Math.max(before, height));
    };
    // Without a keyboard on screen a tap leaves the page where it is.
    const focus = () => { if (visible() < innerHeight) show(); };
    viewport.addEventListener("resize", resize);
    document.addEventListener("focusin", focus);
    return () => {
      viewport.removeEventListener("resize", resize);
      document.removeEventListener("focusin", focus);
      cancelAnimationFrame(frame);
      root.style.removeProperty("--visible-height");
    };
  }, []);
}

function App() {
  usePhoneKeyboard();
  const [desktop] = useState(isDesktopPresentation);
  const [mobile] = useState(isMobilePresentation);
  // Unread chat messages, as the last read of the chat list said (`chat.tsx`).
  const [unreadChats, setUnreadChats] = useState(0);
  useEffect(() => {
    const told = (event: Event) => setUnreadChats((event as CustomEvent<number>).detail);
    window.addEventListener("lumen-unread", told);
    return () => window.removeEventListener("lumen-unread", told);
  }, []);
  const [ownerSetup, setOwnerSetup] = useState(() => desktop ? "" : setupToken(location.hash));
  useEffect(() => {
    if (desktop) return;
    function captureSetup() {
      const value = setupToken(location.hash);
      if (value) setOwnerSetup(value);
      if (new URLSearchParams(location.hash.slice(1)).has("setup")) history.replaceState(history.state, "", location.pathname + location.search);
    }
    captureSetup();
    window.addEventListener("hashchange", captureSetup);
    return () => window.removeEventListener("hashchange", captureSetup);
  }, [desktop]);
  const [pendingInvitation, setPendingInvitation] = useState(() => desktop ? "" : invitationToken(location.hash));
  const [passwordLink, setPasswordLink] = useState(() => desktop ? "" : recoveryCode(location.hash));
  useEffect(() => {
    if (desktop) return;
    function captureInvitation() {
      const token = invitationToken(location.hash);
      if (token) setPendingInvitation(token);
      const code = recoveryCode(location.hash);
      if (code) setPasswordLink(code);
      const fragment = new URLSearchParams(location.hash.slice(1));
      if (fragment.has("invite") || fragment.has("recover")) {
        history.replaceState(history.state, "", location.pathname + location.search);
      }
    }
    captureInvitation();
    window.addEventListener("hashchange", captureInvitation);
    return () => window.removeEventListener("hashchange", captureInvitation);
  }, [desktop]);
  const conversationVersionRef = useRef(0);
  const [unlockedVault, setUnlockedVault] = useState<string | null>(null);
  const [conversationVersion, setConversationVersion] = useState(0);
  const [conversationListVersion, setConversationListVersion] = useState(0);
  const [conversationToDelete, setConversationToDelete] = useState<Task | null>(null);
  const [photoRevision, setPhotoRevision] = useState(0);
  const [photoContentRevision, setPhotoContentRevision] = useState(0);
  const [photoReadyUser, setPhotoReadyUser] = useState("");
  const photoReady = useRef("");
  const [taskLimit, setTaskLimit] = useState(50);
  useLanguage();
  const [attachments, setAttachments] = useState<Attachment[]>([]);

  const [profile, setProfile] = useState<Profile | null>(null),
    [loading, setLoading] = useState(true),
    [page, setPage] = useState(readAppRoute().page),
    [tasks, setTasks] = useState<Task[]>([]),
    [selected, setSelected] = useState<Task | null>(null),
    [prompt, setPrompt] = useState(""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [unsaved, markUnsaved] = useState(false),
    // The chat whose menu asked for a routine on its messages, until the routines page has taken it.
    [watching, setWatching] = useState(""),
    [connected, setConnected] = useState(true),
    [mobileLive, setMobileLive] = useState<"connecting" | "connected" | "disconnected">("connecting"),
    [workerReady, setWorkerReady] = useState(true),
    [matches, setMatches] = useState<
      { id: string; title: string; kind: string }[]
    >([]),
    // Opening the Infrastruktur app anew, e.g. at a Mitteilung of a Bestand someone shares.
    [infraVisit, setInfraVisit] = useState(0),
    [jump, setJump] = useState<{ id: string; kind: string; run?:string; task?:string;meeting?:string;revision?:number;occurrence?:string;offset?:number } | null>(readAppRoute().jump);
  // What a view reports, also before React has drawn it: the question before a reload must not lag behind the field.
  const unsavedNow = useRef(false);
  const setUnsaved = useCallback((value: boolean) => { unsavedNow.current = value; markUnsaved(value); }, []);
  const [referenceRevision, setReferenceRevision] = useState(0);
  const taskListVisible = page === "tasks";
  const [readerReturn, setReaderReturn] = useState<AppRoute | null>(null);
  // On the phone a card or a link of a chat takes the place of the chat: the way back to the one she was in.
  const openChat = useRef(""), lastPage = useRef(page);
  const [chatReturn, setChatReturn] = useState("");
  useEffect(() => {
    if (page === "chat") setChatReturn("");
    else if (mobile && lastPage.current === "chat") setChatReturn(openChat.current);
    lastPage.current = page;
  }, [page]);
  const selectedRef=useRef(selected);selectedRef.current=selected;
  const routeJump = page === "conversations" && selected && isConversation(selected)
    ? {kind:"conversation", id:selected.id} : jump;
  const switchingConversation = (next: AppRoute) =>
    next.page === "conversations" && (next.jump?.id ?? null) !== (selected?.id ?? (page === "conversations" ? jump?.id : null) ?? null);
  useAppHistory({ page, jump:routeJump }, Boolean(profile) && !loading, next => {
    if(next.page==='reader'&&page!=='reader')setReaderReturn(['conversations','translate'].includes(page)?{page,jump}:null);
    else if(next.page!=='reader')setReaderReturn(null);
    const switching = switchingConversation(next);
    if (switching || (page === "conversations" && busy)) {
      setConversationVersion(++conversationVersionRef.current);
      setBusy(false);
    }
    if (switching) {
      setSelected(null); setPrompt(""); setAttachments([]); setError("");
    }
    setPage(next.page); setJump(next.jump?.kind === "conversation" && !switching ? null : next.jump);
  }, (next, link) => (!link || next.page === "chat" || mayLeaveMeeting()) && (((page === "settings" || page === "devices") && next.page === page) ||
    (!switchingConversation(next) && !unsaved && ["conversations", "reader", "translate", "note", "memory"].includes(page) && ["conversations", "reader", "translate", "note", "memory"].includes(next.page)) ||
    ((page === "settings" || next.page === "settings") && !switchingConversation(next) && !unsaved) ||
    !(unsaved || prompt.trim() || attachments.length) || confirm(tr("Ungespeicherte Änderungen verwerfen?"))) || stays(), !desktop);
  // What was typed or chosen and is not saved goes with the page: the browser asks first, whoever reloads it, also the
  // note that stands for a part that could not be fetched (`later`). The code library asks for itself, and keeps its
  // drafts over the reload it offers after an update.
  const typed = useRef<() => boolean>(() => false);
  typed.current = () => (unsavedNow.current && page !== "code") || Boolean(prompt.trim()) || attachments.length > 0;
  useEffect(() => {
    const stay = (event: BeforeUnloadEvent) => { if (typed.current()) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", stay);
    return () => window.removeEventListener("beforeunload", stay);
  }, []);
  useDesktopReferenceNavigation(profile?.user.desktop_app, desktop && Boolean(profile) && !loading && connected, next => {
    if (next.page !== page || profile?.user.desktop_app !== desktopSessionApp(page)) return false;
    const note = page === "note" ? document.querySelector<HTMLElement>(".knowledge-editor") : null;
    if (page === "note" && document.querySelector('[data-lumen-notes-busy="true"]')) return null;
    if (note?.dataset.documentId === next.jump?.id) return true;
    if (unsaved && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return false;
    setJump(next.jump); setReferenceRevision(value => value + 1); return true;
  });
  useAccountPreferences(desktop || mobile ? undefined : profile?.user.id);
  // What another app shared with Lumen waits on this device until the signed-in person has said where it goes.
  const [shared, setShared] = useState<Shared>();
  useEffect(() => {
    setShared(undefined);
    if (!profile || desktop || mobile) return;
    let current = true;
    void import("./chat-outbox").then(module => module.takeShared(profile.user.id)).then(found => { if (current) setShared(found); }).catch(() => undefined);
    return () => { current = false; };
  }, [profile?.user.id]);
  // In the chat window of Lumen Desktop it comes from the computer's own files, stays in this page only, and what comes
  // while the question is still open goes after what waits there. Its hook stands whenever the one above does, on any
  // page: the window takes the one without the other for an older Server.
  useDesktopShare(desktop && profile?.user.desktop_app === "chat" && !loading && connected,
    share => setShared(old => old ? { text: [old.text, share.text].filter(Boolean).join("\n"), files: [...old.files, ...share.files] } : share));
  // The share ended before it reached this device (`public/sw.js`, `deploy/Caddyfile`): said once.
  const [missed, setMissed] = useState(() => new URLSearchParams(location.search).get("share") === "failed");
  useEffect(() => {
    const url = new URL(location.href);
    if (!url.searchParams.has("share")) return;
    url.searchParams.delete("share");
    history.replaceState(history.state, "", url);
  }, []);
  useEffect(() => {
    let active = true;
    if (!profile || selected?.project_context || prompt.trim().length < 2) {
      setMatches([]);
      return;
    }
    const timer = setTimeout(
      () =>
        api<{ groups: { app: string; hits: { id: string; title: string }[] }[] }>(
          "/search?app=note,memory,file&q=" +
            encodeURIComponent(prompt.trim().slice(0, 200)),
        )
          .then((found) => {
            if (active) setMatches(found.groups.flatMap(group => group.hits.slice(0, 3).map(hit => ({ id: hit.id, title: hit.title, kind: group.app }))));
          })
          .catch(() => {}),
      200,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [profile?.user.id, prompt, selected?.project_context?.id]);
  // Before the next paint: what this component holds of one account never shows under another.
  useLayoutEffect(() => {
    setAttachments([]);
    setSelected(null);
    setPrompt("");
    setConversationToDelete(null);
    setTaskLimit(50);
    setTasks([]);
    setMatches([]);
  }, [profile?.user.id]);
  // The code of the apps is fetched while the browser has nothing else to do, one at a time, so that the first visit
  // of an app waits for its data only.
  const signedIn = Boolean(profile);
  useEffect(() => {
    if (!signedIn || desktop || mobile) return;
    let stopped = false;
    const rest = [Documents, Files, ProjectCollections, Inbox, CodeLibrary, Bookmarks, Photos, Chat, Infrastructure, Backups, SettingsPage];
    const next = () => { const view = rest.shift(); if (view && !stopped && navigator.onLine) void view.preload().then(() => idle(next), () => {}); };
    idle(next);
    return () => { stopped = true; };
  }, [signedIn, desktop, mobile]);
  // Lumen's own files go to the device, so that it opens without a connection; once the page has settled.
  useEffect(() => {
    if (!signedIn || desktop || mobile) return;
    const timer = setTimeout(() => void keepApp().catch(() => undefined), 3000);
    return () => clearTimeout(timer);
  }, [signedIn, desktop, mobile]);
  // Mitteilungen she switched on in this browser go on under the session of now; anyone else's end here.
  useEffect(() => {
    if (signedIn && !desktop && !mobile) void renewBrowser().catch(() => undefined);
  }, [profile?.user.id, desktop, mobile]);
  // Signed out in another tab without a connection: this one is signed out too.
  useEffect(() => {
    const left = (event: StorageEvent) => { if (event.key === signingOut && event.newValue) { setCsrf(""); setProfile(null); } };
    window.addEventListener("storage", left);
    return () => window.removeEventListener("storage", left);
  }, []);
  const linkedConversation = (page === "conversations" && jump?.kind === "conversation" || page === "tasks" && jump?.kind === "task") ? jump.id : undefined;
  const [failedConversationLink, setFailedConversationLink] = useState<string>();
  useEffect(() => {
    setFailedConversationLink(undefined);
    if (!profile || desktop || !linkedConversation || selectedRef.current?.id === linkedConversation) return;
    const controller = new AbortController();
    // The earlier turns are read beside the linked one, so the conversation opens in one piece.
    const history = api(historyPath(linkedConversation), undefined, undefined, controller.signal).catch(() => undefined);
    api<Task>("/tasks/"+linkedConversation, undefined, undefined, controller.signal).then(async task => {
      await history;
      if (controller.signal.aborted) return;
      setSelected(task);
      if (isConversation(task)) setJump(null);
      else { setPage("tasks"); setJump({kind:"task", id:task.id}); }
    }).catch((e: Error) => {
      if (controller.signal.aborted) return;
      setFailedConversationLink(linkedConversation);
      setError(e.message);
    });
    return () => controller.abort();
  }, [linkedConversation, profile?.user.id, desktop]);
  // The selected task is read as itself: a row of the list is no task (a phone's carries only a few fields).
  async function refreshSelection(signal?:AbortSignal) {
    const previous=selectedRef.current;
    if(!previous)return;
    try {
      const fresh=await api<Task>("/tasks/"+previous.id,undefined,undefined,signal);
      if(!signal?.aborted)setSelected(current=>current===previous?fresh:current);
    } catch(e) {
      if(!signal?.aborted&&[403,404].includes((e as {status:number}).status)) {
        if(selectedRef.current!==previous)return;
        setSelected(current=>current===previous?null:current);
        setError(tr("Dieser Auftrag ist nicht mehr verfügbar oder freigegeben."));
      } else {
        // A previous permission decision cannot keep a source visible after a failed refresh.
        if (!signal?.aborted && (previous.parts?.length || previous.delegated_by))
          setSelected(current => current === previous ? { ...previous, quellen: undefined,
            parts: previous.parts?.map(part => ({ ...part, quellen: undefined })) } : current);
        throw e;
      }
    }
  }
  useEffect(()=>{lockInboxOffline();},[profile?.user.id]);
  // What was written in Chat without a connection goes once Lumen is open again, whichever app shows.
  useEffect(() => {
    if (!profile || desktop || mobile) return;
    return idle(() => void import("./chat").then(chat => chat.resume(profile.user.id)), 1000);
  }, [profile?.user.id]);
  const [inboxOfflineFallback,setInboxOfflineFallback]=useState(false);
  // The server says this person is not signed in here any more: what was kept to open without a connection goes.
  async function dropKept(owner = remembered()?.user.id) {
    if (!owner || desktop || mobile) return;
    // The copy first: cut off by a reload, the next look at the sign-in does this again.
    await (await import("./chat")).forgetCopy(owner);
    forgetSignIn(owner);
  }
  const loadRequest = useRef<AbortController>(undefined);
  // The profile the page has just read from the server (not one it kept) until its live connection has first answered:
  // see the first two checks below.
  const justRead = useRef<Profile>(undefined);
  async function load() {
    loadRequest.current?.abort();
    const {signal} = loadRequest.current = new AbortController();
    // Only a browser opens without a connection; the desktop and the phone host this page their own way.
    const keeps = !desktop && !mobile;
    try {
      if (keeps) await endSignedOut();
      // With something to show meanwhile, a server that does not answer is not waited for long.
      const p = await api<Profile>("/me", undefined, undefined, keeps && remembered() ? AbortSignal.timeout(4000) : undefined);
      if (signal.aborted) return;
      if (desktop && (!p.user.desktop_app || p.user.desktop_app !== desktopSessionApp(readAppRoute().page))) {
        setProfile(null); setCsrf(""); return;
      }
      setInboxOfflineFallback(false);
      setCsrf(p.user.csrf, p.user.id);
      // Her zone is her device's until she chooses one. Said before the page is built, so that no form reads "UTC" and
      // saves it back. Refused or no answer: the next start says it again.
      if (keeps) languageUser(p.user.id);
      const [, reported] = await Promise.all([
        keeps && accountLanguage(signal),
        (p.time_zone_missing || p.language_missing || p.text_languages_missing) && api<{timezone: string}>("/me/timezone", {
          timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
          language: p.language_missing ? browserLanguage : undefined,
          text_language: p.text_languages_missing ? navigator.language : undefined,
        }, "PUT", AbortSignal.any([signal, AbortSignal.timeout(4000)])).catch(() => undefined),
      ]);
      if (reported && reported.timezone) p.time_zone = reported.timezone;
      if (signal.aborted) return;
      if (profile && profile.user.id !== p.user.id) setSelected(null);
      setAccountZone(p.time_zone);
      justRead.current = p;
      setProfile(p);
      if (keeps && !p.installation_pending) remember(p);
      if (desktop) return;
      const requestedTask=new URLSearchParams(location.search).get("task");
      const requestedDocument=new URLSearchParams(location.search).get("document");
      if (requestedDocument && /^[0-9a-f-]{36}$/i.test(requestedDocument)) {
        try {
          const doc=await api<{id:string;kind:string}>("/documents/"+requestedDocument);
          if (doc.kind === "note" || doc.kind === "memory") {
            setJump({id:doc.id,kind:doc.kind});setPage(doc.kind === "memory" ? "memory" : "note");
          }
        } catch(e) {setError((e as Error).message);}
      }
      if(readAppRoute().page !== "conversations" && requestedTask && /^[0-9a-f-]{36}$/i.test(requestedTask)) {
        try {
          const task=await api<Task>("/tasks/"+requestedTask);
          setSelected(task);setPage(isConversation(task) && new URLSearchParams(location.search).get("app") !== "tasks" ? "conversations" : "tasks");
        } catch(e) {setError((e as Error).message);}
      }
    } catch(e) {
      if (signal.aborted) return;
      const last = keeps && noAnswer(e) && !localStorage.getItem(signingOut) ? remembered() : null;
      if (last) {
        // Without a connection Lumen opens as whoever is signed in here, with what Chat keeps on this device.
        await import("./chat").then(chat => chat.fromDevice(last.user.id)).catch(() => undefined);
        if (signal.aborted) return;
        languageUser(last.user.id); setCsrf(last.user.csrf, last.user.id); setAccountZone(last.time_zone); setConnected(false); setProfile(last);
        if (["conversations", "home"].includes(readAppRoute().page)) { setPage("chat"); setJump(null); }
        return;
      }
      if ((e as {status?:number}).status === 401) await dropKept().catch(() => undefined);
      setCsrf("");
      setInboxOfflineFallback(![401,403].includes((e as {status?:number}).status||0));
      setProfile(null);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }
  useEffect(() => {
    load();
    return () => loadRequest.current?.abort();
  }, []);
  async function refresh() {
    if (profile) {
      const rows = taskListVisible ? await api<Task[]>(
        "/tasks?include_dismissed=true&limit=" +
          taskLimit,
      ) : [];
      if (taskListVisible) setTasks(rows);
      await refreshSelection();
    }
  }
  useEffect(() => {
    if ((!mobile && !desktop) || !profile) return;
    let active = true;
    const controller = new AbortController();
    let photoTimer: ReturnType<typeof setTimeout> | undefined;
    let photoAccessChanged = false;
    let photoSince = 0;
    const grantKey = (value: unknown) => Array.isArray(value) && value.every(area => typeof area === "string")
      ? JSON.stringify([...new Set(value)].sort()) : undefined;
    const grants = grantKey(profile.user.capabilities);
    let live = false;
    setMobileLive("connecting");
    const ended = () => {
      if (!active) return;
      active = false;
      controller.abort(); clearTimeout(photoTimer);
      liveChanged(false); setConnected(false); setProfile(null); setCsrf("");
    };
    const updates = refreshQueue(async () => {
      try {
        const value = await api<Profile>("/me", undefined, undefined, controller.signal);
        if (!active) return;
        if (value.user.id !== profile.user.id || grants === undefined || grantKey(value.user.capabilities) !== grants) { ended(); return; }
        if (page === "tasks") {
          const rows = await api<Task[]>("/tasks?include_dismissed=true&limit=" + taskLimit, undefined, undefined, controller.signal);
          if (!active) return;
          setTasks(rows);
        }
        // Also the open conversation: a decision there lets the task go on.
        await refreshSelection(controller.signal);
        if (active) { setAccountZone(value.time_zone); setProfile(value); setConnected(true); }
      } catch (e) {
        if (!active) return;
        if ([401, 403].includes((e as {status?: number}).status || 0)) ended();
        else setConnected(false);
      }
    });
    const refreshPhotos = (accessChanged = true) => {
      if (!active) return;
      photoAccessChanged ||= accessChanged;
      clearTimeout(photoTimer);
      // Waits for a burst to end, but not for a whole upload: what has arrived shows every few seconds.
      photoSince ||= Date.now();
      photoTimer = setTimeout(() => {
        photoSince = 0;
        if (!active) return;
        if (photoAccessChanged) setPhotoRevision(n => n + 1);
        else setPhotoContentRevision(n => n + 1);
        photoAccessChanged = false;
      }, Math.min(250, Math.max(0, photoSince + 4000 - Date.now())));
    };
    // Mobile uses opaque, permission-filtered invalidations, never the global feed.
    const events = liveStream(desktop ? "/api/desktop/events/stream" : "/api/mobile/events/stream", events => {
      events.addEventListener("ready", message => {
        try {
          if (grants === undefined || grantKey(JSON.parse((message as MessageEvent).data).areas) !== grants) { events.close(); ended(); return; }
        } catch { events.close(); ended(); return; }
        if (active) { live = true; liveChanged(true); setMobileLive("connected"); updates.request(); }
      });
      events.addEventListener("invalidate", message => {
        try {
          const event = JSON.parse((message as MessageEvent).data);
          liveChanged(true, event.kind);
          // A new file or folder and a changed photo take no one's access away: the list is read anew, its pictures stay.
          if (["photos", "drive"].includes(event.area)) refreshPhotos(!["file.created", "folder.created"].includes(event.kind) && !(event.area === "photos" && event.kind === "photos.changed"));
        } catch { /* Invalid frames cannot grant access; ordinary reads still check it. */ }
        updates.request();
      });
      events.addEventListener("reset", () => { liveChanged(true, "reset"); refreshPhotos(); updates.request(); });
      // Stop displaying cached protected content before a new native access revision.
      for (const name of ["permissions", "revoked"]) events.addEventListener(name, () => { events.close(); ended(); });
      events.onerror = () => { if (active) { live = false; liveChanged(false); setMobileLive("disconnected"); } };
    });
    updates.request();
    const timer = setInterval(() => { if (!live) updates.request(); }, 4000);
    return () => {
      active = false; liveChanged(false); events.close(); updates.dispose(); controller.abort();
      clearInterval(timer); clearTimeout(photoTimer);
    };
  }, [mobile, desktop, profile?.user.id, page, taskLimit]);
  const refreshStatus = useRef<() => void>(undefined);
  useEffect(() => {
    if (page === "settings" || page === "devices") refreshStatus.current?.();
  }, [page]);
  useEffect(() => {
    if (desktop || mobile) return;
    if (!profile) {
      photoReady.current = "";
      setPhotoReadyUser("");
      return;
    }
    let active = true;
    const controller = new AbortController();
    let events: ReturnType<typeof liveStream>;
    let live = false;
    let photoTimer: ReturnType<typeof setTimeout> | undefined;
    let photoAccessChanged = false;
    let photoSince = 0;
    const ended = () => {
      if (!active) return;
      active = false;
      controller.abort(); events.close(); clearTimeout(photoTimer);
      updates.dispose(); selectionUpdates.dispose(); statusUpdates.dispose();
      setConnected(false); setProfile(null); setCsrf("");
      void dropKept(profile.user.id).catch(() => undefined);
    };
    const failed = (e: {status?: number}) => {
      if (!active) return;
      if (e.status === 401) ended();
      else setConnected(false);
    };
    // The visible answer must not wait for the task list, health, or profile reads.
    const selectionUpdates = refreshQueue(() => refreshSelection(controller.signal).catch(failed));
    const updates = refreshQueue(() => {
      if (!taskListVisible) return Promise.resolve();
      return api<Task[]>(
          "/tasks?include_dismissed=true&limit=" +
            taskLimit,
          undefined, undefined, controller.signal,
        ).then(rows => { if (active) setTasks(rows); }).catch(failed);
    });
    let revision = 0;
    // A profile just read from the server is not read again by the first two checks, the one when the page opens and the
    // one when its live connection opens a moment later. Every later one reads it: a change of app, coming back to the tab.
    let skips = justRead.current === profile ? 2 : 0;
    const opened = () => { if (justRead.current === profile) justRead.current = undefined; };
    const clearRole = () => setProfile(current => current && unconfirmed(current));
    const statusUpdates = refreshQueue(() => {
      const started = revision;
      const reading = skips === 0;
      if (!reading) skips--;
      const requests = [
        api<{ worker: boolean }>("/health", undefined, undefined, controller.signal)
          .then(health => { if (active) setWorkerReady(health.worker); })
          .catch(e => { failed(e); throw e; }),
        ...(reading ? [api<Profile>("/me", undefined, undefined, controller.signal)
          .then(updatedProfile => {
            if (!active || started !== revision) return;
            if (updatedProfile.user.id !== profile.user.id || updatedProfile.user.csrf !== profile.user.csrf ||
                updatedProfile.user.device_id !== profile.user.device_id ||
                updatedProfile.user.desktop_app !== profile.user.desktop_app) { ended(); return; }
            setCsrf(updatedProfile.user.csrf, updatedProfile.user.id);
            setAccountZone(updatedProfile.time_zone);
            setProfile(updatedProfile);
            if (!updatedProfile.installation_pending) remember(updatedProfile);
          }).catch(e => {
            if (!active || started !== revision) return;
            if (e.status === 401) ended();
            // No answer says nothing about her role: the card that follows an update stays while the server is closed.
            else if (!noAnswer(e)) clearRole();
            throw e;
          })] : []),
      ];
      return Promise.all(requests).then(() => { if (active) setConnected(true); }).catch(failed)
        // A failed request must not release the queue while its siblings still run.
        .finally(() => Promise.allSettled(requests));
    });
    // A read begun before a denial or before returning to this tab must not restore old access.
    const recheck = () => {
      revision++; skips = 0;
      statusUpdates.request(true);
    };
    // The open run is read again too: finished behind her back, it counts as seen once she is back.
    const visible = () => { if (!document.hidden) { recheck(); selectionUpdates.request(); } };
    // A denial takes the role away until /me has answered. Where /me then still calls her an administrator, the page
    // comes back once and reads again; a further denial only asks /me, so that its message stays instead of going round.
    let withdrawn = false;
    const denied = (event: Event) => {
      if ((event as CustomEvent<number>).detail === 401) { ended(); return; }
      if (!withdrawn) { withdrawn = true; clearRole(); }
      recheck();
    };
    if (profile) {
      refreshStatus.current = recheck;
      window.addEventListener("focus", recheck);
      document.addEventListener("visibilitychange", visible);
      window.addEventListener("lumen-management-denied", denied);
      updates.request(); selectionUpdates.request(); statusUpdates.request();
      const refreshPhotos = (accessChanged = true) => {
        if (!active) return;
        photoAccessChanged ||= accessChanged;
        clearTimeout(photoTimer);
        photoSince ||= Date.now();
        photoTimer = setTimeout(() => {
          photoSince = 0;
          if (!active) return;
          if (photoAccessChanged) { setPhotoRevision(n => n + 1); window.dispatchEvent(new Event("lumen-photo-settings")); }
          else setPhotoContentRevision(n => n + 1);
          photoAccessChanged = false;
        }, Math.min(250, Math.max(0, photoSince + 4000 - Date.now())));
      };
      // The short read rechecks this task, but changes to a part or its sources still need the full read.
      const hasParts = (task: Task) => task.parts?.length || task.delegated_by || task.waits_for_part;
      const checkSources = () => {
        const task = selectedRef.current;
        if (live && task && (hasParts(task) || task.state === "running")) selectionUpdates.request();
      };
      let sourceTimer = setInterval(checkSources, 4000);
      events = liveStream("/api/events/stream?tail=true", events => {
        events.onmessage = message => {
          try {
            const event = JSON.parse(message.data);
            if (event.kind === "task.changed" && event.payload?.progress === true) {
              // The list shows title, state, origin and creation time, never the running answer.
              const id = event.payload.id;
              readProgress(id, {
                created: event.created,
                checked() {
                  const task = selectedRef.current;
                  if (!active || !task || task.id !== id || hasParts(task)) return;
                  clearInterval(sourceTimer);
                  sourceTimer = setInterval(checkSources, 4000);
                },
                refresh() {
                  if (!active) return;
                  liveChanged(true, event.kind);
                  updates.request();
                  if (selectedRef.current?.id === id) selectionUpdates.request(true);
                },
              });
              return;
            }
            liveChanged(true, event.kind);
            if (typeof event.kind !== "string") return;
            if (event.kind.startsWith("task.")) {
              updates.request();
              // A finished answer unlocks "Send": it is read at once, not after the pause of the last read.
              const task = selectedRef.current;
              if (task && (event.payload?.id === task.id || task.parts?.some(part => part.id === event.payload?.id)))
                selectionUpdates.request(event.kind === "task.completed");
            }
            // A finished answer of a project conversation is listed as a source from then on.
            if (event.kind === "project.changed" || event.kind === "task.completed" || /^(file|folder)\./.test(event.kind) || event.kind === "drive.share_changed") window.dispatchEvent(new Event("lumen-project-files"));
            if (["photos.changed", "file.created", "folder.created"].includes(event.kind)) refreshPhotos(false);
            else if (event.kind.startsWith("file.") || event.kind.startsWith("folder.") || event.kind === "photos.settings" || event.kind === "drive.share_changed") refreshPhotos();
          } catch { /* A malformed event must not interrupt the existing status polling. */ }
        };
        // Take the first photo snapshot after the live cursor, without discarding its images.
        const initialPhotos = () => {
          if (!active) return;
          photoReady.current = profile.user.id;
          setPhotoReadyUser(profile.user.id);
        };
        events.onopen = () => {
          live = true; liveChanged(true);
          window.dispatchEvent(new Event('lumen-project-files'));
          updates.request(); selectionUpdates.request(); statusUpdates.request();
          opened();
          if (photoReady.current === profile.user.id) refreshPhotos();
          else initialPhotos();
        };
        events.onerror = () => { live = false; liveChanged(false); opened(); initialPhotos(); };
        events.addEventListener("revoked", ended);
      });
      const timer = setInterval(() => { if (!live) { updates.request(); selectionUpdates.request(); statusUpdates.request(); } }, 4000);
      const healthTimer = setInterval(statusUpdates.request, 60000);
      return () => {
        active = false; liveChanged(false);
        clearInterval(sourceTimer);
        refreshStatus.current = undefined;
        window.removeEventListener("focus", recheck);
        document.removeEventListener("visibilitychange", visible);
        window.removeEventListener("lumen-management-denied", denied);
        clearInterval(healthTimer);
        updates.dispose(); selectionUpdates.dispose(); statusUpdates.dispose();
        controller.abort();
        clearInterval(timer);
        clearTimeout(photoTimer);
        events.close();
      };
    }
  }, [desktop, mobile, profile?.user.id, taskLimit, taskListVisible]);
  // A card or a way back in one app asks to show a page of another (`openPage` in chat-links).
  useEffect(() => {
    const show = (event: Event) => {
      const next = (event as CustomEvent<AppRoute>).detail;
      // Another page takes Chat away and with it the meeting she is in: asked first, it does not hang up by itself.
      if (next.page !== "chat" && !mayLeaveMeeting()) return;
      if (go(next.page)) setJump(next.jump);
    };
    window.addEventListener("lumen-open", show);
    return () => window.removeEventListener("lumen-open", show);
  });
  // The service worker asks what this window shows (then it says nothing about that), and tells what she clicked.
  useEffect(() => {
    const worker = navigator.serviceWorker;
    if (!worker || desktop || mobile) return;
    const heard = ({data, ports}: MessageEvent) => {
      if (data?.lumen === "shows") ports[0]?.postMessage({in: Boolean(profile), chat: page === "chat" ? openChat.current : "", task: page === "conversations" ? selectedRef.current?.id ?? "" : ""});
      else if (data?.lumen === "open") window.dispatchEvent(new CustomEvent("lumen-open", {detail: readAppRoute(new URL(data.url, location.origin))}));
    };
    worker.addEventListener("message", heard);
    worker.startMessages();
    return () => worker.removeEventListener("message", heard);
  });
  // Chat: a message has arrived once an open Lumen of the recipient has read the list („angekommen“). The open Chat
  // page reads the list itself. The phone's app says it too, with the right "chat", and keeps no copy.
  const chatting = page === "chat";
  const receiving = !desktop && (!mobile || profile?.user.capabilities?.includes("chat") === true);
  useEffect(() => {
    if (!receiving || !profile || chatting) return;
    // One read for what comes together: the first at once, then at most two a second.
    // Every read waits for the page to have shown what it was opened for: the first one, the one that the opening of the
    // live stream asks for, too. Later ones go at once.
    let shown = () => {};
    const quiet = new Promise<void>(resolve => { shown = idle(resolve, 1000); });
    const receive = refreshQueue(() => quiet.then(() => mobile ? api("/chats") : import("./chat").then(chat => chat.receive(profile.user.id))).catch(() => undefined), 500);
    receive.request();
    const stop = liveRefresh(receive.request, 60000, kind => kind.startsWith("chat."));
    return () => { shown(); stop(); receive.dispose(); };
  }, [receiving, mobile, profile?.user.id, chatting]);
  function go(next: string, transferringDraft = false) {
    if (
      next !== page &&
      unsaved && !transferringDraft &&
      !confirm(tr("Ungespeicherte Änderungen verwerfen?"))
    )
      return false;
    document
      .querySelector<HTMLDetailsElement>(".account-menu")
      ?.removeAttribute("open");
    setConversationVersion(++conversationVersionRef.current);
    setBusy(false);
    setPage(next);
    setJump(null);
    setSelected(null);
    setError("");
    return true;
  }
  function deletedConversation(id: string) {
    setConversationToDelete(null);
    setTasks(rows => rows.filter(task => task.conversation_id !== id));
    setConversationListVersion(version => version + 1);
    if (selectedRef.current?.conversation_id === id) {
      setConversationVersion(++conversationVersionRef.current);
      setSelected(null); setJump(null); setError(""); setBusy(false);
      // Keep an unsent draft available for a new conversation.
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".conversation-composer textarea")?.focus());
    }
  }
  function openConversation(task: Task | null) {
    if (task && conversationVersionRef.current !== conversationVersion) return false;
    if ((prompt.trim() || attachments.length) && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return false;
    if (!go("conversations")) return false;
    setPrompt("");
    setAttachments([]);
    setSelected(task);
    if (!task) requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>(".conversation-composer textarea")?.focus());
    return true;
  }
  // A new conversation with what was shared in its input; she sends it herself.
  function shareWithLumen(text: string, files: Attachment[]) {
    if (!openConversation(null)) return false;
    setPrompt(text);
    setAttachments(files);
    return true;
  }
  async function submit(
    kind = "assistant",
    parent_id?: string,
    persona_choice?: string,
  ) {
    if (!prompt.trim() && kind === "assistant") return;
    const version = conversationVersionRef.current;
    setBusy(true);
    setError("");
    try {
      const t = await startTurn(
        turnBody(prompt.trim() || tr("Meine Notizen im Überblick"), attachments, parent_id, persona_choice, kind),
        crypto.randomUUID(),
      );
      if (version === conversationVersionRef.current) {
        setPrompt("");
        setAttachments([]);
        setSelected(t);
        setPage(kind === "assistant" ? "conversations" : "tasks");
      }
      await refresh();
    } catch (e) {
      if (version === conversationVersionRef.current) setError((e as Error).message);
    } finally {
      if (version === conversationVersionRef.current) setBusy(false);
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
  // "Abmelden". Chat & Meet keeps what is unsent on this device: it goes too, said first where something still waits.
  const signOut = async (owner: string) => {
    const chat = desktop || mobile ? null : await import("./chat");
    if (chat && await chat.unsentCount(owner) && !confirm(tr("In Chat & Meet wartet noch etwas auf das Senden. Beim Abmelden wird es verworfen. Trotzdem abmelden?"))) return;
    changeAccount(owner); // Stop transfers before asking the server to end the session.
    try { await api("/auth/logout", {}); }
    catch (e) {
      // Without a connection the device is cleared now; the session ends with the server's next answer.
      if (!chat || !noAnswer(e)) throw e;
      localStorage.setItem(signingOut, csrf);
    }
    await chat?.signedOut(owner);
    void forgetBrowser();
    forgetSignIn(owner);
    clearCodeDrafts(owner);
    setCsrf("");
    setProfile(null);
  };
  const photoNavigation = React.useMemo<{ current: PhotoNavigation | null }>(() => ({ current: null }), [profile?.user.id]);
  const discuss = (sourceAttachments: Attachment[], instruction: string) => { shareWithLumen(instruction, sourceAttachments); };
  const discussNotification = async (draft:NoticeDraft,carriedDraft=false) => {
            if((prompt.trim()||attachments.length)&&!confirm(tr('Vorhandenen Gesprächsentwurf durch diese Mitteilung ersetzen?')))return false;
            const parent=draft.parent_id?await api<Task>('/tasks/'+draft.parent_id):null;
            if(!go('conversations',carriedDraft))return false;
            setAttachments([]);setSelected(parent);setPrompt(draft.prompt);
            requestAnimationFrame(()=>document.querySelector<HTMLTextAreaElement>('.conversation-composer textarea')?.focus());
            return true;
          };
  const notificationCenter = (today=false) => (<Notifications today={today} view={!today&&jump?.kind==='reminder'?jump.task:undefined} showAll={()=>go("notifications")} canReply={()=>!(prompt.trim()||attachments.length||unsaved)||confirm(tr('Vorhandenen Gesprächsentwurf durch diese Antwort ersetzen?'))} replied={async id=>{
            const task=await api<Task>('/tasks/'+id);go('conversations',true);setUnsaved(false);setPrompt('');setAttachments([]);setSelected(task);
          }} openTask={async(id)=>{
            const task=await api<Task>('/tasks/'+id);
            setPage(isConversation(task)?'conversations':'tasks');setSelected(task);
          }} discuss={discussNotification} openOrigin={async (origin,noticeId)=>{
            // A run of a chat is told there: at her question's message, or in her own window beside the chat.
            if(origin.chat){if(go('chat'))setJump({id:origin.chat,kind:'chat',task:origin.chat_message?String(origin.chat_message):'lumen'});}
            else if(origin.kind==='task'){
              const task=await api<Task>('/tasks/'+origin.id);
              if(!go(isConversation(task)?'conversations':'tasks'))return;
              setSelected(task);
            } else if(origin.kind==='code_run'){const run=await api<{entry_id:string;id:string}>('/notifications/'+noticeId+'/run');if(go('code'))setJump({id:run.entry_id,kind:'code',run:run.id});}
            else if(origin.kind==='service_call'){go('settings');}
            else if(origin.kind==='server_update'){if(go('settings'))setJump({id:'updates',kind:'settings'});}
            else if(origin.kind==='routine'){go('routines');}
            else if(origin.kind==='act'){if(go('home'))setJump({id:origin.id,kind:'act'});}
            else if(origin.kind==='chat'){if(go('chat'))setJump({id:origin.id,kind:'chat',task:origin.new?'new':origin.item_id,meeting:origin.meeting});}
            else if(origin.kind==='infrastructure'){const url=new URL(location.href);if(typeof origin.owner==='string')url.searchParams.set('owner',origin.owner);else url.searchParams.delete('owner');history.replaceState(history.state,'',url);setInfraVisit(n=>n+1);go(origin.item_ref==='targets'?'settings':'infrastructure');}
            else if(origin.kind==='inbox_account'){if(go('inbox'))setJump({id:origin.id,kind:origin.kind,task:origin.item_ref});}
            else if(origin.kind==='inbox_task'){if(go('inbox'))setJump({id:origin.id,kind:'inbox_task'});}
            else if(origin.kind==='inbox_message'){if(go('inbox'))setJump({id:origin.id,kind:origin.kind});}
            else if(origin.kind==='inbox_draft'){if(go('inbox'))setJump({id:origin.id,kind:origin.kind});}
            else if(origin.kind==='calendar_event'){if(go('inbox'))setJump({id:origin.id,kind:origin.kind,task:origin.item_id,occurrence:origin.occurrence});}
            else if(go(({project:'projects',file:'files',note:'note',code_run:'code',household:'household'} as Record<string,string>)[origin.kind])){
              setJump({id:origin.id,kind:origin.kind,...(origin.kind==='project'&&origin.item_id?{task:origin.item_id}:{})});
            }
          }}/>);
  const missedSaid = missed && <div className="error notice" role="alert">
    {tr("Das Geteilte ließ sich nicht übernehmen. Bitte teile es noch einmal.")}
    <button type="button" aria-label={tr("Meldung schließen")} onClick={() => setMissed(false)}><X size={16} /></button>
  </div>;
  if (loading || (!desktop && profile && linkedConversation && !selected && linkedConversation !== failedConversationLink))
    return (
      <div className="loading">
        <Logo />
        <Loading label={tr("Lumen wird geladen …")}/>
      </div>
    );
  if ((desktop || mobile) && (!profile || desktop && (!isDesktopApp(page) || profile.user.desktop_app !== desktopSessionApp(page)))) return <main className="auth"><section className="auth-form">
    <Logo /><h1>Lumen</h1>
    <p role="alert">{tr(desktop && (!isDesktopApp(page) || profile) ? "Diese App ist nicht verfügbar." : "Anmeldung erforderlich.")}</p>
    {!profile && <button onClick={() => void load()}>{tr("Erneut laden")}</button>}{inboxOfflineFallback&&<a href="/inbox-offline.html">{tr("Eigene Offline-Inbox öffnen")}</a>}
  </section></main>;
  if (!profile || passwordLink) return <><Auth key={pendingInvitation + ownerSetup + passwordLink} token={pendingInvitation} setup={ownerSetup} recovery={passwordLink} note={missedSaid} done={() => { setPendingInvitation(""); setOwnerSetup(""); setPasswordLink(""); void load(); }} />{inboxOfflineFallback&&<p className="li-offline-unlock"><a href="/inbox-offline.html">{tr("Eigene Offline-Inbox öffnen")}</a></p>}</>;
  if (!desktop && profile.installation_pending) return <InstallationSetup done={() => void load()} />;
  if (pendingInvitation) return <main className="auth"><section className="auth-form">
    <Logo /><h1>{tr("Lumen Einladung")}</h1>
    <p>{tr("Du bist bereits angemeldet. Zum Erstellen eines weiteren Kontos zuerst abmelden oder den Einladungslink in einem privaten Browserfenster öffnen.")}</p>
    {error && <p role="alert">{error}</p>}
    <button onClick={() => action(() => signOut(profile.user.id))}>{tr("Abmelden und Einladung öffnen")}</button>
    <button className="secondary" onClick={() => setPendingInvitation("")}>{tr("Bei meinem Konto bleiben")}</button>
  </section></main>;
  const canCreate = profile.can_create;
  return (
    <div className={"shell panorama " + (desktop ? "embedded-app " : mobile ? "mobile-app " : "") + (["conversations", "translate"].includes(page) ? "with-context " : "") + (page === "settings" || page === "devices" ? "settings-active" : page === "conversations" ? "conversations-active" : "")} data-page={page}>
      {!desktop && !mobile && <VaultRequestPrompt key={profile.user.id} userId={profile.user.id} unlockedScope={unlockedVault} />}
      {/* Also without the header (iPhone presentation): the chat's own "Suchen" opens it there. */}
      {(!desktop || page === "chat") && <Search key={"search:" + profile.user.id} me={profile.user.id} />}
      {receiving && <ChatRing key={"ring:" + profile.user.id} />}
      {shared && <React.Suspense fallback={null}><ShareIn key={profile.user.id} me={profile.user.id} share={shared} offline={!connected}
        close={() => setShared(undefined)}
        toChat={id => { if (!go("chat")) return false; setJump({ id, kind: "chat" }); return true; }}
        toLumen={canCreate && !desktop ? shareWithLumen : undefined} kept={!desktop}/></React.Suspense>}
      <ServiceQuestions key={"questions:" + profile.user.id} />
      {conversationToDelete && <ConversationDelete key={"delete:" + profile.user.id} task={conversationToDelete} cancel={() => setConversationToDelete(null)} deleted={deletedConversation}/>}
      <a href="#main-content" className="skip-link">
        {tr("Zum Inhalt")}
      </a>
      {!desktop && !mobile && <><header className="server-nav">
        <a
          className="brand"
          aria-label="Lumen"
          href="#"
          onClick={(e) => {
            e.preventDefault();
            go("home");
          }}
        >
          <Logo />
          <span>Lumen</span>
        </a>
        <AppNavigation items={nav}
          active={page === "reader" ? "files" : page === "translate" ? "conversations" : page === "household" ? "projects" : page === "routines" ? "code" : page}
          select={id => {
            if (id === "conversations" && !unsaved && ["conversations", "reader", "translate", "note", "memory"].includes(page)) { setPage(id); return true; }
            return go(id);
          }} catalog={() => go("apps")} counts={{ chat: unreadChats }}>
          {["conversations", "translate"].includes(page) && <RecentConversations key={profile.user.id+":"+conversationListVersion} remove={setConversationToDelete} selectedId={selected?.id} selectedConversationId={selected?.conversation_id}
            open={task => { if (openConversation(task)) document.querySelector<HTMLElement>(".app-navigation-popover")?.hidePopover(); }}/>}
        </AppNavigation>
        <div className="nav-tools">
          <LanguageSwitch />
          <NotificationBell open={()=>go("notifications")}/>
          <button
            aria-label={tr("Suchen")}
            title={`${tr("Suchen")} (${tr("Strg K")})`}
            aria-haspopup="dialog"
            onClick={() => openSearch()}
          >
            <AppIcon name="search" />
          </button>
          <button
            aria-label={tr("Einstellungen")}
            title={tr("Einstellungen")}
            onClick={() => go("settings")}
          >
            <AppIcon name="settings" />
          </button>
          <details className="account-menu">
            <summary aria-label={tr("Konto")}>
              <span className="avatar">
                {Array.from(new Intl.Segmenter(undefined,{granularity:"grapheme"}).segment(profile.user.name.trim()),part=>part.segment).slice(0,2).join("").toLocaleUpperCase()||"?"}
              </span>
            </summary>
            <div className="account-popover">
              <strong>{profile.user.name}</strong>
              <small>{profile.user.email}</small>
              <button className="text-button" onClick={() => go("tasks")}>
                {tr("Wartung & Diagnose")}
              </button>
              <button className="text-button" onClick={() => go("projects")}>
                <Layers size={16} />
                {tr("Projekte verwalten")}
              </button>
              <button
                className="text-button"
                onClick={() =>
                  action(() => signOut(profile.user.id))
                }
              >
                <LogOut size={16} />
                {tr("Abmelden")}
              </button>
            </div>
          </details>
        </div>
</header></>}
      <div className="main">
        {!desktop && <aside className="panorama-rail">

          {["conversations", "translate"].includes(page) && <div className="panorama-recent">
            <RecentConversations key={profile.user.id+":"+conversationListVersion} remove={setConversationToDelete} open={openConversation} selectedId={selected?.id} selectedConversationId={selected?.conversation_id}/>
          </div>}

          <footer className="panorama-rail-footer">
            <button onClick={() => go("apps")} aria-current={page === "apps" ? "page" : undefined}><Grid2X2 size={17}/>{tr("Alle Apps")}</button>
            <button onClick={() => go("tasks")} aria-current={page === "tasks" ? "page" : undefined}>{tr("Aufträge prüfen")}</button>
          </footer>
        </aside>}
        <main
          id="main-content"
          tabIndex={-1}
          className={page === "home" ? "content dashboard-content" : page === "settings" || page === "devices" ? "content settings-content" : "content"}
          key={profile.user.id}
        >
          {chatReturn && page !== "chat" && <button type="button" className="secondary chat-way-back"
            onClick={() => { if (go("chat")) setJump({ id: chatReturn, kind: "chat" }); }}>{tr("Zurück zum Chat")}</button>}
          <ErrorBoundary at={page}><React.Suspense fallback={<Loading/>}>
          {!connected && (
            <div className="notice" role="status">
              {tr("Verbindung unterbrochen. Lumen verbindet sich automatisch erneut.")}
              {page === "inbox" && !desktop && !mobile && <> <a href="/inbox-offline.html">{tr("Eigene Offline-Inbox öffnen")}</a></>}
            </div>
          )}
          {missedSaid}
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
              attention={notificationCenter(true)}
              act={jump?.kind === "act" ? jump : undefined}

              openNote={id => { go("note"); setJump({id, kind: "note"}); }}
              connected={connected}
              workerReady={workerReady}
              go={go}
              steps={!desktop && !mobile && <FirstSteps key={profile.user.id} user={profile.user.id} admin={profile.user.admin}
                open={id => { if (!go("settings")) return; setJump({kind: "settings", id});
                  // The code stands below the password: the mark in the address brings that page to it.
                  if (id === "security") history.replaceState(history.state, "", "#recovery-code"); }} />}
              waiting={!desktop && !mobile && <React.Suspense fallback={null}><Waiting key={profile.user.id} me={profile.user.id} action={action}
                openConversation={async id => openConversation(await api<Task>("/conversations/" + id))}
                openMail={id => { if (go("inbox")) setJump({id, kind: "inbox_message"}); }}/></React.Suspense>}
            >
              {canCreate && <Composer

                attachments={attachments}
                setAttachments={setAttachments}
                prompt={prompt}
                setPrompt={setPrompt}
                busy={busy}
                submit={(choice) => submit("assistant", undefined, choice)}
              />}
              <RecentConversations key={profile.user.id+":"+conversationListVersion} remove={setConversationToDelete} open={openConversation} />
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
          {!desktop && ["conversations", "translate"].includes(page) && <nav className="inline-actions conversation-tools" aria-label={tr("Gespräche und Werkzeuge")}>
            <button aria-current={page === "conversations" ? "page" : undefined} onClick={() => setPage("conversations")}>{tr("Gespräche")}</button>
            <button aria-current={page === "translate" ? "page" : undefined} onClick={() => setPage("translate")}>Compose</button>
          </nav>}
          {!desktop && <div className="conversation-page-host" hidden={page !== "conversations"}><ErrorBoundary at={selected?.id}>
            <ConversationPage
              key={profile.user.id}

              selected={selected}
              fileUpdatesVisible={page === 'conversations'}
              draft={prompt}
              fileAnswer={(next,sent)=>{setSelected(next);setPrompt(current=>current.trim()===sent?'':current);}}
              select={task => task && task.id === selected?.id ? setSelected(current => current?.id === task?.id ? task : current) : openConversation(task)}
              diagnose={(task) => { go("tasks"); setSelected(task); }}
              writable={selected ? selected.can_write === true : canCreate}
              canCreate={canCreate}
              refresh={refresh}
              savedTool={id=>{if(go("code"))setJump({id,kind:"code"});}}
            >
              {({ active, stopping, stop, say }) => <>
              <Composer
                key={conversationVersion}

                parent={selected?.id}
                projectContext={selected?.project_context}
                initialPersona={selected?.persona_choice ?? ""}
                attachments={attachments}
                setAttachments={setAttachments}
                prompt={prompt}
                setPrompt={setPrompt}
                busy={busy}
                active={active}
                waiting={selected?.state === "waiting_approval"}
                stopping={stopping}
                stop={stop}
                say={say}
                label={tr("Nachricht senden")}
                submit={(choice) => submit("assistant", selected?.id, choice)}
                live={page === "conversations" ? {
                  task: selected,
                  turn: (task, attached) => { setSelected(task); if (attached) setAttachments([]); void refresh(); },
                } : undefined}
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
                        if (!go(m.kind === "file" ? "files" : m.kind === "memory" ? "memory" : "note")) return;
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
                              ? tr("Gedächtnis")
                              : tr("Notiz")}
                        </small>
                      </span>
                      <ChevronRight size={16} />
                    </button>
                  ))}
                </div>
              )}
              </>}
            </ConversationPage>
          </ErrorBoundary></div>}
          {page === "tasks" && (
            <TaskCenter
              key={profile.user.id}
              tasks={tasks}
              selected={selected}
              select={setSelected}
              refresh={refresh}
              writable={selected ? selected.can_write === true : canCreate}
              openSource={go}
              openConversation={openConversation}
              newTask={() => {
                setSelected(null);
                setPrompt("");
                setAttachments([]);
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
                  ? () => setTaskLimit(taskLimit + 50)
                  : undefined
              }
            >
              <Composer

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
                    "assistant",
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
          {page === "missing" && <p role="alert">{tr("Dieser Lumen-Bereich ist unbekannt. Bitte wähle eine App aus der Übersicht.")}</p>}
          {page === "notifications" && notificationCenter()}

          {(page === "note" || page === "memory") && (
            <Documents
              key={page + profile.user.id}
              mode={page === "memory" ? "memory" : "note"}
              canCreate={canCreate}
              action={action}
              onDirty={setUnsaved}
              navigate={setJump}
              initial={jump}
            />
          )}
          {(page === "files" || page === "reader") && <div key={profile.user.id} hidden={page !== "files"}>
            <Files
              canCreate={canCreate}
              action={action}
              initialId={jump?.kind === "file" ? jump.id : undefined}
              initialFolder={jump?.kind === "folder" ? jump.id : undefined}
              openPhotos={(id) => { setJump({ id, kind: "photo" }); setPage("photos"); }}
              discuss={discuss}
              openReader={(id) => {
                setReaderReturn(null);
                setJump({ id, kind: "reader" });
                setPage("reader");
              }}
            />
          </div>}
          {page === "photos" && <Photos discuss={desktop ? undefined : discuss} key={profile.user.id} profile={profile} ready={!!desktop || !!mobile || photoReadyUser === profile.user.id} canCreate={canCreate} user={profile.user.id} navigation={photoNavigation} serverRevision={photoRevision + photoContentRevision} accessRevision={photoRevision}
            initialId={jump?.kind === "photo" ? jump.id : new URLSearchParams(location.search).get("photo") ?? undefined}
            openProject={id => { if (desktop) { const link = document.createElement("a"); link.href = `/?app=projects&project=${encodeURIComponent(id)}`; link.click(); return; } setJump({id, kind: "project"}); setPage("projects"); }}
            openDrive={(id, family) => { if (desktop) { const link = document.createElement("a"); link.href = `/?app=files${family ? "&family=" + encodeURIComponent(family) : ""}`; link.click(); return; } setJump(id ? { id, kind: "file" } : null); setPage("files"); }}
            openTask={(task) => { setSelected(task); setPage("tasks"); }} />}
          {page === "reader" && <div>
            <Reader
              key={profile.user.id}
              canCreate={canCreate}
              initialId={jump?.kind === "reader" ? jump.id : new URLSearchParams(location.search).get("file") ?? undefined}
              backLabel={tr(readerReturn ? "Zurück zum Gespräch" : "Zurück zu Drive")}
              back={mobile ? undefined : (id) => {
                if(readerReturn){setPage(readerReturn.page);setJump(readerReturn.jump);setReaderReturn(null);return;}
                setJump(id ? { id, kind: "file" } : null);
                setPage("files");
              }}
            />
          </div>}
          {page === "media" && (
            <Media
              key={profile.user.id + ":" + referenceRevision}
              embedded={desktop || mobile}
              account={profile.user.id}
              initialRecord={jump?.kind === "record" ? jump.id : undefined}
              initialSeek={jump?.kind === "record" ? jump.offset : undefined}
              canCreate={canCreate}
              admin={profile.user.admin}
              onDirty={setUnsaved}
              openTask={(task) => {
                setSelected(task);
                setPage("tasks");
              }}
            />
          )}
          {page === "inbox" && (
            <Inbox userId={profile.user.id} initial={jump} onNavigate={setJump}
              key={profile.user.id}
              embedded={desktop || mobile}
              canCreate={canCreate}
              admin={profile.user.admin}
              onDirty={setUnsaved}
            />
          )}
          {!desktop && !mobile && (["projects", "household"].includes(page)) && (
            <nav className="inline-actions" aria-label={tr("Projekt-Inhalte")}>
              <button aria-current={page === "projects" ? "page" : undefined} onClick={() => go("projects")}>{tr("Projekte")}</button>
              <button aria-current={page === "household" ? "page" : undefined} onClick={() => go("household")}>{tr("Geräte & Verträge")}</button>
            </nav>
          )}
          {page === "calendar" && <CalendarView canCreate={canCreate} onDirty={setUnsaved} />}
          {page === "household" && (
            <Household
              key={profile.user.id}
              canCreate={canCreate}
              canReadFiles={!profile.user.device_kind || profile.user.capabilities?.includes("drive") === true}
              onDirty={setUnsaved}
              jump={jump?.kind === "household" ? jump.id : undefined}
            />
          )}
          {["conversations", "reader", "translate"].includes(page) && <div key={"translation:" + profile.user.id} hidden={page !== "translate"}>
            {!desktop && <button className="secondary" onClick={() => setPage("conversations")}>{tr("Zurück zum Gespräch")}</button>}
            <Translate
              key={profile.user.id}
              canCreate={canCreate}
              onDirty={setUnsaved}
              openTask={(task) => {
                if (go("tasks")) setSelected(task);
              }}
            />
          </div>}
          {page === "projects" && <ProjectCollections key={referenceRevision} initialId={jump?.kind === "project" ? jump.id : undefined} initialTask={jump?.kind==="project"?jump.task:undefined} onSelect={id => setJump({id,kind:"project"})} onDirty={setUnsaved}
              openResource={async (kind: ResourceKind|"inbox"|"calendar"|"inbox_task", id: string) => {
                if (kind === "inbox" || kind === "calendar" || kind === "inbox_task") {
                  if(go("inbox"))setJump({id,kind:kind==="inbox"?"inbox_message":kind==="inbox_task"?"inbox_task":"calendar"});
                } else if (kind === "conversation") {
                  const task = await api<Task>("/conversations/" + id); openConversation(task);
                } else if (kind === "task") {
                  const task = await api<Task>("/tasks/" + id); if (go("tasks")) setSelected(task);
                } else if (kind === "note") {
                  if (go("note")) { setJump({id,kind:"note"}); }
                } else {
                  if (go("files")) { setJump({id,kind:"file"}); }
                }
              }}/>}
          {page === "desktop-system" && <NativeSystem />}
          {page === "backups" && <Backups action={action} />}
          {page === "bookmarks" && <Bookmarks key={profile.user.id} jump={jump?.kind === "bookmark" ? jump.id : undefined} />}
          {page === "chat" && <Chat key={profile.user.id} me={profile.user.id} jump={jump?.kind === "chat" ? jump : undefined} watch={id => { if (go("routines")) setWatching(id); }} opened={id => { openChat.current = id; }} />}
          {page === "vault" && (
            <VaultPage
              chatJump={jump?.kind === "vault_from_chat" || jump?.kind === "vault_entry" ? jump : undefined}
              onUnlockChange={setUnlockedVault}
              dirty={setUnsaved}
              key={page}
              userId={profile.user.id}
              persistentUnlock={!desktop}
              action={action}
            />
          )}
          {!desktop && ["code", "routines"].includes(page) && <nav className="panorama-local" aria-label={tr("Code & Automation")}>
            <button aria-current={page === "code" ? "page" : undefined} onClick={() => go("code")}>{tr("Sammlung")}</button>
            <button aria-current={page === "routines" ? "page" : undefined} onClick={() => go("routines")}>{tr("Routinen")}</button>
          </nav>}
          {page === "code" && <SessionAdmin.Provider value={profile.user.admin}>
            <CodeLibrary key={profile.user.id+":"+referenceRevision} userId={profile.user.id} initialRun={jump?.run} initialId={jump?.kind === "code" ? jump.id : undefined} onSelect={id=>setJump(id?{id,kind:"code"}:null)} onDirty={setUnsaved} go={go} openTask={task=>{if(go("tasks"))setSelected(task);}}/>
          </SessionAdmin.Provider>}
          {page === "routines" && (
            <Routines
              openCode={id=>{if(go("code"))setJump({id,kind:"code"});}}
              openConversation={async id=>{const task=await api<Task>("/conversations/"+id);if(go("conversations"))setSelected(task);}}
              ask={text=>void discussNotification({prompt:text,parent_id:null,origin:{}})}
              onDirty={setUnsaved}
              canCreate={canCreate}
              action={action}
              me={profile.user.id}
              chat={watching || undefined}
              chatSeen={() => setWatching("")}
            />
          )}
          {page === "infrastructure" && <Infrastructure key={profile.user.id + ":" + infraVisit} canCreate={canCreate} openNote={id => { setJump({id,kind:"note"}); setPage("note"); }} jump={jump?.kind === "system" || jump?.kind === "incident" ? jump : undefined} onDirty={setUnsaved}/>}
          {(page === "settings" || page === "devices") && (
            <SettingsPage
              key={page}
              selection={jump ?? (page === "devices" ? devicesSection : null)}
              select={setJump}
              navigate={go}
              profile={profile}
              browser={!desktop && !mobile}
              action={action}
              onDirty={setUnsaved}
            />
          )}
          </React.Suspense></ErrorBoundary>
        </main>
        {!desktop && <footer className="statusbar">
          <span>
            <i className={connected && (mobile ? mobileLive === "connected" : workerReady) ? "dot" : "dot warning"} />
            {connected
              ? mobile
                ? tr(mobileLive === "connected" ? "Verbunden mit deinem Server" : mobileLive === "connecting" ? "Live-Aktualisierung wird verbunden …" : "Live-Aktualisierung unterbrochen")
                : workerReady
                ? tr("Verbunden mit deinem Server")
                : tr("Auftragsdienst ist nicht bereit")
              : tr("Verbindung unterbrochen")}
          </span>
          <span>
            L U M E N <span className="footer-divider">|</span>
            {tr("Mehr Freiheit für deine Daten.")}
          </span>
        </footer>}
      </div>
    </div>
  );
}
function Composer({
  label,
  parent,
  projectContext,
  initialPersona = "",
  attachments,
  setAttachments,
  prompt,
  setPrompt,
  busy,
  active = false,
  waiting = false,
  stopping = false,
  stop,
  say,
  submit,
  live,
}: {
  label?: string;
  parent?: string;
  projectContext?: Task['project_context'];
  initialPersona?: string;
  attachments: Attachment[];
  setAttachments: (value: Attachment[]) => void;
  prompt: string;
  setPrompt: (v: string) => void;
  busy: boolean;
  active?: boolean;
  waiting?: boolean;
  stopping?: boolean;
  stop?: () => Promise<void>;
  /** Present while the run takes messages as it works. */
  say?: (text: string) => Promise<boolean>;
  submit: (choice: string) => void;
  /** Talking live, at the conversation's input while that page is shown. */
  live?: LivePage;
}) {
  const stopLabel = tr(waiting ? "Auftrag abbrechen" : "Antwort stoppen");
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [personaChoice, setPersonaChoice] = useState(initialPersona);
  const input = useRef<HTMLTextAreaElement>(null);
  const placeholder = tr(active && say ? "Lumen noch etwas sagen …" : "Suchen oder Lumen fragen …");
  // The placeholder counts too: on a narrow screen it can take a second line.
  useEffect(() => {
    const field = input.current;
    if (!field) return;
    // Pages of text fill the whole height anyway, and measuring them lays them out twice at every key.
    if (prompt.length > 5000) { field.style.height = "160px"; return; }
    // The same text can need fewer lines when the window becomes wider.
    const fit = () => {
      field.style.height = "auto";
      field.style.height = Math.min(field.scrollHeight, 160) + "px";
    };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, [prompt, placeholder]);
  useEffect(() => {
    setPersonaChoice(initialPersona);
  }, [parent, initialPersona]);
  const [saying, setSaying] = useState(false);
  const written = useRef(prompt);
  written.current = prompt;
  const talk = useLive(live && {
    ...live,
    attachments: projectContext ? [] : attachments,
    persona: personaChoice,
    draft: words => setPrompt(written.current ? written.current + "\n" + words : words),
  }, voiceBusy);
  const send = () => {
    const text = prompt.trim();
    if (busy || voiceBusy || saying || !text) return;
    if (!active) return submit(personaChoice);
    if (!say) return;
    setSaying(true);
    void say(text)
      .then((taken) => {
        if (taken && written.current.trim() === text) setPrompt("");
      })
      .finally(() => setSaying(false));
  };
  return (
    <>
      {projectContext&&<p className="muted">{tr("Projektgespräch")}: {projectContext.title}</p>}
      {talk.bar}
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <LumenHalo active={active && !waiting}/>
        <textarea
          ref={input}
          aria-label={tr("Nachricht an Lumen")}
          placeholder={placeholder}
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
              send();
            }
          }}
        />
        {!projectContext&&<span inert={voiceBusy}>
          <ContextPicker
            value={attachments}
            change={setAttachments}
          />
        </span>}
        <Dictation
          persona={personaChoice}
          attachments={projectContext?[]:attachments}
          parent={parent}
          // Diktieren and talking live never record at the same time.
          disabled={busy || active || talk.on}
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
        {talk.button}
        {active && <button
          className={say ? "send composer-stop" : "send"}
          type="button"
          onClick={() => void stop?.()}
          disabled={stopping}
          aria-label={stopLabel}
        >
          <Square size={18}/>
          {label && <span className="composer-send-label">{stopLabel}</span>}
        </button>}
        {(!active || say) && <button
          className="send"
          type="submit"
          disabled={busy || voiceBusy || saying || !prompt.trim()}
          aria-label={label || tr("Nachricht senden")}
        >
          {busy || saying ? (
            <LoaderCircle className="spin" size={22} />
          ) : (
            <ArrowUp size={21} />
          )}
          {/* Beside Stop it is the arrow alone, so that the text keeps its width. */}
          {label && !say && <span className="composer-send-label">{label}</span>}
        </button>}
      </form>
      {!projectContext && !parent && attachments.length === 1 && attachments[0].kind === "file" && attachments[0].mode === "reference" &&
        <p className="muted composer-note">{tr("Verknüpfung")} · {attachments[0].title} · v{attachments[0].revision}</p>}
      {active && say && attachments.length > 0 && <p className="muted composer-note">{tr("Anhänge gehen erst mit deiner nächsten Nachricht mit.")}</p>}
      <PersonaChoice
        value={personaChoice}
        change={setPersonaChoice}
        disabled={busy || voiceBusy || active}
      />
    </>
  );
}
void textsReady.then(() => createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {/* A guest link of a meeting asks for no account: nothing of the app starts for it. */}
    <ErrorBoundary>{location.pathname === "/gast" ? <React.Suspense fallback={<Loading />}><Guest /></React.Suspense> : location.pathname === "/geraet-einrichten" ? <DeviceSetup /> : <App />}</ErrorBoundary>
  </React.StrictMode>,
));
