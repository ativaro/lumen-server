import { Fragment, memo, type RefObject, type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import { flushSync } from "react-dom";
import { Archive, BellOff, Check, CheckCheck, ChevronDown, ChevronLeft, CircleDot, Clock, Download, FileText, Forward, MessageSquare, Mic, MoreHorizontal, PanelRight, Pause, Pin, Play, Plus, SendHorizontal, UserPlus, X } from "lucide-react";
import { api, csrf, whyWaiting } from "./api";
import { AppIcon } from "./app-icon";
import { recordAudio } from "./audio";
import { ago, clock, Face, mmss, SaidText, stamp, tint } from "./chat-face";
import { added, dropped, each, MESSAGE, moment, overflow, pasted, textFile, together } from "./chat-files";
import { WaitingFiles } from "./chat-files-view";
import { ChatFind } from "./chat-find";
import { ForwardDialog, type Target } from "./chat-forward";
import { guestLink } from "./invitation-link";
import { GuestSees, InviteGuest, type ChatGuest } from "./chat-guests";
import { MakeDialog, Modal } from "./chat-make";
import { useMeetings } from "./chat-meetings";
import { MOST, type Attachment } from "./context-picker";
import { goBack, tellShown } from "./meeting-keys";
import { appKeeps, attachmentStore, back, chatStore, createOutbox, deviceStore, forgetShared, leave, read, takeFromApp, write as keepOn, type Outgoing } from "./chat-outbox";
import { AppSign, attachedSaid, bytes, cardLabel, cardTitle, forLumen, FromLumen, LinkCard, MadeChip, offered, picturesOf, Readable, readersSaid, SharedList, Unseen, UnseenList, writersSaid, type Card, type Picture, type SharedPage } from "./chat-links";
import { ChatNote } from "./chat-note";
import { PushStrip } from "./web-push";
import { active, asksLumen, asksStill, awaitsHer, LumenRun, lumenPrompt, settled, type Marked, type Run } from "./chat-lumen";
import { MadeSteps, useMade, type Line } from "./chat-made";
import { doneSentence, groupSentence, MarkChip, MarkSelection, type Mark } from "./chat-marks";
import { NextAppointment, nextSentences } from "./chat-next";
import { parts, signs } from "./chat-script";
import { ChatRead } from "./chat-read";
import { ChatScript } from "./chat-script-view";
import { LumenPanel, type Unasked } from "./chat-panel";
import { DECIDED, endQuiet, QuietNote } from "./task-steps";
import { forYou } from "./for-you";
import { plain, wordsOf } from "./chat-words";
import { Words } from "./chat-words-view";
import { useWriting } from "./chat-writing";
import { accountSignal, changeAccount, person } from "./account-request";
import { uploadDrive } from "./drive-upload";
import { locale, uiLanguage, tr, useLanguage } from "./i18n";
import { openSearch } from "./search";
import { liveConnected, liveRefresh } from "./live-refresh";
import { LumenHalo } from "./lumen-halo";
import PhotoLightbox from "./photo-lightbox";
import type { Photo } from "./photos";
import { refreshQueue } from "./refresh-queue";
import { noAnswer } from "./signed-in";
import { isDesktopPresentation, isMobilePresentation, sameRoute } from "./app-routes";
import "./chat.css";

type Member = { id: string; admin?: boolean; since: number; read: number; delivered: number };
/** What a message carries besides its words: a file of the sender's Drive, a voice message the seconds. */
type Carried = {
  file?: { name: string; mime: string; size: number; /** Lumen may read it here. */ read?: boolean } | null; voice?: number | null;
  /** Of a voice message that can be heard: its words ("" when there are none), or that they are on their way or did not
   *  come; empty where nobody has asked for them yet. */
  said?: { text?: string; waiting?: boolean; failed?: boolean } | null;
  /** Written by Lumen and sent in the name of `sender`, with that person's Yes. */
  lumen?: boolean;
};
type Message = Carried & {
  id?: string; seq: number; sender: string; text: string; note: string | null; about: string | null; created: string;
  reply?: string | null; quote?: (Carried & { sender: string; text: string; withdrawn?: boolean; note?: string | null; /** Of the note of a meeting: the meeting, where a transcript ran. */ meeting?: string | null }) | null;
  /** Changed by its sender; or taken back, and then without anything it said. */
  edited?: boolean; withdrawn?: boolean;
  /** Whom its words name, as the server worked it out. */
  mentions?: string[];
  /** Put here by its sender from another chat: whose words they are, and where from (`lumen`: Lumen wrote them for that person). */
  forwarded?: { sender: string; chat: string; lumen?: boolean } | null;
  /** In the chat list: the first reference of a last message that is nothing but references. */
  link?: Card;
  /** On one's own message: what it was sent with, to recognise it as the entry that is on its way. */
  key?: string | null;
  /** In a group: the number of the first message of the thread this one answers in. */
  thread?: number | null;
  /** Of the first message of a thread that is only references: the first of them. */
  links?: number;
};
/** A thread of a group: how many answers stand, and its first message, if she reads it and it is still there. */
type Thread = { thread: number; count: number; first: Message | null };
/** A reference of a message, as this person sees the thing. */
type Link = Card & { message: string; how: "shared" | "made"; blind?: string[]; share?: boolean };
type Row = { id: string; kind: "direct" | "group"; name: string; icon: string; /** Somebody without an account reads along. */ guests?: boolean; muted: boolean; pinned?: boolean; archived?: boolean; unread: number; /** `unread` counts her „ungelesen“ alone: nothing is new there. */ by_hand?: boolean; mentioned?: boolean; /** The first unread words that are for the reader. */ call?: (Carried & { sender: string; lumen: boolean; text: string; link?: Card }) | null; /** The end of her quiet time while it holds this chat's notices. */ quiet_until?: string | null; members: Member[]; last: Message | null };
type Room = {
  id: string; kind: "direct" | "group"; name: string; icon: string; admin: boolean; muted: boolean; pinned?: boolean; archived?: boolean; /** She left it unread. */ left_unread?: boolean; members: Member[]; messages: Message[];
  reactions: { message: string; sign: string; who: string[] }[]; links: Link[]; marks?: Mark[]; project?: Card | null; older?: boolean; more?: boolean; names: Record<string, string>;
  /** Who reads along without an account. */
  guests?: ChatGuest[];
  /** This server writes voice messages down. */
  speech?: boolean;
  /** The number the chat was asked at is a line said in a meeting. */
  spoken?: { meeting: string; line: number };
  /** Set by the page: it shows a stretch from the middle of the history, and newer messages wait below. */
  detached?: boolean;
  /** Set by the page: it shows this thread alone, in place of the chat. */
  thread?: number;
  /** The threads of the messages the page asked for; a copy from before threads has none. */
  threads?: Thread[];
  /** Among those the page has already: changed or taken back, or quoting such a one. */
  changed?: Message[];
  /** What this person asked Lumen from here, the last few, oldest first; others are not told. */
  runs?: Run[];
  /** Pinned for everyone in the chat, however old; the one pinned last first. */
  pins: (Carried & { id: string; sender: string; text: string; link?: Card })[];
};
type Person = { id: string; name: string };
type List = { chats: Row[]; names: Record<string, string> };
/** A file or recording that waits to be sent; once in the Drive, its id there. */
export type Waiting = { file: File; voice?: number; upload?: string; uploadedName?: string; /** The files picked along with it. */ more?: File[];
  /** Noted when it was handed over to be sent: the sentence about who reads it stood below it. */ said?: boolean };

const moreSigns = ["😄", "🙏", "👏", "👀", "✅", "🔥", "😮", "😢", "🤔", "💪", "🚚", "📦", "☕"];
// The longest recording of one voice message, in seconds.
const longest = 300;

const pictures = [["house", "Haus"], ["mountain", "Berg"], ["leaf", "Pflanze"], ["ball", "Ball"]] as const;
/** The address of this step names the chat shown, or none: what a reload opens. */
function nameChat(chat: string) {
  const url = new URL(location.href);
  if (url.searchParams.get("app") !== "chat") return;
  // While the address names this chat already, what else it says (a message, a meeting) stays.
  if ((url.searchParams.get("chat") ?? "") !== chat) {
    for (const key of ["chat", "message", "meeting", "accept"]) url.searchParams.delete(key);
    if (chat) url.searchParams.set("chat", chat);
  }
  const message = url.searchParams.get("message");
  history.replaceState({ ...history.state, lumenRoute: { page: "chat", jump: chat ? { kind: "chat", id: chat, ...message ? { task: message } : {} } : null } }, "", url);
}
const isMinutes = (message: Message) => !!message.lumen && message.quote?.note === "meeting";
// How near to the end of a history still is its end, in pixels.
const atEnd = 24;
// A stable function: React calls it only when the element comes and goes.
const keepFocus = (node: HTMLElement | null) => node?.focus({ preventScroll: true });
const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
function day(value: string) {
  const days = ago(value);
  if (days === 0) return tr("Heute");
  if (days === 1) return tr("Gestern");
  return new Date(value).toLocaleDateString(locale(), { weekday: "short", day: "numeric", month: "long", ...(days > 300 ? { year: "numeric" } : {}) });
}
// What a message says in one line: its words, written or spoken, else what it carries or points at. A preview of the
// server holds the spoken ones in `text`.
const snippet = (message: Carried & { text: string; withdrawn?: boolean }, link?: Card) =>
  message.withdrawn ? tr("Nachricht zurückgenommen") : plain(message.text) || message.said?.text || (message.voice ? say("Sprachnachricht {0}", mmss(message.voice)) : message.file?.name ?? (link ? cardTitle(link) : ""));
// Edits, reactions, marks and references come back on every read, including those that were already shown.
// Compare only those JSON values, retaining the inputs of each unchanged bubble.
function keepSame<T>(previous: T | undefined, incoming: T): T {
  return previous !== undefined && JSON.stringify(previous) === JSON.stringify(incoming) ? previous : incoming;
}
/** What a read says about each message, the very same value while it says the same. */
function useSteady<T>(read: () => Map<string, T>, from: unknown) {
  const last = useRef(new Map<string, T>());
  const map = useMemo(() => {
    const next = read();
    for (const [id, value] of next) next.set(id, keepSame(last.current.get(id), value));
    return next;
  }, [from]);
  useLayoutEffect(() => { last.current = map; }, [map]);
  return map;
}
/** What a read of newer messages brings to what the page holds. */
function merged(old: Room, next: Room): Room {
  const added = next.messages.filter(message => !old.messages.some(row => row.seq === message.seq));
  const changed = new Map(next.changed?.map(message => [message.seq, message]));
  const messages = old.messages.map(message => {
    const update = changed.get(message.seq);
    return update ? keepSame(message, update) : message;
  });
  return { ...old, ...next, older: old.older, messages: [...messages, ...added] };
}
/** What a read of newer messages asks with. `bare`: the voice messages the page holds without words, their own or
 *  quoted, by number: only those can still get some, so only they come again. */
function newerThan(have: Room) {
  const bare = have.messages.filter(message => message.voice && message.said?.text === undefined || message.quote?.voice && !message.quote.text).map(message => message.seq);
  return `after=${have.messages.at(-1)!.seq}&from=${have.messages[0].seq}` + (bare.length ? `&bare=${bare.join()}` : "");
}
const literal = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Puts a file into the sender's own Drive and answers what it is there. Where the Drive has one of that name, the server
 *  puts it in as "plan (2).txt": nothing is looked up from here, which a device without the right "drive" may not. */
export async function upload(file: File, owner: string, step: (progress: string) => void, signal: AbortSignal) {
  return uploadDrive<{ id: string; version: number; name: string }>(file, owner, null, undefined,
    (done, total) => step(`${total ? Math.round(done / total * 100) : 100} %`), signal, true);
}
/** The server refuses a message without saying which reference: ask for each, as "In Chat & Meet" does. */
async function unavailable(things: Card[]) {
  const names = await Promise.all(things.map(card => api("/chats/linked?" + new URLSearchParams({ kind: card.kind!, id: card.id! }))
    .then(() => "", e => (e as { status?: number }).status === 404 ? cardLabel(card) : "")));
  return names.filter(Boolean);
}
/** A message of this page that the chat has not read back yet. */
type Sending = Outgoing & {
  session: string; created: string; text: string; reply: Message | null; links: Card[]; attached: Waiting | null;
  /** How far its file is; that a reference of it is not there any more; that its words were changed after a try. */
  progress?: string; gone?: boolean; changed?: boolean;
  /** Its file did not survive a restart of the app: sent again, it would go without it. */
  lost?: boolean;
  /** Its words also ask Lumen: the text of that task. */
  ask?: string;
  /** A file sent before a question names that entry. Only acknowledged files reach the question. */
  forQuestion?: string;
  sentFiles?: Record<string, string>;
  /** No message: a question to Lumen for herself alone, kept until the server has it. */
  alone?: Question;
};
/** All of a question stands here and nothing in the fields of a message, so that no page, also one from before, puts a
 *  word or a file of it into the chat. `files` are those that are not in the Drive yet, `things` what is there. */
type Question = { prompt: string; words: string; files: File[]; things: Attachment[]; after?: string; latest?: boolean; to?: { task: string; job?: string | null }; about?: number };
const questionNames = (question: Question) => [...question.things.map(thing => thing.title), ...question.files.map(file => file.name)];
/** Words being changed in the input: of a message in the chat, or of one that did not go. `bare`: it may have none. */
type Editing = { text: string; bare: boolean; message?: Message; entry?: Sending };
/** A change of a sent message that is on its way (`said` empty) or did not save. */
type Unsaved = { key: string; chat: string; attempt: Editing; said: string };
// What of an entry the app around the page keeps over its restart: its words and references, never a file. An entry that
// had one comes back refused with its words, and goes into the empty input like one whose reference is gone.
const withoutFile = (entry: Sending): Sending => entry.attached
  ? { ...entry, attached: null, gone: true, lost: true, progress: undefined, error: say("Nicht gesendet. Die Datei ist nach dem Neustart nicht mehr da. Bitte erneut anhängen.") }
  : entry.alone?.files.length
  ? { ...entry, alone: { ...entry.alone, files: [] }, lost: true, error: tr("Die Datei ist nach dem Neustart nicht mehr da. Bitte erneut anhängen.") }
  : entry;
const device = deviceStore<Sending>("lumen-chat-unsent", withoutFile), pickedFiles = attachmentStore();
// The device's copy, so that Chat also opens without a connection: the list (under "") and each chat's latest messages.
const copies = chatStore<List | Room>();
/** The chats she can share something into, the one with the newest message first; without a connection those this
 *  device keeps. */
export async function shareTargets(me: string): Promise<Target[]> {
  const list = await api<List>("/chats").catch(async error => await copies.get(me, "") as List | undefined ?? Promise.reject(error));
  return [...list.chats].sort((a, b) => (b.last?.created ?? "").localeCompare(a.last?.created ?? "")).map(chat => {
    const person = chat.members.find(member => member.id !== me)?.id ?? "", group = chat.kind === "group";
    return { id: chat.id, group, icon: chat.icon, person, title: group ? chat.name : list.names[person] ?? tr("Abgeschaltetes Konto"), guests: chat.guests };
  });
}
// The changes this page has on their way; one on the device that is not among them was cut off by a reload.
const flying = new Set<string>();
// Who hears what the server says along with a stored message: that Lumen was not asked, and what is missing for it.
const notices = new Set<(chat: string, said: string) => void>();
// The uploads of this page that can still be called off, by the key of their message.
const uploading = new Map<string, AbortController>();
/** Whether the file of this entry is going into the Drive and not yet there: only then it can be called off. */
const calling = (entry: Sending) => !!entry.progress && entry.progress !== "100 %" && !entry.error && !entry.held;
/** Calls off the upload of a message: it goes (so does what it carried), and what was written after it is sent. */
function callOff(key: string) {
  const stop = uploading.get(key);
  if (!stop) return;
  sending.drop(row => row.key === key);
  stop.abort();
}
const validTask = (task: unknown) => typeof task === "string" && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(task);
// Match the server's stored words (written in chat.rs), not whitespace around the editor's value.
const sameWords = (entry: Sending, text: unknown) => text === entry.text.replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, "").trim();
const unconfirmed = () => new TypeError(tr("Der Server hat keine gültige Antwort gesendet."));
const sending = createOutbox<Sending>(
  async entry => {
    // Only under the sign-in it was written in: after a change nothing goes out by itself.
    if (entry.owner !== person || !csrf || entry.session !== csrf) throw new Error("");
    const session = accountSignal();
    if (entry.alone) return ask(entry, entry.alone, session);
    if (entry.attached) {
      const stop = new AbortController();
      if (!entry.attached.upload) uploading.set(entry.key, stop);
      try {
        if (!entry.attached.upload) {
          const file = await upload(entry.attached.file, entry.owner, progress => sending.patch(entry.key, { progress }), stop.signal);
          entry.attached.upload = file.id;
          entry.attached.uploadedName = file.name;
        }
      } finally { uploading.delete(entry.key); }
      // Called off just as the file arrived: the message is not sent.
      session.throwIfAborted();
      stop.signal.throwIfAborted();
      // With its place in the Drive: after a reload the file is not put there a second time.
      sending.patch(entry.key, { progress: undefined, attached: entry.attached });
    }
    const sent = await api<{ seq: number; text?: string; notice?: string }>(`/chats/${entry.chat}/messages`, {
      text: entry.text, reply_to: entry.reply?.id ?? null, ...(entry.reply?.thread ? { in_thread: true } : undefined), key: entry.key, file: entry.attached?.upload ?? null, voice: entry.attached?.voice ?? null,
      // The same for a picked file, where the sentence stood below it when it was handed over.
      ...entry.attached?.said && !entry.attached.voice && { read: true },
      // Only when it is so: a server that does not know the field (after going back) refuses every message with it.
      // `read`: the card was mine, so the sentence under it said who reads it.
      links: entry.links.map(({ kind, id, own, write }) => ({ kind, id, ...own && { read: true }, ...write && { write: true } })), changed: entry.changed || undefined,
      lumen: entry.ask,
      lumen_files: entry.ask && entry.sentFiles ? Object.values(entry.sentFiles) : undefined,
    }, undefined, session);
    if (!Number.isSafeInteger(sent?.seq) || sent.seq < 1) throw unconfirmed();
    if (entry.changed && !sameWords(entry, sent.text)) throw new Error(tr("Der Server hat keinen passenden Entwurf bestätigt. Die lokale Fassung bleibt erhalten."));
    if (entry.forQuestion && entry.attached?.said) {
      const question = sending.all().find(row => row.key === entry.forQuestion);
      if (question) sending.patch(question.key, { sentFiles: {
        ...question.sentFiles, [entry.key]: entry.attached.uploadedName ?? entry.attached.file.name,
      } });
    }
    if (sent.notice) for (const tell of notices) tell(entry.chat, sent.notice);
    return sent.seq;
  },
  async (error, entry) => {
    if (entry.alone) return { error: (error as Error).message };
    const gone = (error as { status?: number }).status === 404 ? await unavailable(entry.links) : [];
    return gone.length
      ? { gone: true, error: say("Nicht gesendet. Nicht mehr verfügbar: {0}. Bitte aus der Nachricht entfernen und erneut senden.", new Intl.ListFormat(uiLanguage()).format(gone)) }
      : { error: say("Nicht gesendet. {0}", (error as Error).message).trim() };
  },
  {
    // No answer at all, only the gateway's, or a 503 (busy, an update, the storage away): whether it arrived is open,
    // and its key makes another try harmless. Why it waits, where that is known, stands at the entry.
    is: error => noAnswer(error) && (whyWaiting(error) || true),
    // The next try: once the device says it is online, else in a few seconds (the server may be what was away).
    wait: () => new Promise<void>(done => {
      const go = () => { if (!navigator.onLine) return; clearInterval(timer); removeEventListener("online", go); done(); };
      const timer = setInterval(go, 5000);
      addEventListener("online", go);
    }),
  },
  device,
);
/** Puts the files of a question into the Drive, one after the other, then asks; the same key again answers the same
 *  task. */
async function ask(entry: Sending, question: Question, session: AbortSignal) {
  while (question.files.length) {
    const [file, ...files] = question.files;
    // She can call off the file on its way (`uploading`, like the one of a message).
    const stop = new AbortController();
    uploading.set(entry.key, stop);
    let made;
    try {
      made = await Promise.race([
        upload(file, entry.owner, progress => { if (!stop.signal.aborted) sending.patch(entry.key, { progress }); }, stop.signal),
        // Called off, the question says so at once; the Drive lets go of the part behind that.
        new Promise<never>((_, off) => stop.signal.addEventListener("abort", () => off(stop.signal.reason))),
      ]);
      session.throwIfAborted();
      // Called off just as the file arrived.
      stop.signal.throwIfAborted();
    } catch (error) {
      if (!stop.signal.aborted) throw error;
      // That file goes out of the question. Her words and the other attachments stay with it, and nothing is asked.
      sending.patch(entry.key, { alone: { ...question, files }, progress: undefined });
      throw new Error(tr("Abgebrochen."));
    } finally { uploading.delete(entry.key); }
    // Kept with the entry: after a reload the file is not put there a second time.
    question = { ...question, files, things: [...question.things, { id: made.id, kind: "file", revision: made.version, title: made.name, mode: "reference" }] };
    sending.patch(entry.key, { alone: question, progress: undefined });
  }
  const attachments = question.things.map(({ id, kind, revision, mode }) => ({ id, kind, revision, mode }));
  const sent = await api<{ task: string }>(`/chats/${entry.chat}/lumen`, { key: entry.key, prompt: question.prompt, after: question.after, continue_latest: question.latest || undefined, about: question.about,
    // Only when it is so: a server from before does not know the field.
    ...attachments.length ? { attachments } : undefined }, undefined, session);
  if (!validTask(sent?.task)) throw unconfirmed();
  return 0;
}
/** The entry once it is stored or refused; nothing once it is gone. */
const outcome = (key: string) => new Promise<Sending | undefined>(done => {
  const stop = sending.subscribe(() => {
    const row = sending.all().find(row => row.key === key);
    if (row && row.seq === undefined && row.error === undefined) return;
    stop();
    done(row);
  });
});
/** Sends what this person wrote in a page that is gone and that did not leave it, and takes up the device's copy. */
export const resume = (owner: string) => { if (owner !== person) return; back(owner); pickedFiles.clean(); void fromDevice(owner); return sending.restore(owner); };
/** The app around the page (Lumen Desktop, the iPhone app) kept words and what had not left over its restart: they come
 *  back before the first chat shows. What had not left goes back into the outbox, refused (its sign-in is a new one):
 *  the person sends it again or discards it. */
export async function fromApp() {
  const kept = await takeFromApp().catch(() => null);
  if (kept && kept.owner === person) await sending.restore(kept.owner);
}
// "Abmelden": nothing of the account stays on this device, in this page and in every other one that is open.
const stops = new Set<(owner: string) => void>();
function discard(owner: string) {
  if (person === owner) changeAccount(owner);
  leave(owner);
  sending.drop(entry => entry.owner === owner);
  seen.delete(owner);
  for (const stop of stops) stop(owner);
}
const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("lumen-chat-signed-out");
if (channel) channel.onmessage = event => discard(String(event.data));
/** How many messages and changes of this account wait on this device to be sent. */
export const unsentCount = async (owner: string) => new Set([
  ...sending.all().filter(entry => entry.owner === owner && entry.seq === undefined).map(entry => entry.key),
  ...await device.waiting(owner),
  ...(read<Unsaved[]>("unsaved", owner) ?? []).map(row => row.key),
]).size;
export async function signedOut(owner: string) {
  discard(owner);
  channel?.postMessage(owner);
  await Promise.all([device.forget(owner), pickedFiles.forget(owner), copies.forget(owner), forgetShared(owner)]);
}
/** The sign-in ended elsewhere: the copy for reading goes. What has not been sent stays on the device. */
export const forgetCopy = (owner: string) => { toKeep = null; seen.delete(owner); return copies.forget(owner); };
/** What this page has read, per account: a chat opened before shows at once, also without a connection. `heard` tells
 *  whether the server's list has come ("no": asked, no answer). Until then the page shows what the device kept, and
 *  `device` holds the names of that copy: an account the server no longer names is gone with its answer. */
type Seen = { chats: Row[] | null; names: Record<string, string>; rooms: Map<string, Room>; heard: "" | "no" | "yes"; device: Record<string, string> };
const seen = new Map<string, Seen>();
const seenBy = (me: string) => seen.get(me) ?? seen.set(me, { chats: null, names: {}, rooms: new Map(), heard: "", device: {} }).get(me)!;

const lastSeq = (room: Room) => room.messages.at(-1)?.seq ?? 0;
const readIn = (room: Room, me: string) => room.members.find(member => member.id === me)?.read ?? 0;
/** The same words as the unread count in the list, also when a later message is her own. */
const incoming = (message: Message, me: string) => message.sender !== me && !message.note && !message.withdrawn;
/** Unread ones may lie above what the page holds: it does not reach back to where she has read. */
const cut = (room: Room, read: number) => !!room.older && (room.messages[0]?.seq ?? 0) > read + 1;
// the last 100 messages of a chat; more once someone misses older ones without a connection.
const keepRoom = (owner: string, room: Room) =>
  copies.put(owner, room.id, room.messages.length > 100 ? { ...room, messages: room.messages.slice(-100), older: true } : room);
/** The list goes to the device, and with it every chat that has something the device does not. `open` is read, and
 *  kept, by the page itself. the 50 chats with the newest messages. */
async function keepList(owner: string, page: List, open: string) {
  // What is not a chat list does not go to the device: it would be in the way at every later start.
  if (!Array.isArray(page.chats)) return;
  const mine = seenBy(owner);
  await copies.put(owner, "", { chats: page.chats, names: page.names });
  await copies.only(owner, ["", ...page.chats.map(chat => chat.id)]);
  for (const chat of page.chats.slice(0, 50)) {
    if (chat.id === open) continue;
    const have = mine.rooms.get(chat.id) ?? await copies.get(owner, chat.id) as Room | undefined;
    if (have && lastSeq(have) >= (chat.last?.seq ?? 0)) continue;
    if (owner !== person || seen.get(owner) !== mine) return;
    const room = await api<Room>("/chats/" + chat.id);
    // Signed out meanwhile: nothing more is written.
    if (seen.get(owner) !== mine) return;
    mine.rooms.set(room.id, room);
    await keepRoom(owner, room);
  }
}
// One after the other with a rest between: in a busy house the copy may be a few seconds behind.
let toKeep: Parameters<typeof keepList> | null = null;
const keeping = refreshQueue(async () => { if (toKeep) await keepList(...toKeep).catch(() => undefined); }, 5000);
function keep(...next: Parameters<typeof keepList>) { toKeep = next; keeping.request(); tally(next[1]); }
/** Her quiet time holds the notices of this chat: it waits. */
const onHold = (chat: Row) => !!chat.quiet_until && Date.parse(chat.quiet_until) > Date.now();
/** The unread messages of chats that are not muted or archived and do not wait, for the count at "Chat & Meet" (`app-navigation`). */
function tally(page: List) {
  if (Array.isArray(page.chats)) dispatchEvent(new CustomEvent("lumen-unread", { detail: page.chats.reduce((sum, chat) => sum + (chat.muted || chat.archived || onHold(chat) ? 0 : chat.unread), 0) }));
}
/** Reads the list while another app is open: that tells the others their messages arrived, and keeps the copy. */
export const receive = (owner: string) => api<List>("/chats").then(page => keep(owner, page, ""));
/** The device's copy into the page, where the page holds nothing yet. `listed` hears of the list before the chats
 *  in it are read: a page that waits for its list shows this one. */
export async function fromDevice(owner: string, listed?: (list: List) => void) {
  const kept = seenBy(owner);
  const list = await copies.get(owner, "") as List | undefined;
  // Signed out meanwhile: nothing of the account comes back into the page.
  if (!list || seen.get(owner) !== kept) return;
  kept.chats ??= list.chats;
  kept.device = list.names;
  listed?.(list);
  const rooms = await Promise.all(list.chats.map(chat => copies.get(owner, chat.id) as Promise<Room | undefined>));
  for (const room of rooms) if (room && !kept.rooms.has(room.id)) kept.rooms.set(room.id, room);
}

type Arrival = "sent" | "delivered" | "read";
/** How far a message got with everyone who is in the chat, has an account and could see it. With nobody left of those
 *  (removed, or removed and added again) there is no tick: Lumen keeps no reading marks of people who left, and one
 *  tick would say a message that was read is only "sent". */
function arrival(message: Message, members: Member[], names: Record<string, string>, me: string): Arrival | null {
  const others = members.filter(member => member.id !== me && member.id in names && member.since < message.seq);
  if (!others.length) return null;
  if (others.every(member => member.read >= message.seq)) return "read";
  return others.every(member => Math.max(member.read, member.delivered) >= message.seq) ? "delivered" : "sent";
}
function Ticks({ state }: { state: Arrival | null }) {
  if (!state) return null;
  const Icon = state === "sent" ? Check : CheckCheck;
  const label = state === "sent" ? tr("gesendet") : state === "delivered" ? tr("angekommen") : tr("gelesen");
  return <span className={"ch-ticks " + state} role="img" aria-label={label}><Icon size={15} aria-hidden="true" /></span>;
}
/** A file that did not load: gone, or only out of reach for want of a connection. Then it is tried again with one. */
function useGone() {
  const [gone, setGone] = useState(false);
  useEffect(() => gone ? liveRefresh(() => setGone(false), 60000, () => false) : undefined, [gone]);
  const said = gone && <span className="ch-gone">{tr(navigator.onLine && liveConnected() ? "Diese Datei ist nicht mehr verfügbar." : "Ohne Verbindung nicht verfügbar.")}</span>;
  return [said, () => setGone(true)] as const;
}
/** `ask`: her press on „Als Text“, where the server can write it down. */
function Voice({ src, seconds, said, ask }: { src: string; seconds: number; said?: Carried["said"]; ask?: () => void }) {
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false), [at, setAt] = useState(0), [gone, missing] = useGone();
  // Only the player gives way: the words are there to be read without the sound.
  return <>{gone || <div className="ch-voice">
    <button type="button" aria-label={playing ? say("Sprachnachricht {0} anhalten", mmss(seconds)) : say("Sprachnachricht {0} anhören", mmss(seconds))}
      onClick={() => { const player = audio.current!; if (player.paused) void player.play().catch(() => setPlaying(false)); else player.pause(); }}>
      {playing ? <Pause size={18} aria-hidden="true" /> : <Play size={18} aria-hidden="true" />}
    </button>
    <span className="ch-wave" aria-hidden="true">{Array.from({ length: 24 }, (_, bar) => <i key={bar} className={bar < at * 24 ? "on" : undefined} />)}</span>
    <small>{mmss(seconds)}</small>
    <audio ref={audio} src={src + "?preview=1"} preload="none" onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setAt(0)}
      onTimeUpdate={event => setAt(event.currentTarget.currentTime / seconds)} onError={missing} />
  </div>}
  {said && (said.text !== undefined ? <SaidText text={said.text} />
    : said.waiting ? <p className="ch-said-note" role="status">{tr("Wird zu Text …")}</p>
      : <>{said.failed && <p className="ch-said-note">{tr("Der Text ließ sich nicht schreiben.")}</p>}
        {ask && <button type="button" className="ch-quiet ch-astext" onClick={ask}>{said.failed ? tr("Erneut versuchen") : tr("Als Text")}</button>}</>)}
  </>;
}
/** `from`: a file of Drive its sender lets be read here, not one attached from a device. */
function Attached({ src, file, from, show }: { src: string; file: NonNullable<Carried["file"]>; from?: string; show: () => void }) {
  const [gone, missing] = useGone();
  if (gone) return gone;
  const lent = from && [tr("Drive"), tr("von {0}").replace("{0}", () => from), tr("hier nur lesen")].join(" · ");
  if (/^image\/(png|jpeg|webp|gif)$/.test(file.mime)) return <>
    <button type="button" className="ch-picture" aria-haspopup="dialog" onClick={show}>
      <img src={src + "?preview=1"} alt={file.name} loading="lazy" onError={missing} />
    </button>
    {lent && <small className="ch-lent">{lent}</small>}
  </>;
  const card = <a className="ch-file" href={src} download={file.name}><FileText size={22} aria-hidden="true" /><span><b>{file.name}</b><small>{[bytes(file.size), lent].filter(Boolean).join(" · ")}</small></span></a>;
  // A film plays in the chat, with its length and the slider of the browser; under it the file to take along.
  if (/^video\/(mp4|webm|ogg)$/.test(file.mime)) return <>
    <video className="ch-video" controls playsInline preload="metadata" src={src + "?preview=1"} aria-label={file.name}
      // What this browser cannot play, or what is gone: no empty box, the file stays below.
      onError={event => { event.currentTarget.style.display = "none"; }} />
    {card}
  </>;
  return card;
}
const asPhoto = (row: Picture) => ({ id: row.src, name: row.name, mime: row.mime, ready: true }) as Partial<Photo> as Photo;
const pictureSource = (photo: Photo) => photo.id + "?preview=1";
function Pictures({ value, pick }: { value: string; pick: (icon: string) => void }) {
  return <div className="ch-pictures" role="group" aria-label={tr("Bildzeichen")}>
    {pictures.map(([id, label]) => <button type="button" key={id} aria-pressed={value === id} aria-label={tr(label)} title={tr(label)} onClick={() => pick(id)}>
      <AppIcon name={"group-" + id} size={30} />
    </button>)}
  </div>;
}

const isAt = (row: Message, place: string) => row.id === place || String(row.seq) === place;
const address = (chat: string, thread: number | undefined, query: string) => {
  const all = [query, thread ? "thread=" + thread : ""].filter(Boolean).join("&");
  return "/chats/" + chat + (all && "?" + all);
};


function grouped<T extends { message: string }>(rows: T[]) {
  const groups = new Map<string, T[]>();
  for (const row of rows) {
    if (!groups.has(row.message)) groups.set(row.message, []);
    groups.get(row.message)!.push(row);
  }
  return groups;
}
const noLinks: Link[] = [], noReactions: Room["reactions"] = [], noSteps: Line[] = [];
const answered = (many: number) => many === 1 ? tr("1 Antwort") : say("{0} Antworten", String(many));
type BubbleActions = {
  thread: (seq: number) => void; select: (key: string, on: boolean) => void;
  setMenu: (key: string) => void; setWanted: (key: string) => void;
  enlarge: (src: string) => void;
  readScript: (meeting: string, at?: number) => void; openRead: (message: Message, link: Link) => void;
  prepare: (seq: number, words: string) => void; askAbout: (label: string) => void;
  change: (path: string, body: unknown, method?: string) => void; grant: (key: string, link: Link) => void;
};

/** A receipt, a search hit or a menu changes just the bubbles it belongs to. Events always use the
 *  current input, even when the displayed message has stayed the same since the chat opened. */
const Bubble = memo(function Bubble({ message, me, open, group, names, events, same, selected, checked, found,
  expanded, state, forwarded, quoted, quoteLink, links, made, mark, steps, given, pinned, speech, busy, granted, guests, replies, children }: {
  message: Message; me: string; open: string; group: boolean; names: Record<string, string>; events: RefObject<BubbleActions>;
  same: boolean; selected: boolean; checked: boolean; found: boolean; expanded: boolean; state: Arrival | null;
  forwarded?: string | null; quoted: boolean; quoteLink?: Link; links: Link[]; made: Link[]; mark?: Mark; steps: Line[];
  given: Room["reactions"]; pinned: boolean; speech?: boolean; busy: boolean; granted: Record<string, string>;
  guests: boolean; replies: number; children: ReactNode;
}) {
  useLanguage();
  const own = message.sender === me, key = message.id ?? String(message.seq);
  const nameOf = (id: string) => names[id] ?? tr("Abgeschaltetes Konto");
  const quoteName = (id: string) => id === me ? tr("Du") : nameOf(id);
  const author = (row: { sender: string; lumen?: boolean }) => row.lumen ? "Lumen" : quoteName(row.sender);
  const behalf = !message.lumen ? "" : own ? tr("auf deine Bitte") : say("auf Bitte von {0}", nameOf(message.sender));
  const minutes = isMinutes(message);
  const mine = (sign: string) => !!given.find(row => row.sign === sign)?.who.includes(me);
  const react = (sign: string) => { events.current.setMenu(""); events.current.change(`/messages/${message.id}/reactions`, { sign, on: !mine(sign) }); };
  const src = `/api/chats/${open}/messages/${message.id}/file`;
  /** The words of a message with the people they name set off. */
  function spoken(words: string, mentions?: string[]) {
    const called = [...(mentions ?? []).flatMap(id => names[id] ? [names[id]] : []), "Lumen"].sort((a, b) => b.length - a.length);
    const mine = names[me]?.toLocaleLowerCase();
    return words.split(new RegExp(`(?<![\\p{L}\\p{N}_])(@(?:${called.map(literal).join("|")}))(?![\\p{L}\\p{N}_-])`, "giu"))
      .map((part, at) => at % 2 ? <span key={at} className={"ch-mention" + (part.slice(1).toLocaleLowerCase() === mine ? " me" : "")}>{part}</span> : part);
  }
  /** The words of the minutes: a time in them opens the transcript at its line. */
  const minuteWords = (words: string, meeting: string | null | undefined, mentions?: string[]) => !meeting ? spoken(words, mentions)
    : parts(words).map((part, at) => typeof part === "string" ? <Fragment key={at}>{spoken(part, mentions)}</Fragment>
      : <button key={at} type="button" className="ch-stamp" aria-label={say("Beleg bei {0} zeigen", part.stamp)} onClick={() => events.current.readScript(meeting, part.seconds)}>{part.stamp}</button>);
  return <article className={"ch-message" + (own ? " own" : "") + (same ? " same" : "") + (message.lumen ? " lumen" : "") + (checked && !message.withdrawn ? " selected" : "") + (found ? " found" : "")} data-message={key} tabIndex={-1} aria-label={`${message.lumen ? "Lumen " + behalf : own ? tr("Du") : nameOf(message.sender)}, ${clock(message.created)}`}>
    <div className="ch-line">
      {selected && !message.withdrawn && <label className="ch-select">
        <input type="checkbox" checked={checked} aria-label={say("Nachricht auswählen: {0}", snippet(message, links[0]).slice(0, 60))}
          onChange={event => events.current.select(key, event.target.checked)} />
      </label>}
      <div className={"ch-bubble" + (minutes ? " ch-minutes" : "")}>
        {message.lumen ? <span className="ch-sender ch-by"><LumenHalo size={14} />Lumen<small>{behalf}</small></span>
          : !own && group && !same && <span className={"ch-sender p" + tint(message.sender)}>{nameOf(message.sender)}</span>}
        {message.forwarded && <span className="ch-forwarded"><Forward size={12} aria-hidden="true" />{forwarded}</span>}
        {message.withdrawn && <p className="ch-withdrawn">{tr("Nachricht zurückgenommen")}</p>}
        {minutes && <h3>{tr("Protokoll der Besprechung")}</h3>}
        {quoted && !minutes && (message.quote
          ? <button className={"ch-quote p" + tint(message.quote.sender)} onClick={() => events.current.setWanted(message.reply!)}><b>{author(message.quote)}</b><span>{snippet(message.quote, quoteLink)}</span></button>
          : <span className="ch-quote"><span>{tr("Nachricht von vor deinem Beitritt")}</span></span>)}
        {message.text && <Words text={message.text} mark={words => minutes ? minuteWords(words, message.quote?.meeting, message.mentions) : spoken(words, message.mentions)} />}
        {message.file && (message.voice ? <Voice src={src} seconds={message.voice} said={message.said} ask={speech ? () => void events.current.change(`/messages/${message.id}/text`, {}) : undefined} />
          : <Attached src={src} file={message.file} show={() => events.current.enlarge(src)} />)}
        {links.map((link, at) => {
          if (!link.read || link.kind !== "file") return <LinkCard key={at} card={link} at={`/?app=chat&chat=${open}&message=${message.id}`}
            from={link.read || link.write ? nameOf(message.sender) : undefined} onClick={link.read || link.write ? () => events.current.openRead(message, link) : undefined} />;
          // A file of Drive its sender lets be read is shown and loaded like an attached one.
          const file = { name: link.title!, mime: link.mime!, size: link.size! };
          const path = `/api/chats/${open}/messages/${message.id}/things/file/${link.id}/content`;
          return <Attached key={link.id} src={path} file={file} from={nameOf(message.sender)} show={() => events.current.enlarge(path)} />;
        })}
        {minutes && <button type="button" className="secondary ch-mytasks" onClick={() => events.current.prepare(message.seq, tr("Leg aus dem Protokoll an, was mich betrifft: Aufgaben, Termine und Mail-Entwürfe. Frag am Freitag nach, was noch offen ist."))}><LumenHalo size={16} />{tr("Auftrag vorbereiten")}</button>}
        <span className="ch-meta">{pinned && <span role="img" aria-label={tr("angeheftet")} title={tr("angeheftet")}><Pin size={11} aria-hidden="true" /></span>}{message.edited && <span>{tr("bearbeitet")}</span>}<time dateTime={message.created}>{clock(message.created)}</time>{own && !message.withdrawn && <Ticks state={state} />}</span>
      </div>
      {!message.withdrawn && <button className="ch-more" aria-label={say("Aktionen: {0}", snippet(message, links[0]).slice(0, 60))} aria-expanded={expanded} onClick={() => events.current.setMenu(expanded ? "" : key)}><MoreHorizontal size={16} aria-hidden="true" /></button>}
    </div>
    {given.length > 0 && <div className="ch-reacts">
      {given.map(row => { const who = row.sign + ": " + row.who.map(quoteName).join(", "); return <button key={row.sign} aria-pressed={mine(row.sign)} aria-label={who} title={who} onClick={() => react(row.sign)}>{row.sign} {row.who.length}</button>; })}
    </div>}
    <UnseenList links={links} nameOf={nameOf}>
      {links.map(link => <Fragment key={"rights" + link.id}>
        {link.blind && <Unseen link={link} who={link.blind.map(nameOf)} several={links.length > 1} guests={guests} busy={busy} open={() => void events.current.grant(key, link)} />}
        {!link.blind && granted[key + link.id] && <p className="lk-unseen" role="status">{granted[key + link.id]}</p>}
      </Fragment>)}
    </UnseenList>
    <Readable links={links.filter(link => link.readable)} several={links.length > 1} busy={busy}
      stop={link => void events.current.change(`/messages/${message.id}/access`, { kind: link.kind, id: link.id }, "DELETE")}
      write={(link, on) => void events.current.change(`/messages/${message.id}/access`, { kind: link.kind, id: link.id, write: true }, on ? "POST" : "DELETE")} />
    {links.map(link => link.ended && !link.blind && !link.readable && <p className="lk-unseen" role="status" key={"ended" + link.id}>
      {(links.length > 1 ? say("„{0}“", link.title!) + ": " : "") + tr("Freigabe beendet.")}
    </p>)}
    {(made.length > 0 || mark || steps.length > 0) && <div className="lk-made">
      {mark && <MarkChip mark={mark} done={made.some(link => link.kind === "project")} ask={() => events.current.askAbout(mark.label)} />}
      {made.map((link, at) => <MadeChip key={at} card={link} at={`/?app=chat&chat=${open}&message=${message.id}`} />)}
      <MadeSteps lines={steps} />
    </div>}
    {replies > 0 && <button type="button" className="ch-replies" data-thread={message.seq} title={tr("Faden öffnen")}
      onClick={() => events.current.thread(message.seq)}>{answered(replies)}</button>}
    {children}
  </article>;
});

export function Chat({ me, jump, watch, opened }: { me: string; jump?: { id: string; task?: string; meeting?: string; accept?: true }; watch?: (chat: string) => void; opened?: (chat: string) => void }) {
  const language = useLanguage();
  const kept = seenBy(me);
  const [chats, setChats] = useState<Row[] | null>(kept.chats);
  const [served, setNames] = useState<Record<string, string>>(kept.names);
  const [online, setOnline] = useState(navigator.onLine);
  const [heard, setHeard] = useState(kept.heard);
  const names = useMemo(() => heard === "yes" ? served : { ...kept.device, ...served }, [heard, served, kept.device]);
  const [open, setOpen] = useState("");
  const [room, setRoom] = useState<Room | null>(null);
  const [filter, setFilter] = useState<"all" | "groups">("all");
  const [shelf, setShelf] = useState<boolean>();
  const [side, setSide] = useState<"" | "add" | "info" | "lumen" | "script" | "read">("");
  // What the reading view shows: one reference of a message of this chat, and who sent it.
  const [thing, setThing] = useState<{ message: string; kind: string; id: string; from: string; write?: boolean }>();
  // The transcript read beside the chat: which meeting, and the time of the minutes that opened it. `visit` opens it anew.
  const [script, setScript] = useState<{ meeting: string; at?: number; line?: number; visit: number }>();
  const opener = useRef<HTMLElement | null>(null);
  /** The picture that is shown large, by its address. Out of „Geteiltes“ with the pictures of that list and the way to
      its message; else it is one of the pictures of the messages the chat holds. */
  const [viewed, setViewed] = useState<{ src: string; among?: Picture[]; show?: (message: string) => void } | null>(null);
  // It goes with its chat or thread: another in its place, and it does not come back by itself.
  useEffect(() => setViewed(null), [open, room?.thread]);
  const [pending, setPending] = useState<Card[]>([]);
  const [dropping, setDropping] = useState(false);
  const [wanted, setWanted] = useState("");
  // The search of this chat as a bar under its head, and the number of the message it stands on.
  const [finding, setFinding] = useState(false), [hit, setHit] = useState("");
  const lens = useRef<HTMLButtonElement>(null), up = useRef<HTMLButtonElement>(null);
  const [projects, setProjects] = useState<{ id: string; title: string; archived?: boolean }[]>([]);
  const [granted, setGranted] = useState<Record<string, string>>({});
  // The message something is being made from, and what was said after the last one.
  const [making, setMaking] = useState<Message | null>(null), [madeSaid, setMadeSaid] = useState("");
  // Text files made of words that were too long for a message: said below them while they wait.
  const tooLong = useRef(new WeakSet<File>());
  const [dialog, setDialog] = useState<"chat" | "group" | "add" | "leave" | "withdraw" | "guest" | "sees" | "">("");
  const [guestSeen, setGuestSeen] = useState<ChatGuest>();
  const [people, setPeople] = useState<Person[]>([]);
  const [picture, setPicture] = useState("house");
  const [text, setText] = useState("");
  const [reply, setReply] = useState<Message | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [withdrawing, setWithdrawing] = useState<Message | null>(null);
  const [forwarding, setForwarding] = useState<Message[] | null>(null);
  const [selected, setSelected] = useState<Set<string> | null>(null);
  // What she last looked at in a chat, a mark or her next appointment: the panel offers the sentence that follows.
  const [follow, setFollow] = useState<{ chat: string; label: string; words: string; mark?: string; bare?: boolean } | null>(null);
  // Changes that did not save, until the input of their chat is free to take them back; on the device too.
  const lost = () => (read<Unsaved[]>("unsaved", me) ?? []).map(row => row.said || flying.has(row.key) ? row : { ...row, said: tr("Nicht gespeichert.") });
  const [unsaved, setUnsaved] = useState<Unsaved[]>(lost);
  const keepUnsaved = (change: (old: Unsaved[]) => Unsaved[]) => {
    const next = change(lost());
    keepOn("unsaved", me, "", next.length ? next : null);
    setUnsaved(next);
  };
  // For "@": where the cursor is, whether the input has it, the marked person and the "@" that was waved off.
  const [caret, setCaret] = useState(0), [typing, setTyping] = useState(false), [choice, setChoice] = useState(0), [shut, setShut] = useState(-1);
  // "@Lumen": in which chats she asks only for herself, and what she asked so that has not been read back yet.
  const [alone, setAlone] = useState<Record<string, boolean>>(() => read<Record<string, boolean>>("alone", me) ?? {});
  // A sentence for Lumen about a chat that may not stand yet: „Warum?“ on the card at the top of the list, „Was hab
  // ich verpasst?“ in a meeting.
  // `fresh`: the sentence is about what is new for her, from the first message she had not read.
  const [toAsk, setToAsk] = useState<{ chat: string; words: string; meeting?: string; fresh?: boolean }>();
  // Counts the sentences put into the panel from outside: it reads its input anew.
  const [filled, setFilled] = useState(0);
  // A tapped source puts the panel away to show what it names (the message on a phone, a transcript everywhere); this is
  // the way back to it.
  const [back, setBack] = useState(false);
  // On a phone the info makes way when she jumps out of „Geteiltes“: what she had read of the list, where she stood in
  // it and on which entry, for the way back.
  const [away, setAway] = useState<{ chat: string; found: SharedPage; meeting?: number; top: number; entry: number }>();
  const waited = useRef(false);
  waited.current = !!away;
  const [menu, setMenu] = useState(""), [moreOf, setMoreOf] = useState("");
  // "Neu ab hier": the first message of others she had not read when this chat came up; the line stays there while the
  // chat is open. Only the server's first answer says it (a copy from this device may not hold the new ones yet), and
  // only after it is the chat marked as read.
  const [line, setLine] = useState({ chat: "", from: 0 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [refused, setRefused] = useState("");
  const [waiting, setWaiting] = useState<Waiting | null>(null);
  const queued = useSyncExternalStore(sending.subscribe, sending.all);
  const [recording, setRecording] = useState<number | null>(null);
  const take = useRef<{ chat: string; stop: AbortController; then: "" | "send" | "keep" | "drop"; over: boolean } | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  // Something of the page itself being dragged, such as a picture of a message: that is no new file.
  const ownDrag = useRef(false);
  const current = useRef("");
  useEffect(() => { opened?.(open); }, [open]);
  const shown = useRef<Room | null>(null);
  // The file or recording picked for a chat waits there like its words, also over a reload (`pick`). `looked` is the
  // chat whose file has been read back from the device; `restored` that what had not left has been.
  const files = useRef(new Map<string, Waiting | null>());
  const additions = useRef(new Map<string, File[]>());
  const [looked, setLooked] = useState(""), [restored, setRestored] = useState(false);
  // What another app shared, on its way into the input of the chat she chose.
  const [arrived, setArrived] = useState<(NonNullable<typeof offered.share> & { chat: string })[]>([]);
  // "In Chat teilen" without a chat: this thing goes into the one begun next.
  const first = useRef<Card>(undefined);
  // What another app shared while there was no chat: it goes into the one she then makes.
  const firstShare = useRef<NonNullable<typeof offered.share>>(undefined);
  const stream = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  // The chat as it was, where it stood and its line, while one of its threads takes its place. `input`: what stood in the input
  // on the way in, unless she went in to answer.
  const chatWas = useRef<{ room: Room; top: number | "end"; line: { chat: string; from: number }; input?: { text: string; pending: Card[]; waiting: Waiting | null; recording: boolean; reply: Message | null } } | null>(null);
  const queue = useRef<ReturnType<typeof refreshQueue> | null>(null);
  // Where the reader is, so that newer or older messages never move what they are reading.
  const place = useRef<"end" | "follow" | number | { height: number; top: number } | { row: HTMLElement; top: number } | null>("end");
  // What the history measured last, after every scroll and drawing: whoever was at its end then stays there when it grows
  // or its room shrinks, and who reads further up is not moved. A scroll that arrives after the room has changed does
  // not count: the size watcher answers that change.
  const measured = useRef({ height: 0, room: 0, top: 0 });
  // The chat just chosen, or the thread just opened in it, until it stands at „Neu ab hier“.
  const landing = useRef("");
  // Going to another place of the history: reads that started before it count no more, and none starts meanwhile.
  const turn = useRef(0);
  const seeking = useRef(false);
  // The `turn` a next page is on its way for (one of an earlier turn holds nothing back), and the end of the history it
  // was last asked from: not asked again there until she has scrolled up meanwhile, so a failed read does not go round
  // and round.
  const coming = useRef(-1), reached = useRef("");
  current.current = open;
  shown.current = room;

  // A chat opened without this device's copy (`choose`, `fresh`): where reading it fails, the copy shows after all.
  const copyInstead = useCallback((id: string) => {
    const copy = kept.rooms.get(id);
    if (shown.current || !copy) return;
    shown.current = copy; place.current = "end"; setRoom(copy);
  }, []);
  const failed = useCallback((e: unknown) => setError((e as Error).message), []);
  // A read that works again takes back only what a failed read said, never why sending or sharing did not work.
  const unread = useRef("");
  const readFailed = useCallback((e: unknown) => { unread.current = (e as Error).message; failed(e); }, [failed]);
  // A read the page does by itself says nothing while the connection is gone: Lumen says that above the chat.
  const behind = useCallback((e: unknown) => { if (!noAnswer(e) || liveConnected()) readFailed(e); }, [readFailed]);
  const named = useCallback((more: Record<string, string>) => setNames(old => Object.keys(more).some(id => old[id] !== more[id]) ? { ...old, ...more } : old), []);
  const nameOf = (id: string) => names[id] ?? tr("Abgeschaltetes Konto");

  const loadList = useCallback(async () => {
    const page = await api<List>("/chats").catch(error => {
      if (kept.heard !== "yes") setHeard(kept.heard = "no");
      throw error;
    });
    setHeard(kept.heard = "yes"); named(page.names); setChats(page.chats); keep(me, page, current.current);
  }, [named]);

  const drawLine = useCallback((chat: Room) => {
    const read = readIn(chat, me);
    // Where the first unread one is above the page (a jump into the middle), no line stands before the first one on it.
    const from = cut(chat, read) ? read + 1 : chat.messages.find(message => message.seq > read && incoming(message, me))?.seq ?? 0;
    setLine(old => old.chat === chat.id ? old : { chat: chat.id, from });
  }, [me]);

  // The open chat: all of its latest page at first, afterwards only what came after the newest one shown. A stretch from
  // the middle of the history stays as it is, only what changed in it arrives.
  const loadRoom = useCallback(async () => {
    const id = current.current, at = turn.current;
    if (!id || seeking.current) return;
    const have = shown.current?.id === id ? shown.current : null;
    const last = have?.messages.at(-1)?.seq;
    try {
      const next = await api<Room>(address(id, have?.thread, last ? newerThan(have!) + (have!.detached ? `&to=${last}` : "") : ""));
      if (current.current !== id || turn.current !== at) return;
      // The next ones arrived meanwhile: this answer's references end before them. Read again.
      if (have?.detached && shown.current?.messages.at(-1)?.seq !== last) return void queue.current?.request();
      // Removed and added again meanwhile: what the page holds goes, and it reads what she can read now.
      const joinedAt = (room: Room) => room.members.find(member => member.id === me)?.since;
      if (have && joinedAt(have) !== joinedAt(next)) {
        kept.rooms.delete(id); void copies.put(me, id, null); shown.current = null; setRoom(null); queue.current?.request();
        return;
      }
      const element = stream.current;
      // A hidden list measures nothing: it says nothing about where she stands.
      // A first read goes to the end, and from there to „Neu ab hier“. What a later one brings takes her along (`takeAlong`).
      if (!have || landing.current === id && !have.detached && element?.clientHeight && element.scrollHeight - element.scrollTop - element.clientHeight < atEnd) place.current = "end";
      else if (!have.detached) place.current ??= "follow";
      const now = last ? merged(have!, next) : next, read = readIn(now, me);
      const scrolled = !!element?.clientHeight && element.scrollHeight - element.scrollTop - element.clientHeight >= 80;
      // A chat just chosen with more unread than these hold, and not scrolled up since: it opens around where she has
      // read, as from the middle of the history. The device and this visit keep its newest ones all the same.
      if (landing.current === id && !scrolled && cut(now, read)) {
        kept.rooms.set(id, now); void keepRoom(me, now);
        return await seek(id, undefined, read);
      }
      named(next.names);
      drawLine(now);
      setRoom(old => !last || old?.id !== id ? { ...next, thread: have?.thread } : { ...merged(old, next), detached: old.detached && next.more });
      setError(old => old === unread.current ? "" : old);
      if (next.more && !have?.detached) queue.current?.request();
    } catch (e) {
      if (current.current !== id) return;
      // Removed from the chat: nothing of it stays on the screen.
      if ((e as { status?: number }).status === 404) {
        const left = have?.name ?? kept.chats?.find(chat => chat.id === id)?.name;
        setOpen(""); setRoom(null); setSide(""); setDialog(""); setEditing(null); setStatus(left ? say("Du gehörst nicht mehr zu „{0}“.", left) : tr("Du gehörst nicht mehr zu diesem Chat."));
        forget(id);
      } else { copyInstead(id); behind(e); }
    }
  }, [named, behind, drawLine]);

  // The list this device kept stands until the server's is here, also at the first start of a visit. Never over it.
  useEffect(() => {
    if (!kept.chats) void fromDevice(me, list => setChats(old => old ?? list.chats));
  }, [me]);

  useEffect(() => {
    // A short rest: a message that follows another one at once should not wait a quarter of a second to show.
    const updates = refreshQueue(() => Promise.all([loadList().catch(behind), loadRoom()]).then(() => undefined), 50);
    queue.current = updates;
    updates.request();
    const back = () => { if (document.visibilityState === "visible") updates.request(); };
    const connection = () => { setOnline(navigator.onLine); if (navigator.onLine) updates.request(); };
    addEventListener("online", connection);
    addEventListener("offline", connection);
    document.addEventListener("visibilitychange", back);
    // The event stream says when to read; the slow interval catches an event it may have passed over.
    // While she waits for Lumen here, its progress counts too.
    const stop = liveRefresh(updates.request, 15000, kind => kind.startsWith("chat.") || kind.startsWith("task.") && !!shown.current?.runs?.some(active), true);
    return () => {
      stop(); updates.dispose(); queue.current = null; document.removeEventListener("visibilitychange", back);
      removeEventListener("online", connection); removeEventListener("offline", connection);
    };
  }, [loadList, loadRoom, behind]);

  // A closed column has no reader for the running answer. Catch up when she opens it.
  useEffect(() => {
    if (side === "lumen" && !isDesktopPresentation() && !isMobilePresentation() &&
        shown.current?.runs?.some(run => !run.message && run.state === "running")) queue.current?.request();
  }, [side]);

  function measure() {
    const box = stream.current;
    if (box?.clientHeight) measured.current = { height: box.scrollHeight, room: box.clientHeight, top: box.scrollTop };
  }
  /** The row that shows a message; of a thread the chat has one line, at its newest answer. */
  function rowsOf(box: HTMLElement) {
    const rows = new Map(Array.from(box.querySelectorAll<HTMLElement>("[data-message],.ch-thread[data-thread]"), row => [row.dataset.message ?? "thread " + row.dataset.thread, row]));
    return (message: Message) => rows.get(message.thread && !room!.thread
      ? newestIn.get(message.thread) === message.seq ? "thread " + message.thread : ""
      : String(message.id ?? message.seq));
  }
  /** Of those waiting for her: not yet on the screen. */
  const unseen = (message: Message) => incoming(message, me) && message.seq > readTo && !stood.current.has(message.seq);
  /** Where something above the view grew, the browser has moved the position along already: that is no step to the end. */
  const wasAtEnd = (box: HTMLElement) => !!measured.current.room && measured.current.height - Math.min(box.scrollTop, measured.current.top) - measured.current.room < atEnd;
  /** What was read takes whoever stood at the end along, but not past the first she has not had in view, however much
      came at once. What she passed over above the view holds nothing. */
  function takeAlong(box: HTMLElement) {
    if (!wasAtEnd(box)) return;
    const top = box.getBoundingClientRect().top, waiting = room?.messages.filter(unseen) ?? [], row = waiting.length ? rowsOf(box) : undefined;
    const first = waiting.map(message => row!(message)?.getBoundingClientRect()).find(at => at && at.bottom > top);
    if (first) box.scrollTop += Math.max(0, first.top - top - 8); else box.scrollTop = box.scrollHeight;
  }
  function keepEnd() {
    const box = stream.current;
    if (!box?.clientHeight) return;
    if (wasAtEnd(box)) box.scrollTop = box.scrollHeight;
    measure();
  }
  // Something was drawn that should have taken her along while the history was hidden.
  const covered = useRef(false);
  useLayoutEffect(() => {
    const element = stream.current, at = place.current;
    // A list hidden behind the side view (a phone) takes no position: it waits until it shows.
    if (!element?.clientHeight) { covered.current ||= at === "follow"; return; }
    if (room?.id !== open) { if (place.current === "end") element.scrollTop = element.scrollHeight; return; }
    if (at !== null) {
      if (at === "follow") takeAlong(element);
      else if (typeof at === "object" && "row" in at) element.scrollTop += at.row.getBoundingClientRect().top - at.top;
      else element.scrollTop = at === "end" ? element.scrollHeight : typeof at === "number" ? at : element.scrollHeight - at.height + at.top;
      place.current = null;
      measure();
    }
    // The server has said where „Neu ab hier“ stands: a chat just chosen goes there, unless she has scrolled meanwhile.
    if (landing.current === open && line.chat === open) {
      landing.current = "";
      const mark = element.querySelector(".ch-new");
      if (mark && at === "end") element.scrollTop += mark.getBoundingClientRect().top - element.getBoundingClientRect().top - 8;
    }
    // Words under a message that did not go, a reaction, a card that came: whoever was at the end stays there.
    keepEnd();
  }, [room, open, queued, side, line]);
  // It shows again without any of these, as where a meeting over it ends or gets the chat beside it: that happens now,
  // before the page counts what she has in view (`look`).
  useLayoutEffect(() => {
    const element = stream.current;
    if (!covered.current || !element?.clientHeight) return;
    covered.current = false;
    if (place.current === "follow") { takeAlong(element); place.current = null; measure(); }
  });

  // Read is what she has really had in front of her: the chat on a visible page, the end of its history in view, nothing
  // lying over it. Scrolled up, behind Lumen's sheet of a phone, a dialog or a meeting: not yet.
  const newest = room?.id === open ? room.messages.at(-1)?.seq ?? 0 : 0;
  const readTo = room?.members.find(member => member.id === me)?.read ?? 0;
  // Passing over is not reading, however she got there (a dragged scrollbar, a wide swipe, a jump, a burst of new
  // ones): of those waiting for her in the open chat, the numbers of the ones that have stood on the screen.
  const stood = useRef(new Set<number>());
  // Changed ones that name this person: one of them may have been named only after reading it.
  const called = room?.id === open ? room.messages.filter(message => message.edited && message.mentions?.includes(me)).map(message => message.seq).join() : "";
  // What this page has said it read, so that the next scroll does not say it again; and which of the changed ones.
  const told = useRef(""), toldCalled = useRef("");
  // Something new waits below what she reads: „Zu den neuesten“ leads there.
  const [under, setUnder] = useState(false);
  const tellRead = (body: object) => void api("/chats/" + open + "/read", body).then(
    // With the event stream the server says what changed; reading once more here would be the second time.
    () => { if (!liveConnected()) queue.current?.request(); }, () => { told.current = toldCalled.current = ""; });
  // She has the chat open: what she left unread stays so while she reads on in it.
  const sayRead = (seq: number) => tellRead({ seq, stays: true });
  // Opening it is what takes that away: once, at the server's first answer after she chose it, which draws the line
  // (`drawLine`). A thread and the way back from it draw lines too and leave it.
  const justChosen = useRef("");
  useEffect(() => {
    if (line.chat !== open || room?.id !== open || justChosen.current !== open) return;
    justChosen.current = "";
    if (room.left_unread) tellRead({ unread: false });
  }, [line]);
  function look() {
    const box = stream.current;
    // A history that is not shown (another view of a phone, a meeting over it) says nothing.
    if (!room || room.id !== open || !box?.clientHeight) return;
    const news = line.chat === open && newest > readTo && told.current !== open + " " + newest;
    const up = box.scrollHeight - box.scrollTop - box.clientHeight >= atEnd;
    // Only when it changes: React draws the page once more even for the same value.
    if (under !== (news && up)) setUnder(news && up);
    if (document.visibilityState !== "visible") return;
    /** Nothing lies over the end of the history: a dialog, Lumen's sheet of a phone. */
    const seen = () => { const at = box.getBoundingClientRect(); return box.contains(document.elementFromPoint(at.left + at.width / 2, at.bottom - 4)); };
    // Read to the end of a stretch from the middle: the next messages come by themselves. Only at the very end, so that
    // what is said as read below was on the screen. Not while the keyboard stands on the button: it would move away.
    if (up) reached.current = "";
    else if (room.detached && !wanted && !seeking.current && coming.current !== turn.current && reached.current !== open + " " + newest && seen() && !document.activeElement?.matches(".ch-newer:focus-visible")) {
      reached.current = open + " " + newest;
      void newer(behind);
    }
    // A changed one that names her moves nothing: reading once more settles that Mitteilung.
    const renamed = !!called && toldCalled.current !== open + " " + called;
    // While a jump is on its way the page still shows where she was.
    if (seeking.current || wanted) return;
    const view = box.getBoundingClientRect(), bare = seen();
    // Looked up once for all that wait (this runs with every scroll), and not at all where nothing does.
    let shows: ReturnType<typeof rowsOf> | undefined, passed = false;
    for (const message of room.messages) {
      // What she has read holds nothing back, also where it was changed to name her since.
      if (!unseen(message)) continue;
      shows ??= rowsOf(box);
      const at = shows(message)?.getBoundingClientRect();
      if (bare && at && at.bottom > view.top && at.top < view.bottom) stood.current.add(message.seq);
      else passed = true;
    }
    // A stretch from the middle says how far she has read only where it reaches back to where she had.
    if (cut(room, readTo) || passed || !news && !renamed || up || !bare) return;
    // A thread shows only itself: read there only where nothing else of the chat waits. The list says that, by its own read
    // mark; one older than the thread says nothing yet.
    if (room.thread) {
      const row = chats?.find(chat => chat.id === open), was = row?.members.find(member => member.id === me)?.read ?? 0;
      if (!row?.last || row.last.seq < newest || row.unread - (row.by_hand ? 1 : 0) > room.messages.filter(message => message.seq > was && incoming(message, me)).length) return;
    }
    if (renamed) toldCalled.current = open + " " + called;
    if (news) told.current = open + " " + newest;
    sayRead(news ? newest : readTo);
  }
  const looking = useRef(look);
  looking.current = look;
  // After every drawing, once all has its place; and when the page is looked at again.
  useEffect(() => { const frame = requestAnimationFrame(() => looking.current()); return () => cancelAnimationFrame(frame); });
  useEffect(() => {
    const again = () => looking.current();
    document.addEventListener("visibilitychange", again);
    return () => document.removeEventListener("visibilitychange", again);
  }, []);
  /** Ends the running recording: send it, keep it in its chat, or drop it. */
  const stopRecording = useCallback((then: "send" | "keep" | "drop") => {
    if (!take.current || take.current.then && then !== "drop") return;
    take.current.then = then;
    take.current.stop.abort();
  }, []);
  useEffect(() => {
    const signedOff = (owner: string) => {
      if (owner !== me) return;
      stopRecording("drop"); files.current.clear(); additions.current.clear(); setWaiting(null);
    };
    stops.add(signedOff);
    // Leaving the page keeps what was recorded so far.
    return () => { stops.delete(signedOff); stopRecording("keep"); };
  }, [stopRecording]);
  useEffect(() => {
    const tell = (chat: string, said: string) => { if (current.current === chat) setError(tr(said)); };
    notices.add(tell);
    return () => { notices.delete(tell); };
  }, []);
  // The last block may still be in the microphone, or the browser may have no room. The chat window of the desktop
  // keeps nothing once it is closed, unless its app keeps words and unsent messages (`appKeeps`): it asks first while
  // anything of hers has not left, in this chat or another.
  const leaving = useRef<() => boolean>(() => false);
  // Where the app keeps words and unsent messages over its restart, it asks only for what it cannot keep: files.
  leaving.current = () => {
    const appKept = appKeeps();
    return recording !== null || isDesktopPresentation() && (!!waiting || [...files.current.values()].some(Boolean)
      || sending.all().some(entry => entry.owner === me && entry.seq === undefined && (!appKept || entry.attached))
      || !appKept && (!!(editing ? editing.text : text).trim() || pending.length > 0 || !!chats?.some(chat => !!read("draft", me, chat.id)?.trim())));
  };
  const watched = recording !== null || isDesktopPresentation();
  useEffect(() => {
    if (!watched) return;
    const warn = (event: BeforeUnloadEvent) => { if (leaving.current()) { event.preventDefault(); event.returnValue = ""; } };
    addEventListener("beforeunload", warn);
    return () => removeEventListener("beforeunload", warn);
  }, [watched]);

  // What a closed dialog said does not stay under the chat.
  useEffect(() => { if (!dialog) setError(""); }, [dialog]);

  // Only the chat itself is kept for later, not a stretch of its middle or one of its threads.
  useEffect(() => { kept.chats = chats; kept.names = served; if (room && !room.detached && !room.thread) kept.rooms.set(room.id, room); }, [chats, served, room]);
  useEffect(() => { if (room && !room.detached && !room.thread) void keepRoom(me, room); }, [room]);
  // The words being written and what goes with them stay on this device until sent or emptied, also over a reload.
  useEffect(() => { if (open) keepOn("draft", me, open, text); }, [open, text]);

  useEffect(() => { keepOn("alone", me, "", Object.keys(alone).length ? alone : null); }, [alone]);
  /** The file or recording that waits in a chat: shown there, and on the device until it is sent or removed. */
  function pick(chat: string, value: Waiting | null) {
    additions.current.delete(chat);
    files.current.set(chat, value);
    // While its recording runs the store holds the pieces of it: what is picked now lies beside them.
    pickedFiles.put(me, chat, value, take.current?.chat === chat && !take.current.over);
    if (current.current === chat) setWaiting(value);
  }
  function forget(id: string) {
    if (take.current?.chat === id) stopRecording("drop");
    keepOn("draft", me, id, ""); keepOn("with", me, id, null); keepOn("panel", me, id, ""); keepOn("panel-about", me, id, null); keepOn("panel-minutes", me, id, null); keepOn("panel-answer", me, id, null); keepOn("panel-with", me, id, null); pick(id, null); kept.rooms.delete(id); void copies.put(me, id, null);
    sending.drop(entry => entry.owner === me && entry.chat === id); keepUnsaved(old => old.filter(row => row.chat !== id));
  }
  /** `at`: the message this chat is opened at, wherever it stands. `fresh`: it is opened at „Neu ab hier“ (a Mitteilung
      about new messages); what this device remembers of it ends before that and does not show first. */
  function choose(id: string, at?: string, fresh?: boolean) {
    stopRecording("keep");
    stood.current.clear();
    const more = read<{ links?: Card[]; reply?: Message | null; editing?: Editing | null }>("with", me, id);
    setText(read("draft", me, id) ?? ""); setPending(more?.links ?? []); setEditing(more?.editing ?? null); setCaret(0); setShut(-1);
    const known = at || fresh ? null : kept.rooms.get(id) ?? null;
    current.current = justChosen.current = id; shown.current = known; place.current = "end";
    turn.current++; seeking.current = false;
    setForwarding(null); setSelected(null);
    setOpen(id); setRoom(known); setReply(more?.reply ?? null); setMenu(""); setSide(""); setBack(false); setDialog(""); setError(""); setRefused(""); setStatus(""); setMaking(null); setMadeSaid("");
    setLine({ chat: "", from: 0 }); setFinding(false); setHit(""); chatWas.current = null; landing.current = at ? "" : id; measured.current = { height: 0, room: 0, top: 0 };
    const cached = files.current.get(id);
    setWaiting(cached ?? null); setLooked(cached === undefined ? "" : id);
    if (cached === undefined) void pickedFiles.get(me, id).then(found => {
      // A drop, paste or pick while reading follows what was already there.
      const extra = additions.current.get(id);
      if (extra) pick(id, added(found, extra));
      else if (!files.current.has(id)) files.current.set(id, found ?? null);
      if (current.current === id) { setWaiting(files.current.get(id) ?? null); setLooked(id); }
    });
    if (at) void seek(id, at); else void loadRoom();
    // Another tab may have been closed since with something still waiting.
    void sending.restore(me).finally(() => setRestored(true));
  }
  /** Shows the stretch around one message, or without one the newest again. `read`: around where she has read, for a
      chat just chosen, which then stands at „Neu ab hier“. */
  async function seek(chat: string, message?: string, read?: number) {
    const at = ++turn.current, thread = shown.current?.id === chat ? shown.current.thread : undefined;
    seeking.current = true;
    if (message) landing.current = "";
    let again = true;
    try {
      // A message is named by its id, or by its number in the chat (the address of a notice).
      const next = await api<Room>(address(chat, thread, message ? (/^\d+$/.test(message) ? "at=" : "around=") + message : read === undefined ? "" : "at=" + read));
      // She jumped meanwhile: her unread ones no longer come first.
      if (current.current !== chat || turn.current !== at || read !== undefined && landing.current !== chat) return;
      // The number named what was said in a meeting: the transcript opens, and the chat stays where it stands. One that
      // is not on the page yet is read right after this, at its newest.
      if (next.spoken && read === undefined) {
        setWanted("");
        // From a source of Lumen the transcript takes the place of the answer: there is a way back to it.
        if (shown.current?.id === chat && side === "lumen") setBack(true);
        readScript(next.spoken.meeting, undefined, next.spoken.line);
        return;
      }
      const stretch = { ...next, detached: next.more, thread };
      // A thread shows at once what the page holds of it. Whoever scrolled there before this answer keeps what she reads
      // in its place, as a chat just chosen leaves her there (`loadRoom`). `seen`: the first row in view that it has.
      const element = stream.current, view = element?.getBoundingClientRect();
      const seen = !message && landing.current === chat && place.current === null && element && element.scrollHeight - element.scrollTop - element.clientHeight >= 80
        ? Array.from(element.querySelectorAll<HTMLElement>("[data-message]")).find(row => {
          const at = row.getBoundingClientRect();
          return at.bottom > view!.top && at.top < view!.bottom && stretch.messages.some(other => String(other.id ?? other.seq) === row.dataset.message);
        })
        : undefined;
      // A thread with more new in it than the page holds opens around where she has read, as a chat does (`loadRoom`).
      const upTo = readIn(stretch, me);
      if (!seen && !message && read === undefined && landing.current === chat && cut(stretch, upTo)) return await seek(chat, undefined, upTo);
      named(next.names);
      place.current = message ? null : seen ? { row: seen, top: seen.getBoundingClientRect().top } : "end";
      drawLine(stretch);
      shown.current = stretch; setRoom(stretch);
      if (message && !next.messages.some(row => isAt(row, message))) setWanted("");
    } catch (e) {
      if (current.current !== chat || turn.current !== at) return;
      // On the way to her unread ones the next usual read tries again: one at once would go round and round.
      // Without an answer it is a read like any other, taken back once one works; what the server said stays.
      if (read !== undefined) { again = false; copyInstead(chat); behind(e); } else { setWanted(""); (noAnswer(e) ? readFailed : failed)(e); }
    } finally {
      // Whatever came of it: from here on the usual reads again.
      if (turn.current === at) { seeking.current = false; if (again) queue.current?.request(); }
    }
  }
  async function older() {
    const element = stream.current, first = room?.messages[0]?.seq, at = turn.current;
    if (!room || !first) return;
    try {
      const page = await api<Room>(address(room.id, room.thread, `before=${first}${room.detached ? `&to=${room.messages.at(-1)!.seq}` : ""}`));
      if (current.current !== page.id || turn.current !== at) return;
      if (element?.clientHeight) place.current = { height: element.scrollHeight, top: element.scrollTop };
      named(page.names);
      // Asked twice while the page is on its way: nothing comes twice.
      setRoom(old => old?.id === page.id ? { ...old, older: page.older, reactions: page.reactions, links: page.links, marks: page.marks, threads: page.threads,
        messages: [...page.messages.filter(message => !(message.seq >= old.messages[0]?.seq)), ...old.messages] } : old);
    } catch (e) { readFailed(e); }
  }
  /** The next page below a stretch from the middle of the history. `fail`: what a read that did not work does. */
  async function newer(fail = readFailed) {
    const have = shown.current;
    if (!have?.messages.length || seeking.current || coming.current === turn.current) return;
    const at = coming.current = ++turn.current;
    try {
      const next = await api<Room>(address(have.id, have.thread, newerThan(have)));
      if (current.current !== have.id || turn.current !== at) return;
      named(next.names);
      // What she reads stays where it is; the newer messages wait below.
      if (stream.current?.clientHeight) place.current = stream.current.scrollTop;
      setRoom(old => old?.id === have.id ? { ...merged(old, next), detached: next.more } : old);
    } catch (e) { fail(e); }
    finally { if (coming.current === at) coming.current = -1; }
  }
  /** A group's thread takes the place of the chat: the same list and input, filled with it alone. What the page holds of
      it shows at once, the rest is read. `message`: the one it is opened at; without one it opens at „Neu ab hier“. */
  function openThread(thread: number, message?: string, answering?: boolean) {
    const have = shown.current, element = stream.current;
    if (!have || have.id !== current.current || have.thread === thread) return;
    // As on the way back: a recording stays in the input, and is sent from where she then stands.
    stopRecording("keep");
    if (!have.thread && element) chatWas.current = { room: have, line, top: element.scrollHeight - element.scrollTop - element.clientHeight < 80 ? "end" : element.scrollTop,
      input: answering ? undefined : { text, pending, waiting, recording: recording !== null, reply } };
    const next = { ...have, thread, messages: have.messages.filter(row => row.seq === thread || row.thread === thread), older: false, detached: false };
    // The thread has its own line, drawn from what the server answers.
    landing.current = message ? "" : have.id; setLine({ chat: "", from: 0 });
    shown.current = next; place.current = "end"; setRoom(next); setMenu(""); setSelected(null);
    // A quote waiting in the input from elsewhere would take what is written here with it.
    if (reply && (reply.thread ?? reply.seq) !== thread) setReply(null);
    // „Zurück“ of the phone or the browser leads back to the chat. A jump out of „Geteiltes“ that lands here: the thread
    // takes that step (`chShared` 2), so that one „Zurück“ leads into the list.
    if (!history.state?.chThread) {
      if (message && history.state?.chShared) history.replaceState({ ...history.state, chShared: 2, chThread: true }, "");
      else history.pushState({ ...history.state, chThread: true }, "");
    }
    void seek(have.id, message);
  }
  function closeThread() {
    const have = shown.current, thread = have?.thread;
    if (!have || !thread) return;
    stopRecording("keep");
    const was = chatWas.current, chat = was?.room.id === have.id ? was.room : null;
    chatWas.current = null; turn.current++; seeking.current = false; landing.current = "";
    setLine(chat ? was!.line : { chat: "", from: 0 });
    // What waits in the input still goes where it was meant to: the bar above it says so.
    setReply(left);
    shown.current = chat; place.current = chat ? was!.top : "end"; setRoom(chat); setMenu(""); setSelected(null);
    requestAnimationFrame(() => stream.current?.querySelector<HTMLElement>(`[data-thread="${thread}"]`)?.focus({ preventScroll: true }));
    if (chat) queue.current?.request(); else void seek(have.id);
  }
  // With the sheet over the thread, the step on top is the sheet's: the effect below then finds the thread's.
  // The step this thread took is the one „Geteiltes“ waits behind: it stays then, without the thread.
  const sharedStep = () => {
    if (!waited.current || history.state?.chShared !== 2 || !history.state.chThread) return false;
    history.replaceState({ ...history.state, chShared: true, chThread: false }, "");
    return true;
  };
  const leaveThread = () => { if (history.state?.chThread && !history.state.chRead && !sharedStep()) goBack(); else closeThread(); };
  // A thread's step is passed over while it shows none, the one of „Geteiltes“ while the list does not wait.
  useEffect(() => tellShown(() => !!shown.current?.thread, () => waited.current), []);
  // A thread that goes any other way than by „Zurück“ (another chat, a message outside it) takes its step along; after
  // „Zurück“ there is none to take. A moment later: where the next thread stands at once, the step is that one's.
  const threaded = !!room?.thread, wasThreaded = useRef(false);
  useEffect(() => {
    const gone = wasThreaded.current && !threaded;
    wasThreaded.current = threaded;
    if (gone) setTimeout(() => { if (!shown.current?.thread && history.state?.chThread && !sharedStep()) goBack(); });
  }, [threaded]);
  useEffect(() => {
    if (!room?.thread) return;
    // A sheet or step on top of the thread keeps the mark: going back from it leaves the thread where it is.
    const back = () => { if (!history.state?.chThread) { wasThreaded.current = false; closeThread(); } };
    addEventListener("popstate", back);
    return () => removeEventListener("popstate", back);
  });
  /** „Antworten“: a quote where she is. In a thread its first message needs none. */
  function answer(message: Message) {
    setReply(view?.thread && message.seq === view.thread ? null : message);
    setMenu(""); field.current?.focus();
  }
  /** „Im Faden antworten“: the thread of the message takes the chat's place, ready to be written in. */
  function answerInThread(message: Message) {
    setMenu("");
    openThread(message.thread ?? message.seq, undefined, true);
    // Within the tap: a phone opens its keyboard only then.
    field.current?.focus();
  }
  /** One change of the open chat: send it, then read what the server holds now. */
  async function change(path: string, body?: unknown, method?: string) {
    setBusy(true); setError("");
    try {
      await api("/chats/" + open + path, body, method);
      queue.current?.request();
      return true;
    } catch (e) {
      if ((e as { status?: number }).status === 409) queue.current?.request();
      failed(e);
      return false;
    } finally { setBusy(false); }
  }
  /** „Als ungelesen markieren“ and back. Only her own list counts it, and she stays in the chat. */
  async function keepUnread(unread: boolean) {
    setMadeSaid("");
    const seq = chats?.find(chat => chat.id === open)?.last?.seq ?? room?.messages.at(-1)?.seq ?? 0;
    if (await change("/read", unread ? { unread: true } : { seq })) setMadeSaid(unread ? tr("Als ungelesen markiert.") : tr("Als gelesen markiert."));
  }
  // „Zurück“ of a phone leads from a chat to the chat list and only then out: there the open chat has a step of its own
  // (`chChat`) with the list below it, also when she came straight into it by a link. On a PC only the address follows.
  const wasOpen = useRef<string>(undefined), cameWith = useRef(jump);
  useEffect(() => {
    const old = wasOpen.current;
    wasOpen.current = open;
    if (old === undefined || old === open) return;
    if (!open) {
      // With the step of „Geteiltes“ on top of the chat's, the list is two steps down.
      if (history.state?.chChat && !history.state.chMeeting) { if (history.state.chShared) history.go(-2); else goBack(); } else nameChat("");
      return;
    }
    if (!old && !history.state?.chChat && !history.state?.chMeeting && matchMedia("(max-width: 760px)").matches) {
      const came = location.href;
      // A Mitteilung tapped over the list has brought its step with it: the list is already below.
      if (jump !== cameWith.current && history.state?.lumenRoute?.jump?.id === open) history.replaceState({ ...history.state, chChat: true }, "");
      else {
        if (new URL(came).searchParams.has("chat")) nameChat("");
        history.pushState({ ...history.state, chChat: true }, "", came);
      }
    }
    nameChat(open);
  }, [open]);
  function closeChat() {
    stopRecording("keep"); setWaiting(null); setPending([]); setEditing(null); setOpen(""); setRoom(null); setSide(""); setError("");
  }
  function stepped() {
    const url = new URL(location.href), here = current.current;
    const named = url.searchParams.get("chat") ?? "";
    if (url.searchParams.get("app") !== "chat" || named === here) return;
    if (!here) choose(named);
    else if (!named && matchMedia("(max-width: 760px)").matches) closeChat();
    else nameChat(here);
  }
  const step = useRef(stepped);
  step.current = stepped;
  useEffect(() => {
    // Listens all along: a step draws the page anew, and a listener taken off while its own step is told hears nothing.
    // A moment later, when the others have read the step: a meeting may refuse it, a link's step opens its chat itself.
    const told = () => setTimeout(() => step.current());
    addEventListener("popstate", told);
    return () => removeEventListener("popstate", told);
  }, []);
  // The cursor stands in the input of an opened chat (on a touch screen that would only bring the keyboard up) and
  // comes back there after a dialog.
  const typeHere = () => { if (!matchMedia("(pointer: coarse)").matches) field.current?.focus({ preventScroll: true }); };
  useEffect(() => { if (open && side !== "lumen") typeHere(); }, [open, !!(room ?? chats?.find(chat => chat.id === open))]);
  useEffect(() => { if (!side && document.activeElement === document.body) typeHere(); }, [dialog, making, forwarding, side]);
  // Escape closes what stands over the chat, one thing each time: the menu of a message, else the view beside it.
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || !menu && !side) return;
      const at = event.target as Element;
      // A dialog and a popover close by themselves, as do the reader and a transcript from within; a search field empties first.
      if (document.querySelector("dialog[open], :popover-open") || at.closest(".ch-read, .cs") || at instanceof HTMLInputElement && at.type === "search" && at.value) return;
      event.preventDefault();
      if (menu) setMenu("");
      else if (side === "read") return closeRead();
      else if (side === "script") return closeScript();
      else { setRefused(""); setSide(""); }
      typeHere();
    };
    addEventListener("keydown", escape);
    return () => removeEventListener("keydown", escape);
  });
  // A Mitteilung opens its chat; the way back from another app opens it at a message or with a thing to send.
  useEffect(() => {
    if (!jump) return;
    // „lumen“ is no message: her own window beside the chat, where a run that works for it stands. Nor is „new“: the
    // chat from „Neu ab hier“ on, also where it is open already.
    const panel = jump.task === "lumen", fresh = jump.task === "new", at = panel || fresh ? undefined : jump.task;
    if (jump.id && jump.id === open) sameRoute();
    const goTo = () => {
      if (jump.id !== current.current || fresh) choose(jump.id, at, fresh);
      else if (at && side === "lumen" && (meet.mode || matchMedia("(max-width: 760px)").matches)) { setSide(""); setBack(true); }
      // In a meeting the message shows in the chat beside it.
      if ((at || fresh) && meet.mode) meet.talking();
      setWanted(at ?? "");
      if (panel) setSide("lumen");
    };
    // In a meeting the chat beside it changes only once she has said she leaves it.
    if (jump.meeting) meet.arrive(jump.id, jump.meeting, goTo, jump.accept); else goTo();
    if (forLumen.chat === jump.id && forLumen.words) {
      setToAsk({ chat: jump.id, words: forLumen.words, meeting: "" });
      forLumen.chat = forLumen.words = undefined;
    }
    if (offered.chat === jump.id && offered.share) {
      const share = offered.share;
      if (jump.id) setArrived(old => [...old, { chat: jump.id, ...share }]);
      else { firstShare.current = share; void show("chat"); }
      offered.chat = offered.share = undefined;
    }
    if (offered.chat === jump.id && offered.card) {
      if (jump.id) addThing(offered.card);
      else { first.current = offered.card; void show("chat"); }
      offered.chat = offered.card = undefined;
    }
  }, [jump]);
  // What another app shared stands after what is written and picked in that chat, once both are back from the device.
  // It waits for a change of a message or a recording to end, every share of it. She reads it and sends it herself;
  // in a meeting it is the chat beside it that takes it, so that opens.
  useEffect(() => {
    const mine = arrived.filter(share => share.chat === open);
    if (!mine.length || looked !== open || editing || recording !== null) return;
    setArrived(old => old.filter(share => !mine.includes(share)));
    const words = mine.map(share => share.text).filter(Boolean).join("\n");
    const more = mine.flatMap(share => share.files), next = [text, words].filter(Boolean).join("\n");
    // Words only: a share of files alone makes no text file of an old draft that is too long.
    if (words) { if (next.length > MESSAGE) more.push(longFile(words)); else setText(next); }
    if (more.length) pick(open, added(files.current.get(open), more));
    for (const share of mine) share.done();
    if (meet.mode) meet.talking();
    field.current?.focus();
  }, [arrived, open, looked, editing, recording]);
  // Who manages a group picks its project in the info.
  const picks = side === "info" && room?.id === open && room.kind === "group" && room.admin;
  useEffect(() => { if (picks) void loadProjects(); }, [picks]);
  // The way to a message: it is on the page already, or the stretch around it is fetched.
  // A message of a thread is shown in its thread; one that is not in the open thread, in the chat.
  useEffect(() => {
    if (!wanted || room?.id !== open || room.thread && seeking.current) return;
    const found = room.messages.find(message => isAt(message, wanted));
    if (found && !room.thread && found.thread) openThread(found.thread, wanted);
    else if (found) { setWanted(""); jumpTo(found.id ?? String(found.seq), !finding); }
    else if (room.thread) leaveThread();
    else if (!seeking.current) void seek(open, wanted);
  }, [wanted, room]);

  /** Words, a file, references or several of these: they leave the input at once and show in the chat as on their way. */
  function post(id: string, value: string, attached: Waiting | null, things: Card[] = [], ask?: string) {
    // A recording goes on its own and leaves the words being written where they are.
    if (!attached?.voice) keepOn("draft", me, id, "");
    if (current.current === id) {
      if (!attached?.voice) { setText(""); setPending([]); }
      setWaiting(null); setReply(null);
      // What she says now stands at the end: the page goes there.
      place.current = "end"; landing.current = "";
      if (shown.current?.id === id && shown.current.detached) void seek(id);
    }
    setError(""); setRefused(""); setMadeSaid("");
    const now = Date.now(), entry = () => ({ key: crypto.randomUUID(), chat: id, owner: me, session: csrf });
    // Words that ask Lumen about several files go after them, with all of them there when the run begins.
    const files = attached ? each(attached) : [], late = !!ask && files.length > 1;
    const question = entry();
    const words = (at: number) => sending.add({ ...question, created: new Date(at).toISOString(), text: value, reply: answers, links: things, attached: attached && !late ? { ...attached, more: undefined, said: true } : null, ask });
    if (!late) words(now);
    // Each further file is a message of its own; a later time each keeps their order over a reload. Only in a thread they
    // answer what the first one does: they belong there with it.
    files.slice(late ? 0 : 1).forEach((row, at) => sending.add({ ...entry(), created: new Date(now + at + 1).toISOString(), text: "", reply: answers?.thread ? answers : null, links: [], forQuestion: late ? question.key : undefined, attached: { ...row, said: true } }));
    if (late) words(now + files.length + 1);
    // Only once the outbox has it.
    if (attached) pick(id, null);
    field.current?.focus();
  }
  function send(event?: FormEvent) {
    event?.preventDefault();
    if (editing) return save();
    if (!canSend) return;
    // A voice message that waits goes alone: its words and references stay where they are.
    if (waiting?.voice) return post(open, "", waiting);
    if (asksLumen(text) && alone[open] !== false) {
      // Her question to herself takes her files along as its attachments; the chat window of her desktop opens none.
      const along = isDesktopPresentation() ? null : waiting;
      // As many as a request to Lumen takes: said before anything leaves the input.
      if (along && each(along).length > MOST) return setError(tr("Zu viele Anhänge. Bitte zuerst einen Anhang entfernen."));
      return void askAlone(open, text, answers?.seq, undefined, true, { along });
    }
    post(open, text, waiting, pending, asked(text, answers?.seq, answers?.thread));
  }
  /** The task her words make if they ask Lumen. */
  const asked = (words: string, quoted?: number, thread?: number | null) => asksLumen(words) ? lumenPrompt(words.trim(), titleOf(head!), open, false, quoted, undefined, undefined, thread) : undefined;
  /** „Nur ich“: nothing goes into the chat. Question and answer show in the panel, to her alone; until the server has
      it, the question is kept as a message is, with what goes with it. `composed`: her words stood in the chat's input,
      which they leave, and `along` the files that waited there. `back` puts a refused question where it was written, if
      that place is still free; else it stays in the column. `meeting`: the meeting she asks about. `bare`: the words are
      not about this chat (her next appointment), so Lumen is told nothing of it. */
  async function askAlone(chat: string, words: string, quoted?: number, since?: number, composed = false, { meeting, bare, to, things = [], along, back }: { meeting?: string; bare?: boolean; to?: Question["to"]; things?: Attachment[]; along?: Waiting | null; back?: () => boolean } = {}) {
    const key = crypto.randomUUID(), prompt = bare ? words : lumenPrompt(words.trim(), titleOf(head!), chat, true, quoted, since, meeting, chat === open ? view?.thread ?? (composed ? answers?.thread ?? undefined : undefined) : undefined);
    // Her next question goes on from her own last turn here; a job standing in the window is answered only on purpose.
    const last = privateRuns.filter(run => !run.aside).at(-1);
    setError(""); setRefused(""); setSide("lumen");
    sending.add({ key, lane: key, chat, owner: me, session: csrf, created: new Date().toISOString(), text: "", reply: null, links: [], attached: null,
      alone: { prompt, words, files: along ? each(along).map(row => row.file) : [], things, to,
        after: to?.task ?? (last && !active(last) ? last.task : undefined), latest: !view && !to, about: quoted } });
    // Only once the outbox has it.
    if (composed) { keepOn("draft", me, chat, ""); setText(""); setReply(null); }
    if (along) pick(chat, null);
    const row = await outcome(key);
    // What stands in the chat's input goes to everyone: there only words come back, into one that holds nothing new.
    const put = back ?? (composed && !along ? () => {
      if (!field.current || current.current !== chat || field.current.value || files.current.get(chat)) return false;
      setText(words);
      return true;
    } : undefined);
    if (me !== person || row?.error === undefined || !put?.()) return;
    sending.drop(old => old.key === key);
    setRefused(row.error);
  }
  // Lumen's field takes the cursor once it stands.
  const lumenNext = useRef(false);
  useEffect(() => {
    const input = lumenNext.current && document.querySelector<HTMLTextAreaElement>("#ch-side textarea");
    if (input) { lumenNext.current = false; input.focus(); }
  });
  /** Add a suggestion once. Returning to the same minutes keeps her edits, choosing other minutes moves
      the reference. A sentence unrelated to the chat (0) leaves an existing draft's reference alone. */
  function prepare(seq: number, words: string, chat = open) {
    const draft = read<string>("panel", me, chat) ?? "";
    const same = seq && read<number>("panel-about", me, chat) === seq;
    if (!draft.trim()) keepOn("panel", me, chat, words);
    else if (!same && !draft.includes(words)) keepOn("panel", me, chat, draft + (seq ? "\n\n" : "\n") + words);
    if (seq || !draft.trim() || draft.trim() === words) {
      // Only a suggestion made under minutes has this kind of reference. Keep the number
      // compatible with older pages and remember its kind even when this page is no longer loaded.
      keepOn("panel-about", me, chat, seq);
      keepOn("panel-minutes", me, chat, seq || null);
      keepOn("panel-answer", me, chat, null);
    }
    flushSync(() => { setRefused(""); setSide("lumen"); setFilled(count => count + 1); });
    const input = document.querySelector<HTMLTextAreaElement>("#ch-side textarea");
    if (input) input.focus(); else lumenNext.current = true;
  }
  const longFile = (words: string) => { const file = textFile(words); tooLong.current.add(file); return file; };
  /** Words that are too long for a message wait below the input as a text file; what stands in the input stays. */
  function attachWords(words: string) {
    if (editing) setError(tr("Der Text ist zu lang für eine Nachricht. Beim Ändern lässt sich nichts anhängen."));
    else attach([longFile(words)]);
  }
  /** „Übernehmen“ only fills the input: she reads, changes and sends it herself. */
  const adopt = (words: string) => {
    const next = text.trim() ? text.trimEnd() + "\n\n" + words : words;
    if (next.length > MESSAGE) attachWords(words); else setText(next);
    field.current?.focus();
  };
  /** Pasted or dropped onto the input: what does not fit becomes a file instead of being cut. */
  function fit(event: { preventDefault(): void; currentTarget: HTMLTextAreaElement }, data: DataTransfer) {
    const words = overflow(event.currentTarget, data);
    if (words) { event.preventDefault(); attachWords(words); }
  }
  function edit(next: Editing) {
    // At once, within the tap: a phone opens its keyboard only then, and nothing moves the cursor later.
    flushSync(() => { setEditing(next); setMenu(""); setError(""); });
    const input = field.current; input?.focus(); input?.setSelectionRange(input.value.length, input.value.length);
  }
  // What Lumen wrote, and what others said, is not hers to reword under their name; she can take it back.
  const changeable = (message: Message) => message.sender === me && message.seq > joined && !message.note && !message.withdrawn && !message.voice && !message.lumen && !message.forwarded;
  const editSent = (message: Message) => edit({ message, text: message.text, bare: !!message.file || linked(message.id).length > 0 });
  const editUnsent = (entry: Sending) => edit({ entry, text: entry.text, bare: !!entry.attached || entry.links.length > 0 });
  function save() {
    if (!editing || !canSave) return;
    const { entry, message, text: value } = editing, words = value.trim();
    // One that has not left takes the new words along: refused, it goes again with its key; waiting for its turn or a
    // connection, it keeps its place. One on its way right now is changed once it is there: until then the input keeps
    // the words.
    if (entry) {
      const at = unsent.findIndex(row => row.key === entry.key), change = { text: value, changed: entry.changed || words !== entry.text.trim(), ask: asked(value, entry.reply?.seq, entry.reply?.thread) };
      if (unsent[at]?.error) sending.again(entry.key, { ...change, session: csrf });
      else if (at >= 0 && (unsent[at].held || waits(at))) sending.patch(entry.key, change);
      else return;
    }
    setEditing(null); setError("");
    if (message && words !== message.text) void rewrite(open, message, editing);
  }
  /** Shows the new words at once; if the server does not take them, the old ones come back and the input gets the new. */
  async function rewrite(chat: string, message: Message, attempt: Editing) {
    const put = (next: Message) => setRoom(old => old?.id === chat ? { ...old, messages: old.messages.map(row => row.seq === next.seq ? next : row) } : old);
    put({ ...message, text: attempt.text.trim(), edited: true });
    // On the device from the start, so that a reload on the way keeps the new words. A newer try of the same message
    // stands for the older one.
    const key = crypto.randomUUID();
    flying.add(key);
    keepUnsaved(old => [...old.filter(row => row.attempt.message!.id !== message.id), { key, chat, attempt, said: "" }]);
    try {
      await api(`/chats/${chat}/messages/${message.id}`, { text: attempt.text }, "PATCH");
      keepUnsaved(old => old.filter(row => row.key !== key));
    } catch (e) {
      put(message);
      const said = say("Nicht gespeichert. {0}", (e as Error).message);
      keepUnsaved(old => old.map(row => row.key === key ? { ...row, said } : row));
      if (current.current === chat) setError(said);
    } finally { flying.delete(key); }
    queue.current?.request();
  }
  // On a phone the side view covers the chat: after picking something it makes way.
  const aside = () => { if (matchMedia("(max-width: 760px)").matches) setSide(""); field.current?.focus(); };
  function addThing(card: Card) {
    setPending(old => old.some(row => row.kind === card.kind && row.id === card.id) || old.length >= 10 ? old : [...old, card]);
    aside();
  }
  /** Files from the device: they wait below the input, after what waits there already. */
  function attach(found: File[]) {
    if (!found.length) return;
    if (editing) return setError(tr("Beim Ändern einer Nachricht lässt sich nichts anhängen."));
    // Not `view`: the input stands before the chat itself is there, and what waits needs only its id.
    if (!open) return;
    setError("");
    if (files.current.has(open)) pick(open, added(files.current.get(open), found));
    else additions.current.set(open, [...additions.current.get(open) ?? [], ...found]);
    aside();
  }
  async function record() {
    const chat = open, mine = { chat, stop: new AbortController(), then: "" as "" | "send" | "keep" | "drop", over: false };
    take.current = mine; setRecording(0); setError("");
    const name = `${tr("Sprachnachricht")} ${moment()}.wav`;
    let seconds = 0, block = 0;
    try {
      const { blob, small } = await recordAudio(mine.stop.signal, (_, at, pcm) => {
        seconds = at;
        // No room for this block: a file that lies beside gives way (it stays in the page), the recording goes first.
        if (!mine.then && pcm.length) void pickedFiles.part(me, chat, name, block++, pcm)?.then(stored => {
          if (stored === undefined && !mine.over && files.current.get(chat)) pickedFiles.put(me, chat, null, true);
        });
        setRecording(Math.floor(at));
      }, false, 0, longest, true);
      mine.over = true;
      // Files added while it ran go with the recording, or wait without it.
      const beside = files.current.get(chat);
      if (mine.then === "drop" || seconds < 0.5) return pick(chat, beside ?? null);
      // Small where the browser can; the pieces kept above stay WAV either way.
      const sent = small ?? blob;
      const voice = { file: new File([sent], small ? name.replace(/wav$/, "m4a") : name, { type: sent.type }), voice: Math.max(1, Math.round(seconds)) };
      const taken = together([voice, ...beside ? each(beside) : []])!;
      if (mine.then === "send" && current.current === chat) post(chat, "", taken);
      // Ended by the limit, the browser or a change of chat: it waits there for them to send it.
      else pick(chat, taken);
    } catch (e) {
      mine.over = true;
      if (files.current.get(chat)) pick(chat, files.current.get(chat)!);
      // Without the server Lumen Desktop grants no microphone, and the recorder's own file does not come (an "AbortError").
      const cut = isDesktopPresentation() && !liveConnected() && !mine.stop.signal.aborted;
      if (cut || (e as Error).name !== "AbortError") setError(cut ? tr("Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.") : tr("Das Mikrofon ist nicht verfügbar. Bitte im Browser erlauben."));
    } finally {
      if (take.current === mine) { take.current = null; setRecording(null); }
    }
  }
  const loadProjects = () => api<{ items: typeof projects }>("/project-collections").then(page => setProjects(page.items.filter(item => !item.archived)), failed);
  async function grant(message: string, link: Link) {
    const names = new Intl.ListFormat(uiLanguage()).format(link.blind!.map(nameOf));
    const people = link.kind === "folder" ? link.blind : undefined;
    if (await change(`/messages/${message}/access`, { kind: link.kind, id: link.id, people }))
      setGranted(old => ({ ...old, [message + link.id]: say(link.kind === "folder"
        ? link.blind!.length > 1 ? "{0} dürfen jetzt lesen. Die Freigabe steht in Drive." : "{0} darf jetzt lesen. Die Freigabe steht in Drive."
        : link.blind!.length > 1 ? "{0} können das jetzt hier lesen." : "{0} kann das jetzt hier lesen.", names) }));
  }
  async function start(body: unknown, project?: string) {
    setBusy(true); setError("");
    try {
      const made = await api<{ id: string }>("/chats", body);
      if (project) await api(`/chats/${made.id}/project`, { id: project }, "PUT");
      await loadList();
      choose(made.id);
      if (first.current) addThing(first.current);
      const share = firstShare.current;
      if (share) setArrived(old => [...old, { chat: made.id, ...share }]);
      first.current = firstShare.current = undefined;
    } catch (e) { failed(e); }
    finally { setBusy(false); }
  }
  async function show(which: "chat" | "group" | "add") {
    setError("");
    try {
      setPeople((await api<{ people: Person[] }>("/chats/people")).people);
      if (which === "group") await loadProjects();
      setPicture("house"); setDialog(which);
    } catch (e) { failed(e); }
  }
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const chosen = data.getAll("person"), name = String(data.get("name")).trim();
    if (!name || !chosen.length) { setError(tr("Es braucht einen Namen und mindestens eine Person.")); return; }
    void start({ name, icon: picture, people: chosen }, String(data.get("project") ?? ""));
  }

  /** What happened to a group, said to the reader. */
  function sentence(message: Message, group: string) {
    const mine = message.sender === me, actor = nameOf(message.sender), about = message.about ?? "";
    const other = nameOf(about);
    switch (message.note) {
      case "created": return mine ? say("Du hast die Gruppe „{0}“ erstellt", message.text || group) : say("{0} hat die Gruppe „{1}“ erstellt", actor, message.text || group);
      case "added": return mine ? say("Du hast {0} hinzugefügt", other) : about === me ? say("{0} hat dich hinzugefügt", actor) : say("{0} hat {1} hinzugefügt", actor, other);
      case "removed": return mine ? say("Du hast {0} entfernt", other) : say("{0} hat {1} entfernt", actor, other);
      case "left": return mine ? say("Du hast die Gruppe verlassen") : say("{0} hat die Gruppe verlassen", actor);
      case "renamed": return mine ? say("Du hast die Gruppe in „{0}“ umbenannt", message.text) : say("{0} hat die Gruppe in „{1}“ umbenannt", actor, message.text);
      case "pictured": return mine ? say("Du hast das Gruppenbild geändert") : say("{0} hat das Gruppenbild geändert", actor);
      case "admin": return about === me ? say("Du verwaltest die Gruppe jetzt mit") : say("{0} verwaltet die Gruppe jetzt mit", other);
      // The note of an ended meeting names it only where a transcript ran.
      // With `about` it was a call that person did not take.
      case "meeting":
        if (message.about) return message.about === me ? say("Anruf von {0} nicht angenommen", actor) : say("{0} hat den Anruf nicht angenommen", other);
        return tr(message.text ? "Besprechung beendet" : "Besprechung beendet. Die Mitschrift war aus, darum gibt es kein Protokoll.");
      case "guest": return mine ? say("Du hast {0} als Gast dazugeholt", message.text) : say("{0} hat {1} als Gast dazugeholt", actor, message.text);
      case "guest_left": return mine ? say("Du hast den Zugang von {0} beendet", message.text) : say("{0} hat den Zugang von {1} beendet", actor, message.text);
      default: return "";
    }
  }
  const partner = (members: Member[]) => members.find(member => member.id !== me)?.id ?? "";
  const titleOf = (chat: Row | Room) => chat.kind === "group" ? chat.name : nameOf(partner(chat.members));
  const face = (chat: Row | Room, large?: boolean) => <Face group={chat.kind === "group"} icon={chat.icon} person={partner(chat.members)} name={titleOf(chat)} large={large} />;

  const listed = useMemo(() => (chats ?? []).filter(chat => filter === "all" || chat.kind === "group"), [chats, filter]);
  // What she archived stands behind one entry at the end, open where the chat shown is one of those.
  const inList = listed.filter(chat => !chat.archived), shelved = listed.filter(chat => chat.archived);
  const shelfOpen = shelf ?? shelved.some(chat => chat.id === open);
  const view = room?.id === open ? room : null;
  /** „Zu den neuesten“ and the key „Ende“: also from a stretch in the middle of the history. */
  function toNewest() {
    if (view?.detached) void seek(open); else stream.current?.scrollTo({ top: stream.current.scrollHeight });
  }
  const row = chats?.find(chat => chat.id === open);
  const head = view ?? row;
  const group = head?.kind === "group";
  const meet = useMeetings(open, head ? titleOf(head) : "", me, nameOf, () => setSide(""), (chat, began) => {
    if (chat !== current.current) choose(chat);
    setToAsk({ chat, words: tr("Was hab ich in dieser Besprechung verpasst?"), meeting: began });
  }, side === "lumen", meeting => readScript(meeting), id => (id === open ? head : chats?.find(row => row.id === id))?.kind === "direct");
  const members = view?.members ?? [];
  const messages = view?.messages ?? [];
  const inside = view?.thread, joined = members.find(member => member.id === me)?.since ?? 0;
  const threads = useMemo(() => new Map(view?.threads?.map(row => [row.thread, row])), [view?.threads]);
  const threadOf = (thread: number) => threads.get(thread);
  // In a thread everything goes there: to what she chose, else to its first message, or (written before she joined, or
  // gone with its account) to the newest one she reads.
  const opening = inside ? messages.find(message => message.seq === inside) ?? threadOf(inside)?.first : undefined;
  const standing = inside ? opening ?? messages.filter(message => message.id && !message.note).at(-1) : undefined;
  // `thread` on what is answered says that the answer goes into that thread; without it, it is a quote in the chat. The
  // draft, the outbox and the send carry it with the message.
  const chosen = reply ?? standing;
  const answers = chosen ? inside ? { ...chosen, thread: inside } : chosen : null;
  // In the chat a thread is one line, at its newest answer on the page.
  const { newestIn, drawn, counts, roots, fresh } = useMemo(() => {
    const newestIn = new Map<number, number>(), counts = new Map<number, number>();
    const roots = new Map<number, Message>(), fresh = new Map<number, Message[]>();
    if (!inside) for (const message of messages) {
      const thread = message.thread;
      if (!thread) { roots.set(message.seq, message); continue; }
      newestIn.set(thread, message.seq);
      if (!message.withdrawn) counts.set(thread, (counts.get(thread) ?? 0) + 1);
      if (line.chat === open && line.from && message.seq >= line.from && incoming(message, me)) {
        if (!fresh.has(thread)) fresh.set(thread, []);
        fresh.get(thread)!.push(message);
      }
    }
    const drawn = newestIn.size ? messages.filter(message => !message.thread || newestIn.get(message.thread) === message.seq) : messages;
    return { newestIn, drawn, counts, roots, fresh };
  }, [messages, inside, line, open, me]);
  // „Neu ab hier“ stands before the first line from that message on, also where the message itself is in a thread.
  const newAt = line.chat === open && line.from && messages.some(message => message.seq === line.from)
    ? drawn.find(message => message.seq >= line.from && incoming(message, me) || message.thread && fresh.has(message.thread))?.seq : undefined;
  const guests = view?.guests ?? [];
  const hasGuests = view ? guests.length > 0 : !!row?.guests;
  const along = guests.length ? " · " + say(guests.length === 1 ? "1 Gast: {0}" : "Gäste: {0}", guests.map(guest => guest.name).join(", ")) : "";
  const selection = messages.filter(message => message.id && selected?.has(message.id) && !message.note && !message.withdrawn);
  // Where what stands in the input goes once she leaves the thread: into it what was written or added there, else, as
  // she only looked, where it went before.
  const was = chatWas.current?.input;
  const untouched = was && recording === null && was.text === text && was.pending === pending && (!reply || reply === was.reply)
    && (was.waiting === waiting || was.recording && !!waiting?.voice);
  const left = untouched ? was.reply : text.trim() || pending.length || waiting || recording !== null ? answers : null;
  // What goes with the words being written stays on this device with them.
  const bound = inside ? left : reply;
  useEffect(() => {
    if (!open) return;
    const entry = editing?.entry;
    keepOn("with", me, open, !pending.length && !bound && !editing ? null
      // The file of an entry that waits is in the outbox already.
      : { links: pending, reply: bound, editing: entry ? { ...editing, entry: { ...entry, attached: null } } : editing });
  }, [open, pending, bound?.id, bound?.thread, editing]);
  // Who writes here now: in the header, where a chat names its members; the others hear that one writes while one does.
  const writing = useWriting(open, messages.at(-1));
  const writers = writing.who.filter(id => id !== me && members.some(member => member.id === id)).map(nameOf);
  const writes = !writers.length ? "" : !group ? tr("schreibt …") : writers.length === 1 ? say("{0} schreibt …", writers[0])
    : writers.length === 2 ? say("{0} und {1} schreiben …", writers[0], writers[1]) : say("{0} Personen schreiben …", String(writers.length));
  const absent = people.filter(person => !members.some(member => member.id === person.id));
  const quoteName = (id: string) => id === me ? tr("Du") : nameOf(id);
  const author = (row: { sender: string; lumen?: boolean }) => row.lumen ? "Lumen" : quoteName(row.sender);
  /** Whose words a forwarded message holds, and from which group; the group only for who is in it too. */
  const origin = (from: NonNullable<Message["forwarded"]>) => {
    const who = from.lumen ? "Lumen" : from.sender === me ? tr("dir") : nameOf(from.sender), place = chats?.find(row => row.id === from.chat);
    return place?.kind === "group" ? say("Weitergeleitet von {0} aus „{1}“", who, place.name) : say("Weitergeleitet von {0}", who);
  };
  const outgoing = queued.filter(entry => entry.owner === me && !entry.alone);
  // Her questions to Lumen that wait in the same outbox; they are no messages of the chat.
  const questions = queued.filter(entry => entry.owner === me && entry.alone);
  // One the server has: the chat is read, and its run stands for it.
  const delivered = questions.filter(entry => entry.chat === open && entry.seq !== undefined).map(entry => entry.key).join();
  useEffect(() => { if (delivered) queue.current?.request(); }, [delivered]);
  useEffect(() => { sending.drop(row => row.owner === me && !!row.alone && row.chat === view?.id && !!view.runs?.some(run => run.key === row.key && validTask(run.task))); }, [queued, view]);
  const stored = useMemo(() => new Map(messages.filter(row => row.sender === me && row.key && Number.isSafeInteger(row.seq) && row.seq > 0)
    .map(row => [row.key, row])), [messages, me]);
  // A lost receipt may bring back the original while a correction is still waiting on the device.
  const shownNow = (entry: Sending) => {
    if (entry.owner !== me || entry.alone || !view || entry.chat !== open) return false;
    const row = stored.get(entry.key);
    return row ? !entry.changed || !row.withdrawn && sameWords(entry, row.text) : !!entry.seq && newest >= entry.seq;
  };
  const unsent = head ? outgoing.filter(entry => entry.chat === open && !shownNow(entry)) : [];
  // Behind one that did not go, or that waits for a connection.
  const waits = (at: number) => unsent.slice(0, at).some(row => row.error || row.held);
  useEffect(() => { sending.drop(shownNow); }, [queued, view]);
  // Without the event stream nobody says that something was stored.
  const storedKeys = outgoing.filter(entry => entry.seq).map(entry => entry.key).join();
  useEffect(() => { if (storedKeys && !liveConnected()) queue.current?.request(); }, [storedKeys]);
  // A reference that is gone: the message comes back into the empty input, to take it out there.
  useEffect(() => {
    const gone = unsent.find(entry => entry.gone);
    if (!gone || looked !== open || text || pending.length || waiting || reply || editing) return;
    setText(gone.text); setPending(gone.links); pick(open, gone.attached); setReply(gone.reply); setError(gone.error!);
    sending.drop(entry => entry.key === gone.key);
  }, [queued, head?.id, looked]);
  const reactions = useSteady(() => grouped(view?.reactions ?? []), view?.reactions);
  const sharedLinks = useSteady(() => grouped(view?.links?.filter(link => link.how === "shared") ?? []), view?.links);
  const madeLinks = useSteady(() => grouped(view?.links?.filter(link => link.how === "made") ?? []), view?.links);
  const marks = useSteady(() => new Map(view?.marks?.map(row => [row.message, row])), view?.marks);
  const pinnedIds = useMemo(() => new Set(view?.pins?.map(row => row.id)), [view?.pins]);
  const linked = (id: string | null | undefined, how: Link["how"] = "shared") => (how === "made" ? madeLinks : sharedLinks).get(id ?? "") ?? noLinks;
  // In the order of the messages; a taken-back one holds none, and one she may not read is not among them.
  const among = !viewed ? [] : viewed.among ?? view?.messages.flatMap(message => message.withdrawn || !message.id ? [] : picturesOf(open, message.id, message.file, linked(message.id))) ?? [];
  const shot = among.find(row => row.src === viewed?.src);
  const pins = view?.pins ?? [];
  const markOf = (id: string | null | undefined) => marks.get(id ?? "");
  const ticked = (id: string | null | undefined) => linked(id, "made").some(link => link.kind === "project");
  // The name a further message most likely belongs to: the newest one not ticked off yet.
  const openMark = view?.marks?.filter(mark => !ticked(mark.message)).at(-1)?.label;
  const askAbout = (mark: string) => {
    setFollow({ chat: open, mark, label: say("„{0}“ abhaken", mark), words: doneSentence(mark) });
    void askAlone(open, groupSentence(mark));
  };
  const unmark = useCallback(async (marked: Marked[], told = failed) => {
    setError("");
    try { for (const mark of marked) await api(`/chats/${mark.chat}/messages/${mark.message}/mark`, undefined, "DELETE"); }
    catch (e) { told(e); }
    queue.current?.request();
  }, [failed]);
  const pin = (id: string, on: boolean) => void change(`/messages/${id}/pin`, { on });
  // A message as it is by now: it may have been changed or taken back since it was picked.
  const latest = (picked: Message) => messages.find(message => message.id === picked.id) ?? picked;
  // Of what she picked to forward, what goes: a message that is only cards she cannot pass on stays behind.
  const going = forwarding?.filter(message => !!message.text || !!message.file || linked(message.id).some(link => !link.read && !link.locked)) ?? [];
  const forwarded = going.length ? going : forwarding ?? [];
  // Taken back meanwhile (on another device): nothing of it stays in the input or in a dialog.
  useEffect(() => {
    const gone = (picked?: Message | null) => !!picked && !!view && latest(picked).withdrawn;
    if (gone(editing?.message)) { setEditing(null); setError(tr("Diese Nachricht ist zurückgenommen.")); }
    if (gone(making)) { setMaking(null); setError(tr("Diese Nachricht ist zurückgenommen.")); }
  }, [view, editing, making]);
  // The one being changed that did not go: it arrived after all, or was discarded.
  useEffect(() => {
    const key = editing?.entry?.key;
    // After a reload the outbox is empty until it has been read back from the device.
    if (!key || !view || !restored || queued.some(entry => entry.key === key)) return;
    const arrived = view.messages.find(message => message.key === key);
    setEditing(arrived ? { message: arrived, text: editing.text, bare: editing.bare } : null);
  }, [queued, view, editing, restored]);
  // Never over what the input holds by now: another change, a new message, what goes with it, a recording.
  const free = !editing && !text.trim() && !pending.length && !waiting && !reply && recording === null && looked === open;
  useEffect(() => {
    const failedChange = unsaved.find(row => row.chat === open && row.said);
    if (!failedChange || !free) return;
    keepUnsaved(old => old.filter(row => row.key !== failedChange.key));
    setEditing(failedChange.attempt); setError(failedChange.said);
  }, [unsaved, free, open]);
  // On a phone the sheet is a step of its own, so that „Zurück“ closes it and nothing else.
  function openRead(message: Message, card: Card) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setThing({ message: message.id!, kind: card.kind!, id: card.id!, from: nameOf(message.sender), write: card.write });
    if (matchMedia("(max-width: 760px)").matches && !history.state?.chRead) history.pushState({ ...history.state, chRead: true }, "");
    setSide("read");
  }
  const closeRead = () => { if (history.state?.chRead) history.back(); else closeScript(); };
  useEffect(() => {
    if (side !== "read") return;
    const back = () => closeScript();
    addEventListener("popstate", back);
    return () => removeEventListener("popstate", back);
  }, [side]);
  // While „Geteiltes“ waits, its step of history lies on the chat's, and „Zurück“ leads into the list; what is read from
  // a message lies over both. With the info shown again the list stands as she left it. Anything else beside the chat,
  // or another chat, ends the waiting and takes the step along.
  useLayoutEffect(() => {
    if (!away) return;
    if (away.chat === open && (!side || side === "read")) {
      // Not on the step of a meeting that began meanwhile: that one lies above the list's.
      const back = () => { if (!history.state?.chShared && history.state?.chMeeting === away.meeting) setSide("info"); };
      addEventListener("popstate", back);
      return () => removeEventListener("popstate", back);
    }
    const body = away.chat === open && side === "info" && document.querySelector<HTMLElement>("#ch-side .ch-sidebody");
    if (body) {
      body.scrollTop = away.top;
      body.querySelectorAll<HTMLElement>(".lk-shared .lk-card")[away.entry]?.focus({ preventScroll: true });
    }
    setAway(undefined);
    if (open && history.state?.chShared && !history.state.chThread && !history.state.chRead) goBack();
  }, [away, open, side]);
  /** The transcript of a meeting beside the chat, from a button; closing it gives the focus back to that button. */
  function readScript(meeting: string, at?: number, line?: number) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    // In a meeting it stands beside it, also when a source in Lumen's column led here.
    if (meet.mode) meet.talking();
    setScript({ meeting, at, line, visit: Date.now() }); setSide("script");
  }
  function closeScript() {
    const to = opener.current;
    opener.current = null; setSide("");
    requestAnimationFrame(() => { if (to?.isConnected) to.focus(); });
  }
  // Whether the new message asks Lumen.
  const calls = !editing && !waiting?.voice && asksLumen(text);
  // What waits below the input and the bars above it take room from the history, a window changes its size, and what a
  // card of Lumen reads for itself comes after it was drawn, as do the words it writes, also in place. What she opens
  // herself (a menu, a card) moves nothing: it is only measured, so that the next drawing does not pull her down either.
  useEffect(() => {
    const box = stream.current;
    if (!box) return;
    const grew = () => { keepEnd(); looking.current(); };
    const size = new ResizeObserver(grew), content = new MutationObserver(records => {
      if (records.some(record => (record.target instanceof Element ? record.target : record.target.parentElement)?.closest(".ch-lumen"))) grew();
      else if (records.some(record => record.type === "childList")) measure();
    });
    size.observe(box); content.observe(box, { childList: true, characterData: true, subtree: true });
    box.addEventListener("toggle", measure, true);
    return () => { size.disconnect(); content.disconnect(); box.removeEventListener("toggle", measure, true); };
  }, [!!head]);
  // What is in the input: the new message, or the words being changed.
  const value = editing ? editing.text : text;
  const content = !!text.trim() || !!waiting || !!pending.length;
  const canSend = !!head && !busy && looked === open && content;
  const canSave = !!(editing?.entry ? head : view) && !busy && (!!value.trim() || editing?.bare);
  const write = (next: string) => editing ? setEditing({ ...editing, text: next }) : setText(next);
  // "@" and what follows it before the cursor: in a group whom it could mean, of those who can read the message; and
  // Lumen, whom a new message can ask.
  const token = typing ? /(?<![\p{L}\p{N}_])@([^@\n]{0,40})$/u.exec(value.slice(0, caret)) : null;
  const sought = token?.[1].toLocaleLowerCase() ?? "";
  // A name written out and followed by a space is done, even if a longer name begins the same way.
  const callable = token && token.index !== shut && !(sought.endsWith(" ") && (sought === "lumen " || members.some(member => names[member.id]?.toLocaleLowerCase() === sought.trim())))
    ? [
      ...group ? members.filter(member => member.id !== me && member.id in names && member.since < (editing?.message?.seq ?? Infinity) && (" " + names[member.id].toLocaleLowerCase()).includes(" " + sought)).map(member => member.id) : [],
      ...!editing && " lumen".includes(" " + sought) ? ["lumen"] : [],
    ]
    : [];
  const marked = Math.max(0, Math.min(choice, callable.length - 1));
  const markedId = callable.length ? "ch-mention-" + callable[marked] : undefined;
  const calledName = (id: string) => id === "lumen" ? "Lumen" : nameOf(id);
  useEffect(() => { if (markedId) document.getElementById(markedId)?.scrollIntoView({ block: "nearest" }); }, [markedId]);
  // The actions of one of the last messages would open behind the input.
  useEffect(() => { if (menu) stream.current?.querySelector(".ch-menu")?.scrollIntoView({ block: "nearest" }); }, [menu]);
  function call(id: string) {
    const input = field.current!;
    input.setRangeText(`@${calledName(id)} `, token!.index, input.selectionStart, "end");
    write(input.value); setCaret(input.selectionStart); setChoice(0);
  }
  /** Shows a message; the focus goes there too, unless the search bar has it and goes on from there. */
  function jumpTo(id: string, focus = true) {
    const element = stream.current?.querySelector<HTMLElement>(`[data-message="${id}"]`);
    element?.scrollIntoView({ block: "center" }); if (focus) element?.focus();
    landing.current = "";
    // What led here may stand in the folded part of a voice message: its words open, as „Mehr“ opens them (under the
    // search of this chat they stand open anyway, `chat.css`).
    const more = focus && element?.querySelector<HTMLButtonElement>('.ch-said button[aria-expanded="false"]');
    if (more) { more.click(); requestAnimationFrame(() => element!.scrollIntoView({ block: "center" })); }
  }
  function closeFind() { setFinding(false); setHit(""); lens.current?.focus(); }

  // Her own runs show after their question, or among the messages by their time; -1 is before the first one.
  const runs = view?.runs ?? [];
  const withdraw = useCallback((id: string) => {
    const sent = messages.find(message => message.id === id);
    return sent ? () => { setWithdrawing(sent); setDialog("withdraw"); } : undefined;
  }, [messages]);
  const madeAt = useMade(runs, { unmark, failed, withdraw });
  // What the others read the question of stands among the messages; what she asks herself, in the Lumen panel. A run
  // that was repeated stays only while it still asks her something.
  const stands = (run: Run) => !run.retried || asksStill(run);
  const boxes = runs.filter(run => run.message && stands(run) && !settled(run));
  const here = questions.filter(row => row.chat === open && !runs.some(run => run.key === row.key && validTask(run.task)));
  const privateRuns = [
    ...runs.filter(run => !run.message && stands(run)),
    // What she just asked for herself shows at once, before the server has it.
    ...here.filter(row => row.error === undefined && !row.held)
      .map((row): Run => ({ task: "", key: row.key, message: null, created: row.created, state: "queued", question: row.alone!.prompt, attachments: questionNames(row.alone!),
        // Until all its files are in the Drive it says how far the one on its way is, and it can be called off.
        upload: row.alone!.files.length ? { progress: row.progress, stop: calling(row) ? () => uploading.get(row.key)?.abort() : undefined } : undefined })),
  ];
  // Refused, or waiting for a connection: it stands in the column with what goes with it.
  const unasked = here.filter(row => row.error !== undefined || row.held).map((row): Unasked => {
    const question = row.alone!, failed = row.error !== undefined;
    return {
      key: row.key, words: question.words, names: questionNames(question), failed,
      said: failed ? say("Nicht gefragt. {0}", row.error!).trim()
        : typeof row.held === "string" ? say("Noch nicht gesendet. {0} Lumen versucht es von selbst weiter.", row.held) : tr("Wartet auf die Verbindung und geht dann von selbst raus."),
      again: failed && !row.lost ? () => sending.again(row.key, { session: csrf }) : undefined,
      // The column attaches what is in the Drive: with a file that is not there yet it cannot be changed.
      change: failed && !question.files.length ? { words: question.words, to: question.to, about: question.about, things: question.things } : undefined,
      drop: () => sending.drop(old => old.key === row.key),
    };
  });
  // The sign at Lumen's button: something in the window waits for her.
  const due = privateRuns.some(awaitsHer) || unasked.some(row => row.failed), lumenSaid = due ? tr("Lumen öffnen, etwas wartet auf dich") : tr("Lumen öffnen");
  // What her quiet time holds waits, also a message to her: it is not offered here until the quiet time ends.
  const mine = forYou((chats ?? []).filter(chat => !onHold(chat) && !chat.archived));
  /** A sentence about a chat on a card of „Was braucht mich?“: the chat opens beside Lumen's answer, with what is new for her. */
  const needs = (chat: Row, words: string) => { choose(chat.id); setToAsk({ chat: chat.id, words, fresh: true }); };
  /** „Was ist passiert?“, at the line „Neu ab hier“ and in the panel: from the first message she had not read, else since yesterday. */
  const happened = () => {
    const from = line.chat === open ? line.from : 0;
    void askAlone(open, from ? tr("Was ist passiert?") : tr("Was ist seit gestern passiert?"), undefined, from || undefined, false, { meeting: meet.written });
  };
  // Her quiet time as the list tells it: the chats it holds, and the latest end (the time itself stands on the line below, as the account states it).
  const quiet = (chats ?? []).filter(onHold), quietUntil = Math.max(...quiet.map(chat => Date.parse(chat.quiet_until!)));
  // She decides on a card, or ends the quiet time elsewhere: the list reads again.
  useEffect(() => {
    const again = () => queue.current?.request();
    window.addEventListener(DECIDED, again);
    return () => window.removeEventListener(DECIDED, again);
  }, []);
  // Once the chat of a waiting sentence stands, Lumen is asked beside it.
  useEffect(() => {
    // What is new for her is known once the chat has drawn its line (a copy kept from before may show first).
    if (!toAsk || view?.id !== toAsk.chat || toAsk.fresh && line.chat !== toAsk.chat) return;
    setToAsk(undefined);
    void askAlone(toAsk.chat, toAsk.words, undefined, toAsk.fresh ? line.from || undefined : undefined, false, toAsk);
  }, [toAsk, view?.id, line]);
  const spots = new Map<number, Run[]>();
  for (const run of boxes) {
    const held = messages.find(message => message.id === run.message);
    const at = held ? drawn.findIndex(message => message.seq === (newestIn.get(held.thread ?? 0) ?? held.seq)) : -1;
    // Its place may be on a page that is not loaded, or in another thread.
    if (at < 0) continue;
    spots.set(at, [...spots.get(at) ?? [], run]);
  }
  const lumenAt = (index: number) => spots.get(index)?.map(run => <LumenRun chat={open} key={run.key} run={run} newest={run === boxes.at(-1)}
    take={editing ? undefined : words => events.current.adopt(words)} unmark={unmark} changed={() => queue.current?.request()} failed={failed} />);

  /** One chat of the list; `group`: the heading above it. */
  function chatRow(chat: Row, group?: string | false) {
    const last = chat.last;
    // What of hers has not left this chat: a message on its way, or words still standing in its input.
    const leaves = outgoing.find(entry => entry.chat === chat.id && entry.seq === undefined);
    const draft = chat.id !== open && read("draft", me, chat.id)?.trim();
    return <Fragment key={chat.id}>{group && <li className="ch-group">{group}</li>}<li><button aria-current={chat.id === open ? "true" : undefined} onClick={() => choose(chat.id)}>
      {face(chat)}
      <span className="ch-row">
        <span><b>{titleOf(chat)}</b>{last && <small>{stamp(last.created)}</small>}</span>
        <span>
          <small className="ch-preview">
            {outgoing.some(entry => entry.chat === chat.id && entry.error) ? <span className="ch-unsent">{tr("Nicht gesendet")}</span> : questions.some(entry => entry.chat === chat.id && entry.error !== undefined) ? <span className="ch-unsent">{tr("Nicht gefragt")}</span> : leaves ? (leaves.held ? tr("Noch ohne Verbindung") : leaves.progress ? say("Lädt hoch · {0}", leaves.progress) : tr("Wird gesendet")) : meet.running(chat.id) ? <span className="ch-live">{tr(chat.kind === "direct" && !meet.running(chat.id)!.starts ? "Anruf läuft" : "Besprechung läuft")}</span> : draft ? <><b>{tr("Entwurf:")}</b> {draft}</> : !last ? tr("Noch keine Nachricht") : last.note ? sentence(last, chat.name) : <>
              {last.lumen && !last.withdrawn ? "Lumen: " : last.sender === me ? !last.withdrawn && <Ticks state={arrival(last, chat.members, names, me)} /> : chat.kind === "group" ? nameOf(last.sender) + ": " : ""}
              {" "}{snippet(last, last.link)}</>}
          </small>
          {chat.muted && <span className="ch-muted" role="img" aria-label={tr("stumm")} title={tr("stumm")}><BellOff size={15} aria-hidden="true" /></span>}
          {chat.mentioned && !onHold(chat) && <span className="ch-at" role="img" aria-label={tr("Du wurdest erwähnt")} title={tr("Du wurdest erwähnt")}>@</span>}
          {onHold(chat) ? <small className="ch-asleep">{tr("wartet")}</small>
            : chat.unread > 0 && <span className={"ch-count" + (chat.muted ? " muted" : "")} aria-label={say("{0} ungelesen", String(chat.unread))}>{chat.unread}</span>}
        </span>
      </span>
    </button></li></Fragment>;
  }

  const enlarge = (src: string) => setViewed({ src });
  const controls = { setMenu, setWanted, enlarge, readScript, openRead, prepare, askAbout, change, grant, happened, adopt, askAlone, answerInThread, editSent,
    thread: (seq: number) => { openThread(seq); requestAnimationFrame(() => up.current?.focus()); },
    select: (key: string, on: boolean) => setSelected(old => { const next = new Set(old); if (on) next.add(key); else next.delete(key); return next; }),
  };
  const events = useRef(controls);
  useLayoutEffect(() => { events.current = controls; });

  // Drafts, typing indicators and the meeting controls do not change the history. A new page
  // recalculates grouping and receipts; the bubbles whose inputs stayed the same are reused.
  const asking = privateRuns.some(run => active(run) && !awaitsHer(run));
  const today = new Date().toDateString();
  const historyRows = useMemo(() => drawn.map((message, index) => {
    const previous = drawn[index - 1];
    const first = !previous || new Date(previous.created).toDateString() !== new Date(message.created).toDateString();
    const own = message.sender === me;
    const same = !first && !!previous && !previous.note && !message.note && previous.sender === message.sender && !previous.lumen === !message.lumen && !(previous.thread && !inside);
    const before = <>
      {first && <p className="ch-day">{day(message.created)}</p>}
      {message.seq === newAt && <div className="ch-new"><span role="separator" aria-label={tr("Neu ab hier")}>{tr("Neu ab hier")}</span><button type="button" className="ch-quiet" disabled={asking} onClick={() => events.current.happened()}>{tr("Was ist passiert?")}</button></div>}
    </>;
    // How many answers a thread has: as the server counts them, else what the page holds.
    const count = (thread: number) => threadOf(thread)?.count ?? counts.get(thread) ?? 0;
    if (!inside && message.thread) {
      const thread = message.thread, root = threadOf(thread)?.first ?? roots.get(thread), many = count(thread);
      const unread = fresh.get(thread) ?? [];
      return <Fragment key={message.seq}>
        {before}
        <button type="button" className={"ch-thread" + (root?.sender === me ? " own" : "")} data-thread={thread} title={tr("Faden öffnen")} onClick={() => { events.current.thread(thread); }}>
          {/* Right below its first message, that needs no repeating. */}
          {previous?.seq !== thread && <small className="ch-thread-of">↳ {root ? `${author(root)}: ${snippet(root, linked(root.id)[0] ?? root.link)}` : tr(thread <= joined ? "Nachricht von vor deinem Beitritt" : "Nachricht nicht mehr da")}</small>}
          <span className="ch-thread-last">{author(message)}: {snippet(message, linked(message.id)[0])}</span>
          <small className="ch-thread-foot">{many > 0 && <b>{answered(many)}</b>}<time dateTime={message.created}>{clock(message.created)}</time>
            {unread.some(row => row.mentions?.includes(me)) && <span className="ch-at" role="img" aria-label={tr("Du wurdest erwähnt")}>@</span>}
            {unread.length > 0 && <span className="ch-count">{tr("neu")}</span>}</small>
        </button>
        {lumenAt(index)}
      </Fragment>;
    }
    const key = message.id ?? String(message.seq);
    const given = reactions.get(key) ?? noReactions, pinned = pinnedIds.has(key);
    const mine = (sign: string) => !!given.find(row => row.sign === sign)?.who.includes(me);
    const react = (sign: string) => { setMenu(""); void change(`/messages/${message.id}/reactions`, { sign, on: !mine(sign) }); };
    const steps = madeAt(message.seq);
    return <Fragment key={message.seq}>
      {before}
      {message.note ? <p className="ch-note">{sentence(message, head!.name)}{message.note === "meeting" && message.text && <button type="button" className="ch-quiet" onClick={() => events.current.readScript(message.text)}>{tr("Mitschrift lesen")}</button>}</p> :
        <Bubble message={message} me={me} open={open} group={group} names={names} events={events}
          same={same} selected={!!selected} checked={!!selected?.has(key)} found={!!hit && isAt(message, hit)}
          expanded={menu === key} state={own ? arrival(message, members, names, me) : null}
          forwarded={message.forwarded && origin(message.forwarded)} quoted={!!message.reply && !(inside && (!message.quote || message.reply === opening?.id))}
          quoteLink={linked(message.reply)[0]} links={linked(key)} made={linked(key, "made")} mark={markOf(key)}
          steps={steps.length ? steps : noSteps} given={given} pinned={pinned} speech={view?.speech}
          busy={busy} granted={granted} guests={guests.length > 0}
          replies={!inside && drawn[index + 1]?.thread !== message.seq ? count(message.seq) : 0}>
          {menu === key && !message.withdrawn && <div className="ch-menu" role="group" aria-label={tr("Aktionen zur Nachricht")}>
            {[...signs, ...moreOf === key ? moreSigns : []].map(sign => <button key={sign} className="ch-sign" aria-pressed={mine(sign)} aria-label={say("Mit {0} reagieren", sign)} onClick={() => react(sign)}>{sign}</button>)}
            <button className="ch-sign" aria-label={tr("Mehr Emojis")} aria-expanded={moreOf === key} onClick={() => setMoreOf(moreOf === key ? "" : key)}><Plus size={16} aria-hidden="true" /></button>
            <button onClick={() => { setMenu(""); void events.current.askAlone(open, tr("Mach das."), message.seq); }}><LumenHalo size={16} />{tr("Mach das")}</button>
            <button className="ch-quiet" onClick={() => answer(message)}>{tr("Antworten")}</button>
            {!inside && group && <button className="ch-quiet" onClick={() => events.current.answerInThread(message)}>{tr("Im Faden antworten")}</button>}
            {(message.text || message.said?.text) && <button className="ch-quiet" onClick={() => { setMenu(""); setMadeSaid(""); void navigator.clipboard.writeText(message.text || message.said!.text!).then(() => setMadeSaid(tr("Kopiert.")), () => setError(tr("Kopieren nicht verfügbar. Bitte den Text markieren und kopieren."))); }}>{tr("Kopieren")}</button>}
            <button className="ch-quiet" onClick={() => { setForwarding([message]); setMenu(""); setMadeSaid(""); }}>{tr("Weiterleiten")}</button>
            <button className="ch-quiet" onClick={() => { setSelected(new Set([key])); setMenu(""); }}>{tr("Nachrichten auswählen")}</button>
            <button className="ch-quiet" onClick={() => { setMaking(message); setMenu(""); setMadeSaid(""); }}>{tr("Daraus anlegen")}</button>
            <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); pin(message.id!, !pinned); }}>{pinned ? tr("Lösen") : tr("Anheften")}</button>
            <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); void keepUnread(!view!.left_unread); }}>{view!.left_unread ? tr("Als gelesen markieren") : tr("Als ungelesen markieren")}</button>
            {markOf(message.id)?.own && <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); void unmark([{ chat: open, message: message.id! }]); }}>{say("Markierung „{0}“ entfernen", markOf(message.id)!.label)}</button>}
            {changeable(message) && recording === null && <button className="ch-quiet" onClick={() => events.current.editSent(message)}>{tr("Ändern")}</button>}
            {own && message.file && !message.voice && message.seq > joined && <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); void change(`/messages/${message.id}/access`, { kind: "attachment", id: message.id }, message.file!.read ? "DELETE" : "POST"); }}>{message.file.read ? tr("Lumen nicht mehr lesen lassen") : tr("Lumen lesen lassen")}</button>}
            {own && message.seq > joined && <button className="ch-quiet" onClick={() => { setWithdrawing(message); setMenu(""); setDialog("withdraw"); }}>{tr("Zurücknehmen")}</button>}
            {own && message.file && !message.voice && message.seq > joined && !message.file.read && <small>{tr("Lumen lesen lassen") + ": " + attachedSaid(false)}</small>}
          </div>}
        </Bubble>}
      {inside === message.seq && <hr className="ch-rule" />}
      {lumenAt(index)}
    </Fragment>;
  }), [view, open, me, names, chats, language, today, line, asking, selected, hit, menu, moreOf, busy, granted, madeAt, recording === null, !!editing]);

  const panel = side === "read" || side === "script" ? view && side : head && side;
  return <div className="ch-page" data-open={!!open} data-side={panel === "lumen" || panel === "read" ? "talk" : !!panel} data-meeting={meet.mode}>
    <nav className="ch-list" aria-label={tr("Chats")}>
      <div className="ch-listhead">
        <h1 tabIndex={-1}>{tr("Chats")}</h1>
        <button className="secondary" onClick={() => void show("group")}>{tr("Neue Gruppe")}</button>
        <button className="secondary" onClick={() => void show("chat")}>{tr("Neuer Chat")}</button>
      </div>
      <div className="ch-filters" role="group" aria-label={tr("Anzeigen")}>
        <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>{tr("Alle")}</button>
        <button aria-pressed={filter === "groups"} onClick={() => setFilter("groups")}>{tr("Gruppen")}</button>
        {/* Not pressed it is a sentence to Lumen like the others: it asks until when and which chats come through, and her yes is on its card. Pressed, one tap takes the quiet time back, as the line below does. */}
        {!!chats?.length && <button className="ch-hush" aria-pressed={!!quiet.length} title={quiet.length ? tr("Tippen beendet die Ruhe.") : tr("Lumen fragt dich, bis wann.")} onClick={() => {
          if (quiet.length) return void endQuiet().catch(failed);
          const chat = open || chats[0].id, words = tr("Ich möchte Ruhe: Meine Mitteilungen sollen warten. Frag mich, bis wann und aus welchen Chats trotzdem Nachrichten durchkommen sollen.");
          if (chat !== open) choose(chat);
          prepare(0, words, chat);
        }}>{tr("Ruhe")}</button>}
        <button className="ch-search" aria-haspopup="dialog" onClick={() => openSearch({ app: "chat" })}>{tr("Suchen")}</button>
      </div>
      <QuietNote listed={quietUntil} />
      {/* Asked beside the open chat, else beside the first one. */}
      {!!chats?.length && <NextAppointment ask={next => {
        const chat = open || chats[0].id, { know, again } = nextSentences(next);
        setFollow(again ? { chat, label: tr("Um 9:30 nochmal zeigen"), words: again, bare: true } : null);
        if (chat !== open) choose(chat);
        prepare(0, know, chat);
      }} />}
      {/* A card from the device's copy could go again with the server's answer and move the list under her finger. */}
      {filter === "all" && heard && !!mine.length && <section className="ch-foryou" aria-labelledby="ch-foryou">
        <h2 id="ch-foryou">{tr("Was braucht mich?")}</h2>
        <ul>{mine.map(chat => <li key={chat.id}>
          <button type="button" onClick={() => choose(chat.id)}><b>{titleOf(chat)}</b><small>{chat.mentioned ? tr("Du wurdest erwähnt") : tr("Direkt an dich")}</small>
            {chat.call && snippet(chat.call, chat.call.link) && <small className="ch-words">{chat.call.lumen ? "Lumen: " : chat.kind === "group" ? nameOf(chat.call.sender) + ": " : ""}{snippet(chat.call, chat.call.link)}</small>}</button>
          {/* Sentences of the one way of asking Lumen, about what is new there; what the messages need is for Lumen to judge. „Erledigt“ only reads the chat. */}
          <div className="ch-acts">
            <button type="button" className="primary" aria-label={say("Mach das: {0}", titleOf(chat))} onClick={() => needs(chat, tr("Mach das, was die neuen Nachrichten von mir brauchen."))}>{tr("Mach das")}</button>
            <button type="button" className="secondary" aria-label={say("Später: {0}", titleOf(chat))} onClick={() => needs(chat, tr("Erinnere mich in einer Stunde an diesen Chat."))}>{tr("Später")}</button>
            <button type="button" className="secondary" aria-label={say("Erledigt: {0}", titleOf(chat))} onClick={() => void api("/chats/" + chat.id + "/read", { seq: chat.last?.seq ?? 0 }).then(() => queue.current?.request(), failed)}>{tr("Erledigt")}</button>
            <button type="button" className="secondary" onClick={() => { choose(chat.id); setToAsk({ chat: chat.id, words: tr("Warum braucht mich das?") }); }}>{tr("Warum?")}</button>
          </div>
        </li>)}</ul>
      </section>}
      <p className="ch-status" role="status">{status}</p>
      {error && !open && !dialog && <p className="error ch-status" role="alert">{error}</p>}
      <ul className="ch-rows">
        {inList.map((chat, at) => chatRow(chat, chat.pinned ? at === 0 && tr("Angeheftet") : inList[at - 1]?.pinned && tr("Weitere")))}
        {!!shelved.length && <li><button className="ch-shelf" aria-expanded={shelfOpen} onClick={() => setShelf(!shelfOpen)}>
          <span><Archive size={20} aria-hidden="true" /></span>
          <span className="ch-row"><span><b>{tr("Archiviert")}</b><small>{shelved.length}</small></span></span>
        </button></li>}
        {shelfOpen && shelved.map(chat => chatRow(chat))}
      </ul>
      {chats && !listed.length && <p className="ch-empty">{filter === "groups" ? tr("Noch keine Gruppe.") : tr("Noch keine Chats. Schreib jemandem auf diesem Server mit „Neuer Chat“.")}</p>}
    </nav>

    <section className={"ch-stage" + (dropping ? " drop" : "")} aria-label={head ? titleOf(head) : tr("Chat")}
      onPaste={event => { const found = pasted(event.clipboardData, tr("Bild")); if (found.length) { event.preventDefault(); attach(found); } }}
      onDragStart={() => { ownDrag.current = true; }} onDragEnd={() => { ownDrag.current = false; }}
      onDragOver={event => {
        const types = event.dataTransfer.types;
        // A file is taken also where nothing can be attached right now: else the browser opens it and leaves Lumen.
        if (!ownDrag.current && types.includes("Files") || view && !editing && types.includes("text/lumen")) { event.preventDefault(); setDropping(!!open && !editing); }
      }}
      onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropping(false); }}
      onDrop={event => {
        setDropping(false);
        const thing = event.dataTransfer.getData("text/lumen");
        if (thing) { event.preventDefault(); addThing(JSON.parse(thing) as Card); return; }
        if (ownDrag.current || !event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        const found = dropped(event.dataTransfer);
        if (found.length) attach(found); else setError(tr("Ein Ordner lässt sich nicht senden, nur einzelne Dateien."));
      }}>
      <PushStrip />
      {!head && <p className="ch-empty">{open ? tr("Wird geladen …") : tr("Wähle links einen Chat.")}</p>}
      {head && <>
        {inside ? <header className="ch-head">
          <button ref={up} type="button" className="secondary ch-panel ch-up" aria-label={tr("Zurück zum Chat")} onClick={leaveThread}><ChevronLeft size={18} aria-hidden="true" />{tr("Zurück")}</button>
          <span className="ch-title"><h2>{tr("Faden")}</h2><small className={writes ? "ch-writing" : undefined}>{writes || titleOf(head)}</small></span>
          <button ref={lens} className="secondary ch-panel" aria-expanded={finding} aria-controls="ch-find" aria-label={tr("In diesem Chat suchen")} title={tr("In diesem Chat suchen")}
            onClick={() => finding ? closeFind() : setFinding(true)}><AppIcon name="search" size={20} /></button>
          <button className={due ? "secondary ch-panel ch-due" : "secondary ch-panel"} aria-expanded={side === "lumen"} aria-controls="ch-side" aria-label={lumenSaid} title={lumenSaid} onClick={() => setSide(side === "lumen" ? "" : "lumen")}><LumenHalo size={18} active={privateRuns.some(active)} /></button>
        </header> : <header className="ch-head">
          <button className="ch-back" aria-label={tr("Zurück zur Chatliste")} onClick={closeChat}><ChevronLeft size={20} aria-hidden="true" /></button>
          <button className="ch-who" aria-label={say(group ? "Gruppeninfo öffnen: {0}" : "Info öffnen: {0}", titleOf(head))} onClick={() => setSide("info")}>
            {face(head)}
            <span className="ch-title">
              <h2>{titleOf(head)}</h2>
              <small className={writes ? "ch-writing" : undefined}>{writes || (group ? head.members.map(member => member.id === me ? tr("du") : nameOf(member.id)).join(", ") + along : tr("Info"))}</small>
            </span>
          </button>
          {meet.head}
          {group && view?.admin && <button className="secondary ch-panel ch-wide" aria-haspopup="dialog" aria-label={tr("Gast dazu")} title={tr("Gast dazu")} onClick={() => setDialog("guest")}><UserPlus size={18} aria-hidden="true" /><span>{tr("Gast")}</span></button>}
          <button ref={lens} className="secondary ch-panel" aria-expanded={finding} aria-controls="ch-find" aria-label={tr("In diesem Chat suchen")} title={tr("In diesem Chat suchen")}
            onClick={() => finding ? closeFind() : setFinding(true)}><AppIcon name="search" size={20} /></button>
          {view && <button className="secondary ch-panel ch-wide" aria-pressed={!!view.pinned} aria-label={view.pinned ? tr("Chat lösen") : tr("Chat anheften")} title={view.pinned ? tr("Chat lösen") : tr("Chat anheften")} disabled={busy} onClick={() => void change("/pin", { pinned: !view.pinned })}><Pin size={18} aria-hidden="true" /></button>}
          <button className={due ? "secondary ch-panel ch-due" : "secondary ch-panel"} aria-expanded={side === "lumen"} aria-controls="ch-side" aria-label={lumenSaid} title={lumenSaid} onClick={() => setSide(side === "lumen" ? "" : "lumen")}><LumenHalo size={18} active={privateRuns.some(active)} /></button>
          <button className="secondary ch-panel ch-wide" aria-expanded={!!side} aria-controls="ch-side" aria-label={side ? tr("Nebenansicht zu") : tr("Aus Lumen")} title={side ? tr("Nebenansicht zu") : tr("Anhängen: etwas aus Lumen oder vom Gerät")} onClick={() => setSide(side ? "" : "add")}><PanelRight size={18} aria-hidden="true" /><span>{side ? tr("Nebenansicht zu") : tr("Aus Lumen")}</span></button>
        </header>}
        {finding && <ChatFind key={open} chat={open} me={me} show={seq => { setHit(seq); if (seq) setWanted(seq); }} close={closeFind} />}
        {selected && <div className="ch-selection" role="group" aria-label={tr("Nachrichten auswählen")}>
          <span role="status">{say("{0} ausgewählt", String(selection.length))}</span>
          <button disabled={!selection.length} onClick={() => { setForwarding(selection); setMadeSaid(""); }}><Forward size={16} aria-hidden="true" />{tr("Weiterleiten")}</button>
          <MarkSelection key={open} numbers={selection.map(message => message.seq)} open={openMark} ask={sentence => { setSelected(null); void askAlone(open, sentence); }} />
          <button className="secondary" onClick={() => setSelected(null)}>{tr("Abbrechen")}</button>
        </div>}
        {meet.bars}
        {!inside && pins.length > 0 && <details className="ch-pins" key={open}>
          <summary>
            <Pin size={16} aria-hidden="true" />
            <span><b>{tr("Angeheftet")}</b> {snippet(pins[0], pins[0].link)}</span>
            {pins.length > 1 && <small>{pins.length}</small>}
            <ChevronDown size={16} aria-hidden="true" />
          </summary>
          <ul>
            {pins.map(row => <li key={row.id}>
              {/* The way to the message, however old it is. */}
              <button className="ch-pin" onClick={event => { event.currentTarget.closest("details")!.open = false; setWanted(row.id); }}>
                <b>{author(row)}</b><span>{snippet(row, row.link)}</span>
              </button>
              <button className="ch-quiet" disabled={busy} aria-label={say("Lösen: {0}", snippet(row, row.link).slice(0, 60))} onClick={() => pin(row.id, false)}>{tr("Lösen")}</button>
            </li>)}
          </ul>
        </details>}
        <div className="ch-stream" ref={stream} role="log" aria-label={tr("Nachrichten")} tabIndex={0} onScroll={event => { if (event.currentTarget.clientHeight === measured.current.room) measure(); look(); }}
          onKeyDown={event => { if (event.key === "End" && !event.shiftKey && !(event.target as Element).closest("input,textarea,select")) { event.preventDefault(); toNewest(); } }}>
          {!view && <p className="ch-empty" role="status">{tr(online ? "Du kannst schon schreiben. Der Verlauf wird geladen." : "Du kannst schon schreiben. Der Verlauf kommt, sobald du wieder Netz hast.")}</p>}
          {view?.older && <button className="secondary ch-older" onClick={() => void older()}>{tr("Ältere Nachrichten laden")}</button>}
          {view && !messages.length && !unsent.length && !boxes.length && <p className="ch-empty">{tr("Noch keine Nachricht")}</p>}
          {inside && !view!.older && !opening && <p className="ch-note">{tr(inside <= joined ? "Nachricht von vor deinem Beitritt" : "Nachricht nicht mehr da")}</p>}
          {lumenAt(-1)}
          {historyRows}
          {view?.detached && <button className="secondary ch-older ch-newer" onClick={() => void newer()}>{tr("Neuere Nachrichten laden")}</button>}
          {unsent.map((entry, index) => {
            // In a thread only its own; the chat shows every one, so that nothing gets lost from sight.
            if (inside && entry.reply?.thread !== inside) return null;
            const earlier = unsent.slice(0, index).filter(row => !inside || row.reply?.thread === inside).at(-1), end = drawn.at(-1);
            const previous = earlier ? { created: earlier.created, own: true } : end ? { created: end.created, own: end.sender === me && !end.note && !(end.thread && !inside) } : null;
            const first = !previous || day(previous.created) !== day(entry.created);
            return <Fragment key={entry.key}>
              {first && <p className="ch-day">{day(entry.created)}</p>}
              <article className={"ch-message own" + (!first && previous?.own ? " same" : "") + (entry.error ? " refused" : "")} aria-label={`${tr("Du")}, ${clock(entry.created)}`}>
                <div className="ch-line">
                  <div className="ch-bubble">
                    {entry.reply && !(inside && entry.reply.id === opening?.id) && <span className={"ch-quote p" + tint(entry.reply.sender)}><b>{!inside && entry.reply.thread ? tr("Im Faden") + " · " : ""}{author(entry.reply)}</b><span>{snippet(latest(entry.reply), linked(entry.reply.id)[0])}</span></span>}
                    {entry.text.trim() && <Words text={entry.text.trim()} />}
                    {entry.attached && <span className="ch-file"><FileText size={22} aria-hidden="true" /><span>
                      <b>{entry.attached.voice ? say("Sprachnachricht {0}", mmss(entry.attached.voice)) : entry.attached.file.name}</b><small>{bytes(entry.attached.file.size)}</small>
                    </span></span>}
                    {entry.progress && !entry.error && <progress className="ch-progress" max={100} value={parseInt(entry.progress)} aria-label={tr("Hochladen")} />}
                    {entry.links.map(card => <LinkCard key={card.kind! + card.id} card={card} />)}
                    <span className="ch-meta"><time dateTime={entry.created}>{clock(entry.created)}</time>
                      {!entry.error && (entry.seq ? <Ticks state="sent" /> : <>{entry.progress}<span className="ch-ticks pending" role="img" aria-label={tr("unterwegs")} title={tr("unterwegs")}><Clock size={13} aria-hidden="true" /></span></>)}
                    </span>
                  </div>
                </div>
                {/* What waits (for a connection or behind another) can be changed or taken out; what is really on its way cannot,
                    but a file that is still going into the Drive can be called off. */}
                {(entry.error || entry.held || waits(index) || calling(entry)) && <div className="ch-refused">
                  {calling(entry) && <button type="button" className="secondary" onClick={() => callOff(entry.key)}>{tr("Abbrechen")}</button>}
                  {entry.held && !waits(index) && <span className="ch-held" role="status">{typeof entry.held === "string" ? say("Noch nicht gesendet. {0} Lumen versucht es von selbst weiter.", entry.held) : tr("Wartet auf die Verbindung und geht dann von selbst raus.")}</span>}
                  {entry.error && <>
                    <span role="alert">{entry.error}</span>
                    {!entry.lost && <button className="secondary" onClick={() => sending.again(entry.key, { session: csrf, gone: false })}>{tr("Erneut senden")}</button>}
                  </>}
                  {/* A reference that is gone cannot be taken out here: such a one comes back into the empty input. */}
                  {!calling(entry) && !entry.gone && !entry.attached?.voice && recording === null && <button className="ch-quiet" onClick={() => editUnsent(entry)}>{tr("Ändern")}</button>}
                  {!calling(entry) && <button className="ch-quiet" onClick={() => sending.drop(row => row.key === entry.key)}>{tr("Verwerfen")}</button>}
                </div>}
              </article>
              {/* It stands in for the run until the chat shows the message. Stored below a gap, that may be long after Lumen
                  is done: then no card stands here, as for every message that is not on the page. */}
              {entry.ask && !entry.error && !entry.held && !waits(index) && !(entry.seq && view?.detached) && <LumenRun chat={open} run={{ task: "", key: entry.key, message: entry.key, created: entry.created, state: "queued" }} newest />}
            </Fragment>;
          })}
        </div>
        {(view?.detached || under) && <button className="secondary ch-latest" onClick={toNewest}>{tr("Zu den neuesten")}</button>}
        {back && !side && <button type="button" className="secondary ch-backlumen" onClick={() => { setBack(false); setSide("lumen"); }}><LumenHalo size={16} />{tr("Zurück zu Lumen")}</button>}
        {away?.chat === open && !side && <button type="button" className="secondary ch-backlumen" onClick={() => {
          if (!history.state?.chShared) setSide("info");
          // A thread opened on top of the list's step goes along: both steps at once.
          else if (history.state.chShared === true && history.state.chThread) history.go(-2); else goBack();
        }}><ChevronLeft size={16} aria-hidden="true" />{tr("Zurück zu „Geteiltes“")}</button>}
        <form className="ch-composer" onSubmit={send}>
          {/* Pressing here leaves the cursor in the input (and a phone its keyboard). */}
          {markedId && <ul className="ch-mentions" id="ch-mentions" role="listbox" aria-label={tr("Person erwähnen")} onMouseDown={event => event.preventDefault()}>
            {callable.map((id, at) => <li key={id} id={"ch-mention-" + id} role="option" aria-selected={at === marked} onClick={() => call(id)}>
              {id === "lumen" ? <span className="ch-face" aria-hidden="true"><LumenHalo size={22} /></span> : <Face group={false} person={id} name={nameOf(id)} />}<span>{calledName(id)}</span>
            </li>)}
          </ul>}
          {!dialog && (error || refused && side !== "lumen") && <p className="error" role="alert">{error || refused}</p>}
          <p className="ch-status" role="status">{madeSaid}</p>
          {editing && <div className="ch-replybar">
            <span className="ch-quote"><b>{tr("Nachricht ändern")}</b><span>{editing.message ? snippet(latest(editing.message), linked(editing.message.id)[0]) : editing.entry!.text || editing.entry!.attached?.file.name}</span></span>
            <button type="button" aria-label={tr("Ändern abbrechen")} onClick={() => { setEditing(null); field.current?.focus(); }}><X size={18} aria-hidden="true" /></button>
          </div>}
          {!editing && waiting && <WaitingFiles waiting={waiting} busy={busy} change={next => pick(open, next)} />}
          {!editing && waiting && each(waiting).some(row => tooLong.current.has(row.file)) && <div className="ch-pending"><small role="status">{tr("Der Text ist zu lang für eine Nachricht. Er hängt als Textdatei an.")}</small></div>}
          {!editing && waiting && (!waiting.voice || !!waiting.more?.length) && !(calls && alone[open] !== false && !isDesktopPresentation()) && <div className="ch-pending"><small role="status">{attachedSaid(hasGuests)}</small></div>}
          {!editing && pending.length > 0 && <div className="ch-pending" role="group" aria-label={tr("Wird mitgeschickt")}>
            {pending.map(card => <button type="button" key={card.kind! + card.id} disabled={busy} aria-label={say("{0} entfernen", cardTitle(card))}
              onClick={() => setPending(old => old.filter(row => row !== card))}>
              <AppSign kind={card.kind!} size={18} /><span>{cardLabel(card)}</span><X size={15} aria-hidden="true" />
            </button>)}
            {pending.length >= 10 && <small role="status">{tr("Mehr als zehn Verweise gehen nicht in eine Nachricht.")}</small>}
            {pending.some(card => card.own) && <small role="status">{readersSaid(hasGuests, pending)}</small>}
            {pending.filter(card => card.mine).map(card => <label className="ch-together" key={"write" + card.id}>
              <input type="checkbox" checked={!!card.write} disabled={busy}
                onChange={event => setPending(old => old.map(row => row === card ? { ...row, write: event.target.checked } : row))} />
              <span><b>{pending.length > 1 ? say("Bei „{0}“ mitschreiben lassen", cardTitle(card)) : tr("Mitschreiben")}</b><small>{writersSaid()}</small></span>
            </label>)}
          </div>}
          {!editing && reply && reply.id !== opening?.id && <div className="ch-replybar">
            <span className={"ch-quote p" + tint(reply.sender)}><b>{!inside && reply.thread ? tr("Im Faden") + " · " : ""}{author(reply)}</b><span>{snippet(latest(reply), linked(reply.id)[0])}</span></span>
            <button type="button" aria-label={tr("Antwort verwerfen")} onClick={() => setReply(null)}><X size={18} aria-hidden="true" /></button>
          </div>}
          {calls && <div className="ch-asking">
            <LumenHalo size={18} />
            <span role="status">{tr(alone[open] !== false ? "Nur du siehst die Frage und die Antwort." : "Alle im Chat sehen deine Frage. Lumen sendet erst mit deiner Erlaubnis.")}{alone[open] !== false && <>{waiting && " " + tr(isDesktopPresentation() ? "Der Anhang geht nicht mit." : "Der Anhang geht mit zu Lumen und liegt in deinem Drive.")}{pending.length > 0 && " " + tr("Verweise gehen nicht mit.")}</>}</span>
            <button type="button" aria-pressed={alone[open] !== false} onClick={() => { setAlone(old => ({ ...old, [open]: old[open] === false })); field.current?.focus(); }}>{tr("Nur ich")}</button>
          </div>}
          {/* Outside the input row: that row gives way to the recording, and a file is picked then, too. */}
          <input ref={picker} type="file" multiple hidden onChange={event => {
            const found = Array.from(event.target.files ?? []);
            event.target.value = "";
            attach(found);
          }} />
          {recording !== null ? <div className="ch-input">
            {/* The button that started it is gone: the focus stays in the chat, so that Ctrl+V still reaches it. */}
            <span className="ch-rec" role="timer" tabIndex={-1} ref={keepFocus}>● {say("Aufnahme {0}", mmss(recording))}</span>
            <span className="ch-gap" />
            <button type="button" className="ch-quiet" onClick={() => stopRecording("drop")}>{tr("Verwerfen")}</button>
            <button type="button" className="primary ch-send" aria-label={tr("Sprachnachricht senden")} title={tr("Sprachnachricht senden")} onClick={() => stopRecording("send")}><SendHorizontal size={20} aria-hidden="true" /></button>
          </div> : <div className="ch-input">
            {!editing && <button type="button" className="ch-round quiet" disabled={!view || busy} aria-label={tr("Anhängen: etwas aus Lumen oder vom Gerät")} title={tr("Anhängen: etwas aus Lumen oder vom Gerät")} onClick={() => setSide("add")}><Plus size={22} aria-hidden="true" /></button>}
            <textarea ref={field} rows={1} maxLength={MESSAGE} aria-label={tr("Nachricht")} placeholder={inside ? tr("Antworten …") : tr("Nachricht")} value={value}
              onPaste={event => { if (!pasted(event.clipboardData, "").length) fit(event, event.clipboardData); }}
              onDrop={event => { if (!ownDrag.current && !["Files", "text/lumen"].some(type => event.dataTransfer.types.includes(type))) fit(event, event.dataTransfer); }}
              aria-autocomplete="list" aria-controls={markedId ? "ch-mentions" : undefined} aria-activedescendant={markedId}
              onChange={event => { write(event.target.value); writing.say(event.target.value); setCaret(event.target.selectionStart); setChoice(0); if (event.target.value[shut] !== "@") setShut(-1); }}
              onSelect={event => setCaret(event.currentTarget.selectionStart)} onFocus={() => setTyping(true)} onBlur={() => setTyping(false)}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing) return;
                // With a keyboard Enter sends and Shift+Enter breaks the line; on a touch screen Enter breaks it.
                const enter = event.key === "Enter" && !event.shiftKey && !matchMedia("(pointer: coarse)").matches;
                if (callable.length) {
                  const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
                  if (step) { event.preventDefault(); setChoice((marked + step + callable.length) % callable.length); return; }
                  if (enter || event.key === "Tab" && !event.shiftKey) { event.preventDefault(); call(callable[marked]); return; }
                  if (event.key === "Escape") { event.preventDefault(); setShut(token!.index); return; }
                }
                if (enter) { event.preventDefault(); send(); }
                if (event.key === "Escape" && (editing || reply)) { event.preventDefault(); if (editing) setEditing(null); else setReply(null); }
                // As in other messengers: "up" in the empty input changes the last own message.
                if (event.key === "ArrowUp" && !value && !editing) {
                  const mine = [...drawn].reverse().find(row => (inside || !row.thread) && changeable(row));
                  if (mine) { event.preventDefault(); editSent(mine); }
                }
              }} />
            {/* As usual: without words or a file the microphone, with them the send button. */}
            {editing
              ? <button className="primary ch-send" aria-label={tr(editing.entry?.error ? "Senden" : "Speichern")} title={tr(editing.entry?.error ? "Senden" : "Speichern")} disabled={!canSave}>
                {editing.entry?.error ? <SendHorizontal size={20} aria-hidden="true" /> : <Check size={20} aria-hidden="true" />}
              </button>
              : !content
              ? <button type="button" className="ch-round" disabled={!view || busy || looked !== open} aria-label={tr("Sprachnachricht aufnehmen")} title={tr("Sprachnachricht aufnehmen")} onClick={() => void record()}><Mic size={20} aria-hidden="true" /></button>
              : <button className="primary ch-send" aria-label={tr("Senden")} title={tr("Senden")} disabled={!canSend}><SendHorizontal size={20} aria-hidden="true" /></button>}
          </div>}
          {!editing && looked !== open && <div className="ch-loading" role="status" aria-busy="true">{tr("Wird geladen …")}</div>}
        </form>
      </>}
    </section>

    {side === "lumen" && head && <LumenPanel key={open + filled} me={me} chat={open} refused={refused} context={inside ? tr("Zu diesem Faden") : say("Zu {0}", titleOf(head))}
      runs={privateRuns} unasked={unasked} minutes={seq => read<number>("panel-minutes", me, open) === seq || messages.some(message => message.seq === seq && isMinutes(message))}
      say={(words, to, about, things, back) => void askAlone(open, words, about || undefined, undefined, false, { meeting: meet.written, to, bare: about === 0, things, back })}
      unmark={marked => void unmark(marked, e => setRefused((e as Error).message))}
      follow={follow?.chat === open && (!follow.mark || view?.marks?.some(mark => mark.label === follow.mark && !ticked(mark.message)))
        ? { label: follow.label, go: () => void askAlone(open, follow.words, undefined, undefined, false, follow) } : undefined}
      happened={happened}
      take={editing ? undefined : words => { if (meet.mode) meet.talking(); else aside(); adopt(words); }} close={() => { setRefused(""); setSide(""); }} changed={() => { setRefused(""); queue.current?.request(); }} failed={e => setRefused((e as Error).message)} />}
    {side === "script" && view && script && <ChatScript key={script.visit} meeting={script.meeting} at={script.at} line={script.line} close={closeScript} />}
    {side === "read" && view && thing?.write && <ChatNote key={thing.message + thing.id} from={thing.from} close={closeRead}
      path={`/chats/${open}/messages/${thing.message}/note/${thing.id}`} />}
    {side === "read" && view && thing && !thing.write && <ChatRead key={thing.message + thing.id} from={thing.from} close={closeRead}
      path={`/chats/${open}/messages/${thing.message}/things/${thing.kind}/${thing.id}`}
      version={JSON.stringify(linked(thing.message).find(link => link.id === thing.id) ?? null)} />}
    {side && side !== "lumen" && side !== "script" && side !== "read" && head && <aside className="ch-side" id="ch-side" aria-label={tr("Nebenansicht")}>
      <div className="ch-sidehead">
        <button className="ch-tab" aria-pressed={side === "add"} onClick={() => setSide("add")}>{tr("Aus Lumen")}</button>
        <button className="ch-tab" aria-pressed={side === "info"} onClick={() => setSide("info")}>{group ? tr("Gruppeninfo") : tr("Info")}</button>
        <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={() => setSide("")}><X size={18} aria-hidden="true" /></button>
      </div>
      {side === "add" ? <div className="ch-sidebody">
        {/* A change keeps what the message carries; whatever were picked now would only turn up with the next one. */}
        {editing ? <small>{tr("Beim Ändern einer Nachricht lässt sich nichts anhängen.")}</small> : <>
          <small>{tr(matchMedia("(pointer: coarse)").matches ? "Es bleibt in seiner App."
            : "Zieh etwas in den Chat oder drücke +. Es bleibt in seiner App.")}</small>
          <button className="secondary" disabled={busy} onClick={() => picker.current?.click()}>{tr("Datei oder Bild vom Gerät")}</button>
          <FromLumen add={addThing} />
        </>}
      </div> : !view ? <p className="ch-empty" role="status">{tr(online ? "Wird geladen …" : "Ohne Verbindung nicht verfügbar.")}</p> : <div className="ch-sidebody">
        {face(view, true)}
        {group && view.admin ? <>
          <form key={view.id + view.name} className="ch-rename" onSubmit={event => {
            event.preventDefault();
            const name = String(new FormData(event.currentTarget).get("name")).trim();
            if (name && name !== view.name) void change("", { name }, "PATCH");
          }}>
            <input name="name" maxLength={60} required aria-label={tr("Gruppenname")} defaultValue={view.name} />
            <button className="secondary" disabled={busy}>{tr("Umbenennen")}</button>
          </form>
          <Pictures value={view.icon} pick={icon => { if (icon !== view.icon) void change("", { icon }, "PATCH"); }} />
        </> : <p className="ch-name">{titleOf(view)}</p>}
        {/* Here too what a narrow header has no room for. */}
        <button className="secondary" disabled={busy} onClick={() => void change("/pin", { pinned: !view.pinned })}><Pin size={18} aria-hidden="true" />{view.pinned ? tr("Chat lösen") : tr("Chat anheften")}</button>
        {meet.schedule}
        <button className="secondary" disabled={busy} onClick={() => void keepUnread(!view.left_unread)}><CircleDot size={18} aria-hidden="true" />{view.left_unread ? tr("Als gelesen markieren") : tr("Als ungelesen markieren")}</button>
        <small>{tr("Für später: Der Chat zählt bei dir als ungelesen, bis du ihn wieder öffnest oder darin schreibst. Niemand merkt es.")}</small>
        <button className="secondary" disabled={busy} onClick={() => void change("/archive", { archived: !view.archived })}><Archive size={18} aria-hidden="true" />{view.archived ? tr("Aus dem Archiv holen") : tr("Archivieren")}</button>
        <small>{view.archived ? tr("Steht bei dir unter „Archiviert“.") : tr("Räumt den Chat nur aus deiner Liste. Nichts wird gelöscht, niemand merkt es.")} {!view.muted ? tr("Eine neue Nachricht holt ihn zurück.") : group ? tr("Weil er stumm ist, holt ihn nur eine Nachricht zurück, die dich mit @ erwähnt.") : tr("Weil er stumm ist, bleibt er dort.")}</small>
        <button className="secondary" disabled={busy} onClick={() => void change("/mute", { muted: !view.muted })}>{view.muted ? tr("Stummschaltung aufheben") : tr("Stumm schalten")}</button>
        <small>{!view.muted ? <>{tr("Jede neue Nachricht meldet sich.")} <a href="/?app=settings&section=notifications" {...isDesktopPresentation() ? { target: "_blank", rel: "noopener noreferrer" } : {}}>{tr("Wie und wann, stellst du bei den Mitteilungen ein.")}</a></> : group ? tr("Stumm: Mitteilung nur, wenn dich jemand mit @ erwähnt.") : tr("Stumm: keine Mitteilungen aus diesem Chat.")}</small>
        {watch && <>
          <button className="secondary" disabled={busy} onClick={() => watch(view.id)}>{tr("Lumen achtet hier auf Nachrichten")}</button>
          <small>{tr("Du richtest eine Routine ein: Lumen liest, wenn andere hier schreiben, und handelt mit deinen Rechten. Senden und Ändern brauchen dein Erlauben.")}</small>
        </>}
        <SharedList key={view.id} chat={view.id} nameOf={nameOf} named={named}
          version={JSON.stringify([view.links, view.messages.filter(message => message.file || message.withdrawn).map(message => [message.seq, message.withdrawn])])}
          kept={away?.chat === open ? away.found : undefined}
          look={(at, among, show) => setViewed({ src: at.src, among, show })}
          relook={among => setViewed(old => old?.among ? { ...old, among } : old)}
          jump={(message, found, entry) => {
            if (matchMedia("(max-width: 760px)").matches) {
              // The info makes way on a phone: the list waits behind the chat, a step of history further.
              const body = document.querySelector<HTMLElement>("#ch-side .ch-sidebody")!;
              setAway({ chat: open, found, meeting: history.state?.chMeeting, top: body.scrollTop, entry: [...body.querySelectorAll(".lk-shared .lk-card")].indexOf(entry) });
              // In a thread no step goes on top of the thread's: that one is taken (`sharedStep`).
              if (history.state?.chThread) history.replaceState({ ...history.state, chShared: 2 }, "");
              else history.pushState({ ...history.state, chShared: true }, "");
              setBack(false); setSide("");
            }
            setWanted(message);
          }} />
        {group && <>
        <h3>{say("{0} Personen", String(members.length))}</h3>
        <ul className="ch-members">
          {members.map(member => <li key={member.id}>
            <Face group={false} person={member.id} name={nameOf(member.id)} />
            <span>{nameOf(member.id)}{member.id === me && ` (${tr("du")})`}{member.admin && <small>{tr("verwaltet")}</small>}</span>
            {view.admin && member.id !== me && <span className="ch-manage">
              {member.admin ? <button className="secondary" disabled={busy} aria-label={say("{0} nicht mehr verwalten lassen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}/admin`, undefined, "DELETE")}>{tr("Nicht mehr mitverwalten")}</button>
                : <button className="secondary" disabled={busy} aria-label={say("{0} verwalten lassen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}/admin`, {})}>{tr("Mitverwalten")}</button>}
              <button className="secondary" disabled={busy} aria-label={say("{0} entfernen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}`, undefined, "DELETE")}>{tr("Entfernen")}</button>
            </span>}
          </li>)}
        </ul>
        {view.admin && <button className="secondary" onClick={() => void show("add")}>{tr("Person dazu")}</button>}
        {view.admin && meet.series && <small>{tr("Wer entfernt wird und den Gastlink der sich wiederholenden Besprechung kennt, kommt damit weiter hinein, bis du ihn erneuerst: in der Besprechung unter „Personen“ mit „Link erneuern“.")}</small>}
        <small>{tr("Wer verwaltet: Name, Bild, Projekt, Personen dazu und raus, weitere Verwalter. Alle: schreiben, reagieren, stumm schalten und gehen. Wer neu dazukommt, liest ab seinem Beitritt, wer wiederkommt auch den Verlauf von früher.")}</small>
        <h3>{tr("Gäste")}</h3>
        {!guests.length && <small>{tr("Niemand ohne Konto liest hier mit.")}</small>}
        <ul className="ch-members">
          {guests.map(guest => <li key={guest.id}>
            <Face group={false} person={guest.id} name={guest.name} />
            <span>{guest.name}<small>{tr("Gast, ohne Konto")}</small></span>
            <span className="ch-manage">
              <button className="secondary" aria-haspopup="dialog" aria-label={say("So sieht {0} es", guest.name)} onClick={() => { setGuestSeen(guest); setDialog("sees"); }}>{tr("Ansehen")}</button>
              {guest.key && <button className="secondary" aria-label={say("Link für {0} kopieren", guest.name)} onClick={() => void navigator.clipboard.writeText(guestLink(guest.key!, guest.main_address)).then(() => setStatus(tr("Link kopiert.")), () => setStatus(say("Kopieren ging nicht. Der Link: {0}", guestLink(guest.key!, guest.main_address))))}>{tr("Link kopieren")}</button>}
              {view.admin && <button className="secondary" disabled={busy} aria-label={say("Zugang von {0} beenden", guest.name)} onClick={() => void change(`/guests/${guest.id}/end`, {})}>{tr("Zugang beenden")}</button>}
            </span>
          </li>)}
        </ul>
        {view.admin && <button className="secondary" aria-haspopup="dialog" onClick={() => setDialog("guest")}>{tr("Gast dazu")}</button>}
        <h3>{tr("Projekt")}</h3>
        {view.admin && <select aria-label={tr("Verknüpftes Projekt")} disabled={busy} value={view.project ? view.project.id ?? "locked" : ""}
          onChange={event => void change("/project", { id: event.target.value || null }, "PUT")}>
          <option value="">{tr("Kein Projekt")}</option>
          {view.project && !projects.some(project => project.id === view.project!.id) && <option value={view.project.id ?? "locked"} disabled>{cardTitle(view.project)}</option>}
          {projects.map(project => <option key={project.id} value={project.id}>{project.title}</option>)}
        </select>}
        {view.project ? <LinkCard card={view.project} at={`/?app=chat&chat=${view.id}`} /> : !view.admin && <small>{tr("Keines verknüpft.")}</small>}
        <small>{tr("Verknüpft, nicht ersetzt: Material und Rechte bleiben im Projekt.")}</small>
        <button className="secondary ch-leave" onClick={() => setDialog("leave")}>{tr("Gruppe verlassen")}</button>
        </>}
      </div>}
    </aside>}

    {making && view && <MakeDialog chat={view.id} path={`/chats/${view.id}/messages/${making.id}/made`} message={making.id!} text={wordsOf(making)} links={linked(making.id)}
      project={view.project} close={() => setMaking(null)}
      done={said => { setMaking(null); setMadeSaid(said); queue.current?.request(); }} />}
    {forwarding && view && <ForwardDialog from={view.id} messages={forwarding.map(message => message.id!)}
      links={forwarding.flatMap(message => linked(message.id))} files={forwarding.some(message => !!message.file && !message.voice)} what={forwarded.length === 1 ? snippet(latest(forwarded[0]), linked(forwarded[0].id)[0]) : say("{0} Nachrichten", String(forwarded.length))}
      chats={(chats ?? []).map(chat => ({ id: chat.id, title: titleOf(chat), group: chat.kind === "group", icon: chat.icon, person: partner(chat.members), guests: chat.guests }))}
      close={() => setForwarding(null)}
      done={target => { choose(target.id); setMadeSaid(say("Weitergeleitet an „{0}“.", target.title)); queue.current?.request(); }} />}
    {dialog === "chat" && <Modal title={tr("Neuer Chat")} close={() => { first.current = firstShare.current = undefined; setDialog(""); }}>
      <p className="muted">{tr("Mit einer Person auf diesem Server.")}</p>
      {!people.length && <p className="muted">{tr("Auf diesem Server gibt es noch kein weiteres Konto.")}</p>}
      <ul className="ch-people">{people.map(person => <li key={person.id}><button disabled={busy} onClick={() => void start({ person: person.id })}>
        <Face group={false} person={person.id} name={person.name} /><span>{person.name}</span>
      </button></li>)}</ul>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {dialog === "group" && <Modal title={tr("Neue Gruppe")} close={() => setDialog("")}
      action={<button className="primary" form="ch-new-group" disabled={busy}>{tr("Gruppe anlegen")}</button>}>
      <form id="ch-new-group" onSubmit={create}>
        <label className="ch-field">{tr("Name")}<input name="name" maxLength={60} required placeholder={tr("z. B. Urlaub")} /></label>
        <Pictures value={picture} pick={setPicture} />
        <fieldset><legend>{tr("Personen mit Konto auf diesem Server")}</legend>
          {people.map(person => <label key={person.id} className="ch-check"><input type="checkbox" name="person" value={person.id} />{person.name}</label>)}
        </fieldset>
        {projects.length > 0 && <label className="ch-field">{tr("Mit einem Projekt verknüpfen (freiwillig)")}<select name="project" defaultValue="">
          <option value="">{tr("Kein Projekt")}</option>
          {projects.map(project => <option key={project.id} value={project.id}>{project.title}</option>)}
        </select></label>}
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </Modal>}
    {dialog === "guest" && view && <InviteGuest chat={view.id} changed={() => queue.current?.request()} close={() => setDialog("")} />}
    {dialog === "sees" && view && guestSeen && <GuestSees chat={view.id} guest={guestSeen} close={() => setDialog("")} />}
    {dialog === "add" && <Modal title={tr("Person dazu")} close={() => setDialog("")}>
      {!absent.length && <p className="muted">{tr("Alle Konten sind schon in der Gruppe.")}</p>}
      <ul className="ch-people">{absent.map(person => <li key={person.id}><button disabled={busy} onClick={async () => { if (await change("/members", { people: [person.id] })) setDialog(""); }}>
        <Face group={false} person={person.id} name={person.name} /><span>{person.name}</span>
      </button></li>)}</ul>
      <p className="muted">{tr("Wer neu dazukommt, liest ab seinem Beitritt, wer wiederkommt auch den Verlauf von früher.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {dialog === "withdraw" && withdrawing && <Modal title={tr("Nachricht zurücknehmen?")} close={() => setDialog("")}
      action={<button className="secondary ch-leave" disabled={busy} onClick={async () => {
        if (await change(`/messages/${withdrawing.id}`, undefined, "DELETE")) setDialog("");
      }}>{tr("Zurücknehmen")}</button>}>
      <p>{tr("Für alle im Chat bleibt nur „Nachricht zurückgenommen“. Wer sie schon gesehen hat, kennt sie.")}</p>
      {withdrawing.file && <p className="muted">{tr("Die Datei bleibt in deinem Drive.")}</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {dialog === "leave" && view && <Modal title={say("„{0}“ verlassen?", view.name)} close={() => setDialog("")}
      action={<button className="secondary ch-leave" disabled={busy} onClick={async () => {
        const name = view.name;
        if (!await change(`/members/${me}`, undefined, "DELETE")) return;
        current.current = ""; forget(view.id);
        setOpen(""); setRoom(null); setSide(""); setDialog(""); setText(""); setPending([]); setWaiting(null); setEditing(null); setStatus(say("Du hast „{0}“ verlassen.", name));
        void loadList().catch(failed);
      }}>{tr("Verlassen")}</button>}>
      <p>{tr("Du siehst die Gruppe und ihren Verlauf danach nicht mehr.")}</p>
      {error && <p className="error" role="alert">{error}</p>}
    </Modal>}
    {/* The viewer of Photos, which reads no more of a picture than this. One picture alone has nothing to step to. */}
    {shot && <PhotoLightbox photo={asPhoto(shot)} list={among.length > 1 ? among.map(asPhoto) : []} source={pictureSource} select={photo => setViewed(old => old && { ...old, src: photo.id })}
      close={() => setViewed(null)} label={tr("Bildansicht")} closeLabel={tr("Schließen")} loading={false} hasMore={false} more={() => undefined}
      actions={<>
        <a className="button" href={shot.src} download={shot.name}><Download size={16} aria-hidden="true" />{tr("Speichern")}</a>
        {viewed!.show && <button type="button" onClick={() => { setViewed(null); viewed!.show!(shot.message); }}><MessageSquare size={16} aria-hidden="true" />{tr("Im Chat zeigen")}</button>}
      </>} />}
    {meet.room}
  </div>;
}
