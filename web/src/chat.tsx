import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type FormEvent } from "react";
import { flushSync } from "react-dom";
import { BellOff, Check, CheckCheck, ChevronDown, ChevronLeft, Clock, Download, FileText, Forward, Mic, MoreHorizontal, PanelRight, Pause, Pin, Play, Plus, SendHorizontal, UserPlus, X } from "lucide-react";
import { api, csrf } from "./api";
import { AppIcon } from "./app-icon";
import { recordAudio } from "./audio";
import { ago, clock, Face, mmss, stamp, tint } from "./chat-face";
import { added, dropped, moment, pasted } from "./chat-files";
import { WaitingFiles } from "./chat-files-view";
import { ChatFind } from "./chat-find";
import { ForwardDialog, type Target } from "./chat-forward";
import { guestLink, GuestSees, InviteGuest, type ChatGuest } from "./chat-guests";
import { MakeDialog, Modal } from "./chat-make";
import { useMeetings } from "./chat-meetings";
import { appKeeps, attachmentStore, back, chatStore, createOutbox, deviceStore, forgetShared, leave, read, takeFromApp, write as keepOn, type Outgoing } from "./chat-outbox";
import { AppSign, attachedSaid, bytes, cardLabel, cardTitle, forLumen, FromLumen, LinkCard, MadeChip, offered, Readable, readersSaid, SharedList, Unseen, UnseenList, type Card } from "./chat-links";
import { PushStrip } from "./web-push";
import { active, asksLumen, LumenRun, lumenPrompt, settled, type Marked, type Run } from "./chat-lumen";
import { MadeSteps, useMade } from "./chat-made";
import { doneSentence, groupSentence, MarkChip, MarkSelection, type Mark } from "./chat-marks";
import { NextAppointment, nextSentences } from "./chat-next";
import { parts } from "./chat-script";
import { ChatRead } from "./chat-read";
import { ChatScript } from "./chat-script-view";
import { LumenPanel } from "./chat-panel";
import { DECIDED, endQuiet, QuietNote } from "./task-steps";
import { forYou } from "./for-you";
import { plain } from "./chat-words";
import { Words } from "./chat-words-view";
import { useWriting } from "./chat-writing";
import { uploadDrive } from "./drive-upload";
import { locale, tr, useLanguage } from "./i18n";
import { openSearch } from "./search";
import { liveConnected, liveRefresh } from "./live-refresh";
import { LumenHalo } from "./lumen-halo";
import PhotoLightbox from "./photo-lightbox";
import type { Photo } from "./photos";
import { refreshQueue } from "./refresh-queue";
import { noAnswer } from "./signed-in";
import { isDesktopPresentation } from "./app-routes";
import "./chat.css";

type Member = { id: string; admin?: boolean; since: number; read: number; delivered: number };
/** What a message carries besides its words: a file of the sender's Drive, a voice message the seconds. */
type Carried = {
  file?: { name: string; mime: string; size: number; /** Lumen may read it here. */ read?: boolean } | null; voice?: number | null;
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
type Row = { id: string; kind: "direct" | "group"; name: string; icon: string; /** Somebody without an account reads along. */ guests?: boolean; muted: boolean; pinned?: boolean; unread: number; mentioned?: boolean; /** The end of her quiet time while it holds this chat's notices. */ quiet_until?: string | null; members: Member[]; last: Message | null };
type Room = {
  id: string; kind: "direct" | "group"; name: string; icon: string; admin: boolean; muted: boolean; pinned?: boolean; members: Member[]; messages: Message[];
  reactions: { message: string; sign: string; who: string[] }[]; links: Link[]; marks?: Mark[]; project?: Card | null; older?: boolean; more?: boolean; names: Record<string, string>;
  /** Who reads along without an account. */
  guests?: ChatGuest[];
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
export type Waiting = { file: File; voice?: number; upload?: string; /** The files picked along with it. */ more?: File[];
  /** Noted when it was handed over to be sent: the sentence about who reads it stood below it. */ said?: boolean };

const signs = ["👍", "❤️", "😂", "🎉"], moreSigns = ["😄", "🙏", "👏", "👀", "✅", "🔥", "😮", "😢", "🤔", "💪", "🚚", "📦", "☕"];
// The longest recording of one voice message, in seconds.
const longest = 300;

const pictures = [["house", "Haus"], ["mountain", "Berg"], ["leaf", "Pflanze"], ["ball", "Ball"]] as const;
const say = (text: string, ...values: string[]) => tr(text).replace(/\{(\d)\}/g, (_, at) => values[Number(at)] ?? "");
function day(value: string) {
  const days = ago(value);
  if (days === 0) return tr("Heute");
  if (days === 1) return tr("Gestern");
  return new Date(value).toLocaleDateString(locale(), { weekday: "short", day: "numeric", month: "long", ...(days > 300 ? { year: "numeric" } : {}) });
}
// What a message says in one line: its words, else what it carries or points at.
const snippet = (message: Carried & { text: string; withdrawn?: boolean }, link?: Card) =>
  message.withdrawn ? tr("Nachricht zurückgenommen") : plain(message.text) || (message.voice ? say("Sprachnachricht {0}", mmss(message.voice)) : message.file?.name ?? (link ? cardTitle(link) : ""));
/** What a read of newer messages brings to what the page holds. */
function merged(old: Room, next: Room): Room {
  const added = next.messages.filter(message => !old.messages.some(row => row.seq === message.seq));
  const changed = new Map(next.changed?.map(message => [message.seq, message]));
  return { ...old, ...next, older: old.older, messages: [...old.messages.map(message => changed.get(message.seq) ?? message), ...added] };
}
const literal = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Puts a file into the sender's own Drive and answers what it is there. `sent`: when its message was written. */
export async function upload(file: File, owner: string, sent: string, step: (progress: string) => void, signal: AbortSignal) {
  // The Drive already has a file of this name: the same one with the time of its message in the name. That name stays
  // the same on every try, so a try after a lost answer goes on with the same upload and makes no second copy. The
  // files of one sending lie milliseconds apart: those decide where the seconds do not.
  const time = new Date(sent), dot = file.name.lastIndexOf("."), at = dot > 0 ? dot : file.name.length;
  type Saved = { id: string; version: number; name: string };
  const run = async ([stamp, ...others]: string[]): Promise<Saved> => {
    const value = stamp ? new File([file], `${file.name.slice(0, at)} ${stamp}${file.name.slice(at)}`, { type: file.type }) : file;
    try {
      return await uploadDrive<Saved>(value, owner, null, undefined,
        (done, total) => step(`${total ? Math.round(done / total * 100) : 100} %`), signal);
    } catch (e) {
      if ((e as { status?: number }).status !== 409 || !others.length) throw e;
      return run(others);
    }
  };
  return run(["", moment(time), `${moment(time)}.${time.getMilliseconds()}`]);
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
};
/** Words being changed in the input: of a message in the chat, or of one that did not go. `bare`: it may have none. */
type Editing = { text: string; bare: boolean; message?: Message; entry?: Sending };
/** A change of a sent message that is on its way (`said` empty) or did not save. */
type Unsaved = { key: string; chat: string; attempt: Editing; said: string };
// What of an entry the app around the page keeps over its restart: its words and references, never a file. An entry that
// had one comes back refused with its words, and goes into the empty input like one whose reference is gone.
const withoutFile = (entry: Sending): Sending => entry.attached
  ? { ...entry, attached: null, gone: true, lost: true, progress: undefined, error: say("Nicht gesendet. Die Datei ist nach dem Neustart nicht mehr da. Bitte erneut anhängen.") }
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
const sending = createOutbox<Sending>(
  async entry => {
    // Only under the sign-in it was written in: after a change nothing goes out by itself.
    if (entry.session !== csrf) throw new Error("");
    if (entry.attached) {
      const stop = new AbortController();
      if (!entry.attached.upload) uploading.set(entry.key, stop);
      try { entry.attached.upload ??= (await upload(entry.attached.file, entry.owner, entry.created, progress => sending.patch(entry.key, { progress }), stop.signal)).id; }
      finally { uploading.delete(entry.key); }
      // Called off just as the file arrived: the message is not sent.
      stop.signal.throwIfAborted();
      // With its place in the Drive: after a reload the file is not put there a second time.
      sending.patch(entry.key, { progress: undefined, attached: entry.attached });
    }
    const sent = await api<{ seq: number; notice?: string }>(`/chats/${entry.chat}/messages`, {
      text: entry.text, reply_to: entry.reply?.id ?? null, ...(entry.reply?.thread ? { in_thread: true } : undefined), key: entry.key, file: entry.attached?.upload ?? null, voice: entry.attached?.voice ?? null,
      // The same for a picked file, where the sentence stood below it when it was handed over.
      ...entry.attached?.said && !entry.attached.voice && { read: true },
      // Only when it is so: a server that does not know the field (after going back) refuses every message with it.
      // `read`: the card was mine, so the sentence under it said who reads it.
      links: entry.links.map(({ kind, id, own }) => ({ kind, id, ...own && { read: true } })), changed: entry.changed || undefined, lumen: entry.ask,
    });
    if (sent.notice) for (const tell of notices) tell(entry.chat, sent.notice);
    return sent.seq;
  },
  async (error, entry) => {
    const gone = (error as { status?: number }).status === 404 ? await unavailable(entry.links) : [];
    return gone.length
      ? { gone: true, error: say("Nicht gesendet. Nicht mehr verfügbar: {0}. Bitte aus der Nachricht entfernen und erneut senden.", new Intl.ListFormat(locale()).format(gone)) }
      : { error: say("Nicht gesendet. {0}", (error as Error).message).trim() };
  },
  {
    // No answer at all, or only the gateway's: whether it arrived is open, and its key makes another try harmless.
    is: error => error instanceof TypeError || (error as Error).name === "TimeoutError" || [502, 504].includes((error as { status?: number }).status ?? 0),
    // The next try: once the device says it is online, else in a few seconds (the server may be what was away).
    wait: () => new Promise<void>(done => {
      const go = () => { if (!navigator.onLine) return; clearInterval(timer); removeEventListener("online", go); done(); };
      const timer = setInterval(go, 5000);
      addEventListener("online", go);
    }),
  },
  device,
);
/** Sends what this person wrote in a page that is gone and that did not leave it, and takes up the device's copy. */
export const resume = (owner: string) => { back(owner); pickedFiles.clean(); void fromDevice(owner); return sending.restore(owner); };
/** The app around the page (Lumen Desktop, the iPhone app) kept words and what had not left over its restart: they come
 *  back before the first chat shows. What had not left goes back into the outbox, refused (its sign-in is a new one):
 *  the person sends it again or discards it. */
export async function fromApp() {
  const kept = await takeFromApp().catch(() => null);
  if (kept) await sending.restore(kept.owner);
}
// "Abmelden": nothing of the account stays on this device, in this page and in every other one that is open.
const stops = new Set<(owner: string) => void>();
function discard(owner: string) {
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
/** What this page has read, per account: a chat opened before shows at once, also without a connection. */
const seen = new Map<string, { chats: Row[] | null; names: Record<string, string>; rooms: Map<string, Room> }>();
const seenBy = (me: string) => seen.get(me) ?? seen.set(me, { chats: null, names: {}, rooms: new Map() }).get(me)!;

const lastSeq = (room: Room) => room.messages.at(-1)?.seq ?? 0;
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
/** The unread messages of chats that are not muted and do not wait, for the count at "Chat & Meet" (`app-navigation`). */
function tally(page: List) {
  if (Array.isArray(page.chats)) dispatchEvent(new CustomEvent("lumen-unread", { detail: page.chats.reduce((sum, chat) => sum + (chat.muted || onHold(chat) ? 0 : chat.unread), 0) }));
}
/** Reads the list while another app is open: that tells the others their messages arrived, and keeps the copy. */
export const receive = (owner: string) => api<List>("/chats").then(page => keep(owner, page, ""));
/** The device's copy into the page, where the page holds nothing yet. */
export async function fromDevice(owner: string) {
  const list = await copies.get(owner, "") as List | undefined;
  if (!list) return;
  const rooms = await Promise.all(list.chats.map(chat => copies.get(owner, chat.id) as Promise<Room | undefined>));
  const kept = seenBy(owner);
  kept.chats ??= list.chats;
  kept.names = { ...list.names, ...kept.names };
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
function Voice({ src, seconds }: { src: string; seconds: number }) {
  const audio = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false), [at, setAt] = useState(0), [gone, missing] = useGone();
  if (gone) return gone;
  return <div className="ch-voice">
    <button type="button" aria-label={playing ? say("Sprachnachricht {0} anhalten", mmss(seconds)) : say("Sprachnachricht {0} anhören", mmss(seconds))}
      onClick={() => { const player = audio.current!; if (player.paused) void player.play().catch(() => setPlaying(false)); else player.pause(); }}>
      {playing ? <Pause size={18} aria-hidden="true" /> : <Play size={18} aria-hidden="true" />}
    </button>
    <span className="ch-wave" aria-hidden="true">{Array.from({ length: 24 }, (_, bar) => <i key={bar} className={bar < at * 24 ? "on" : undefined} />)}</span>
    <small>{mmss(seconds)}</small>
    <audio ref={audio} src={src} preload="none" onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setAt(0)}
      onTimeUpdate={event => setAt(event.currentTarget.currentTime / seconds)} onError={missing} />
  </div>;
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
  return <a className="ch-file" href={src} download={file.name}><FileText size={22} aria-hidden="true" /><span><b>{file.name}</b><small>{[bytes(file.size), lent].filter(Boolean).join(" · ")}</small></span></a>;
}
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

export function Chat({ me, jump, watch, opened }: { me: string; jump?: { id: string; task?: string; meeting?: string }; watch?: (chat: string) => void; opened?: (chat: string) => void }) {
  useLanguage();
  const kept = seenBy(me);
  const [chats, setChats] = useState<Row[] | null>(kept.chats);
  const [names, setNames] = useState<Record<string, string>>(kept.names);
  const [open, setOpen] = useState("");
  const [room, setRoom] = useState<Room | null>(null);
  const [filter, setFilter] = useState<"all" | "groups">("all");
  const [side, setSide] = useState<"" | "add" | "info" | "lumen" | "script" | "read">("");
  // What the reading view shows: one reference of a message of this chat, and who sent it.
  const [thing, setThing] = useState<{ message: string; kind: string; id: string; from: string }>();
  // The transcript read beside the chat: which meeting, and the time of the minutes that opened it. `visit` opens it anew.
  const [script, setScript] = useState<{ meeting: string; at?: number; visit: number }>();
  const opener = useRef<HTMLElement | null>(null);
  /** The picture of a message that is shown large. */
  const [viewed, setViewed] = useState<{ src: string; id: string; name: string; mime: string } | null>(null);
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
  const [asking, setAsking] = useState<{ chat: string; key: string; created: string; question: string }[]>([]);
  // A sentence for Lumen about a chat that may not stand yet: „Warum?“ on the card at the top of the list, „Was hab
  // ich verpasst?“ in a meeting.
  // `fresh`: the sentence is about what is new for her, from the first message she had not read.
  const [toAsk, setToAsk] = useState<{ chat: string; words: string; meeting?: string; bare?: boolean; fresh?: boolean }>();
  // The message the next question in the Lumen panel is about.
  const [aboutIn, setAbout] = useState<{ chat: string; seq: number }>();
  // On the phone a tapped source puts the panel away to show the message; this is the way back to it.
  const [back, setBack] = useState(false);
  const [menu, setMenu] = useState(""), [moreOf, setMoreOf] = useState("");
  // "Neu ab hier": the first message of others she had not read when this chat came up; the line stays there while the
  // chat is open. Only the server's first answer says it (a copy from this device may not hold the new ones yet), and
  // only after it is the chat marked as read.
  const [line, setLine] = useState({ chat: "", from: 0 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [waiting, setWaiting] = useState<Waiting | null>(null);
  const queued = useSyncExternalStore(sending.subscribe, sending.all);
  const [recording, setRecording] = useState<number | null>(null);
  const take = useRef<{ chat: string; stop: AbortController; then: "" | "send" | "keep" | "drop" } | null>(null);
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
  const [arrived, setArrived] = useState<NonNullable<typeof offered.share> & { chat: string }>();
  // "In Chat teilen" without a chat: this thing goes into the one begun next.
  const first = useRef<Card>(undefined);
  const stream = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  // The chat as it was, and where it stood, while one of its threads takes its place. `input`: what stood in the input
  // on the way in, unless she went in to answer.
  const chatWas = useRef<{ room: Room; top: number | "end"; input?: { text: string; pending: Card[]; waiting: Waiting | null; recording: boolean; reply: Message | null } } | null>(null);
  const queue = useRef<ReturnType<typeof refreshQueue> | null>(null);
  // Where the reader is, so that newer or older messages never move what they are reading.
  const place = useRef<"end" | number | { height: number; top: number } | null>("end");
  // Going to another place of the history: reads that started before it count no more, and none starts meanwhile.
  const turn = useRef(0);
  const seeking = useRef(false);
  current.current = open;
  shown.current = room;

  const failed = useCallback((e: unknown) => setError((e as Error).message), []);
  // A read that works again takes back only what a failed read said, never why sending or sharing did not work.
  const unread = useRef("");
  const readFailed = useCallback((e: unknown) => { unread.current = (e as Error).message; failed(e); }, [failed]);
  // A read the page does by itself says nothing while the connection is gone: Lumen says that above the chat.
  const behind = useCallback((e: unknown) => { if (!noAnswer(e) || liveConnected()) readFailed(e); }, [readFailed]);
  const named = useCallback((more: Record<string, string>) => setNames(old => ({ ...old, ...more })), []);
  const nameOf = (id: string) => names[id] ?? tr("Abgeschaltetes Konto");

  const loadList = useCallback(async () => {
    const page = await api<List>("/chats");
    named(page.names); setChats(page.chats); keep(me, page, current.current);
  }, [named]);

  const drawLine = useCallback((chat: Room) => {
    const read = chat.members.find(member => member.id === me)?.read ?? 0;
    const from = chat.messages.find(message => message.seq > read && message.sender !== me && !message.note)?.seq ?? 0;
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
      const next = await api<Room>(address(id, have?.thread, last ? `after=${last}&from=${have!.messages[0].seq}${have!.detached ? `&to=${last}` : ""}` : ""));
      if (current.current !== id || turn.current !== at) return;
      // Removed and added again meanwhile: what the page still holds from before the new joining goes.
      if (have && have.messages[0]?.seq <= (next.members.find(member => member.id === me)?.since ?? 0)) {
        kept.rooms.delete(id); void copies.put(me, id, null); shown.current = null; setRoom(null); queue.current?.request();
        return;
      }
      const element = stream.current;
      if (!have || !have.detached && element && element.scrollHeight - element.scrollTop - element.clientHeight < 80) place.current = "end";
      named(next.names);
      drawLine(last ? merged(have!, next) : next);
      setRoom(old => !last || old?.id !== id ? { ...next, thread: have?.thread } : { ...merged(old, next), detached: old.detached && next.more });
      setError(old => old === unread.current ? "" : old);
      if (next.more && !have?.detached) queue.current?.request();
    } catch (e) {
      if (current.current !== id) return;
      // Removed from the chat: nothing of it stays on the screen.
      if ((e as { status?: number }).status === 404) {
        setOpen(""); setRoom(null); setSide(""); setDialog(""); setEditing(null); setStatus(tr("Du gehörst nicht mehr zu diesem Chat."));
        forget(id);
      } else behind(e);
    }
  }, [named, behind, drawLine]);

  useEffect(() => {
    // A short rest: a message that follows another one at once should not wait a quarter of a second to show.
    const updates = refreshQueue(() => Promise.all([loadList().catch(behind), loadRoom()]).then(() => undefined), 50);
    queue.current = updates;
    updates.request();
    const back = () => { if (document.visibilityState === "visible") updates.request(); };
    document.addEventListener("visibilitychange", back);
    // The event stream says when to read; the slow interval catches an event it may have passed over.
    // While she waits for Lumen here, its progress counts too.
    const stop = liveRefresh(updates.request, 15000, kind => kind.startsWith("chat.") || kind.startsWith("task.") && !!shown.current?.runs?.some(active), true);
    return () => { stop(); updates.dispose(); queue.current = null; document.removeEventListener("visibilitychange", back); };
  }, [loadList, loadRoom, behind]);

  useLayoutEffect(() => {
    const element = stream.current, at = place.current;
    if (!element || !at || room?.id !== open) return;
    element.scrollTop = at === "end" ? element.scrollHeight : typeof at === "number" ? at : element.scrollHeight - at.height + at.top;
    place.current = null;
  }, [room, open, queued, asking]);

  // An open chat on a visible page is read.
  const newest = room?.id === open ? room.messages.at(-1)?.seq ?? 0 : 0;
  const readTo = room?.members.find(member => member.id === me)?.read ?? 0;
  // Changed ones that name this person: one of them may have been named only after reading it.
  const called = room?.id === open ? room.messages.filter(message => message.edited && message.mentions?.includes(me)).map(message => message.seq).join() : "";
  const reading = (due: boolean) => () => {
    if (!due) return;
    const mark = () => {
      if (document.visibilityState !== "visible") return;
      // With the event stream the server says what changed; reading once more here would be the second time.
      void api("/chats/" + open + "/read", { seq: newest }).then(() => { if (!liveConnected()) queue.current?.request(); }, () => undefined);
    };
    mark();
    document.addEventListener("visibilitychange", mark);
    return () => document.removeEventListener("visibilitychange", mark);
  };
  useEffect(reading(line.chat === open && newest > readTo), [open, newest, readTo, line.chat]);
  // Nothing moves then, but reading once more settles that Mitteilung.
  useEffect(reading(!!called), [open, called]);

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
  useEffect(() => { kept.chats = chats; kept.names = names; if (room && !room.detached && !room.thread) kept.rooms.set(room.id, room); }, [chats, names, room]);
  useEffect(() => { if (room && !room.detached && !room.thread) void keepRoom(me, room); }, [room]);
  // The words being written and what goes with them stay on this device until sent or emptied, also over a reload.
  useEffect(() => { if (open) keepOn("draft", me, open, text); }, [open, text]);

  useEffect(() => { keepOn("alone", me, "", Object.keys(alone).length ? alone : null); }, [alone]);
  /** The file or recording that waits in a chat: shown there, and on the device until it is sent or removed. */
  function pick(chat: string, value: Waiting | null) {
    additions.current.delete(chat);
    files.current.set(chat, value);
    pickedFiles.put(me, chat, value);
    if (current.current === chat) setWaiting(value);
  }
  function forget(id: string) {
    if (take.current?.chat === id) stopRecording("drop");
    keepOn("draft", me, id, ""); keepOn("with", me, id, null); keepOn("panel", me, id, ""); pick(id, null); kept.rooms.delete(id); void copies.put(me, id, null);
    sending.drop(entry => entry.chat === id); keepUnsaved(old => old.filter(row => row.chat !== id));
  }
  /** `at`: the message this chat is opened at, wherever it stands. */
  function choose(id: string, at?: string) {
    stopRecording("keep");
    const more = read<{ links?: Card[]; reply?: Message | null; editing?: Editing | null }>("with", me, id);
    setText(read("draft", me, id) ?? ""); setPending(more?.links ?? []); setEditing(more?.editing ?? null); setCaret(0); setShut(-1);
    const known = at ? null : kept.rooms.get(id) ?? null;
    current.current = id; shown.current = known; place.current = "end";
    turn.current++; seeking.current = false;
    setForwarding(null); setSelected(null);
    setOpen(id); setRoom(known); setReply(more?.reply ?? null); setMenu(""); setSide(""); setBack(false); setDialog(""); setError(""); setStatus(""); setMaking(null); setMadeSaid("");
    setLine({ chat: "", from: 0 }); setFinding(false); setHit(""); chatWas.current = null;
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
  /** Shows the stretch around one message, or without one the newest again. */
  async function seek(chat: string, message?: string) {
    const at = ++turn.current, thread = shown.current?.id === chat ? shown.current.thread : undefined;
    seeking.current = true;
    try {
      // A message is named by its id, or by its number in the chat (the address of a notice).
      const next = await api<Room>(address(chat, thread, message ? (/^\d+$/.test(message) ? "at=" : "around=") + message : ""));
      if (current.current !== chat || turn.current !== at) return;
      const stretch = { ...next, detached: next.more, thread };
      named(next.names);
      place.current = message ? null : "end";
      drawLine(stretch);
      shown.current = stretch; setRoom(stretch);
      if (message && !next.messages.some(row => isAt(row, message))) setWanted("");
    } catch (e) {
      if (current.current !== chat || turn.current !== at) return;
      setWanted(""); failed(e);
    } finally {
      // Whatever came of it: from here on the usual reads again.
      if (turn.current === at) { seeking.current = false; queue.current?.request(); }
    }
  }
  async function older() {
    const element = stream.current, first = room?.messages[0]?.seq, at = turn.current;
    if (!room || !first) return;
    try {
      const page = await api<Room>(address(room.id, room.thread, `before=${first}${room.detached ? `&to=${room.messages.at(-1)!.seq}` : ""}`));
      if (current.current !== page.id || turn.current !== at) return;
      if (element) place.current = { height: element.scrollHeight, top: element.scrollTop };
      named(page.names);
      // Asked twice while the page is on its way: nothing comes twice.
      setRoom(old => old?.id === page.id ? { ...old, older: page.older, reactions: page.reactions, links: page.links, marks: page.marks, threads: page.threads,
        messages: [...page.messages.filter(message => !(message.seq >= old.messages[0]?.seq)), ...old.messages] } : old);
    } catch (e) { readFailed(e); }
  }
  /** The next page below a stretch from the middle of the history. */
  async function newer() {
    const have = shown.current;
    if (!have?.messages.length || seeking.current) return;
    const at = ++turn.current;
    try {
      const next = await api<Room>(address(have.id, have.thread, `after=${have.messages.at(-1)!.seq}&from=${have.messages[0].seq}`));
      if (current.current !== have.id || turn.current !== at) return;
      named(next.names);
      setRoom(old => old?.id === have.id ? { ...merged(old, next), detached: next.more } : old);
    } catch (e) { readFailed(e); }
  }
  /** A group's thread takes the place of the chat: the same list and input, filled with it alone. What the page holds of
      it shows at once, the rest is read. `message`: the one it is opened at. */
  function openThread(thread: number, message?: string, answering?: boolean) {
    const have = shown.current, element = stream.current;
    if (!have || have.id !== current.current || have.thread === thread) return;
    // As on the way back: a recording stays in the input, and is sent from where she then stands.
    stopRecording("keep");
    if (!have.thread && element) chatWas.current = { room: have, top: element.scrollHeight - element.scrollTop - element.clientHeight < 80 ? "end" : element.scrollTop,
      input: answering ? undefined : { text, pending, waiting, recording: recording !== null, reply } };
    const next = { ...have, thread, messages: have.messages.filter(row => row.seq === thread || row.thread === thread), older: false, detached: false };
    shown.current = next; place.current = "end"; setRoom(next); setMenu(""); setSelected(null);
    // A quote waiting in the input from elsewhere would take what is written here with it.
    if (reply && (reply.thread ?? reply.seq) !== thread) setReply(null);
    // „Zurück“ of the phone or the browser leads back to the chat.
    if (!history.state?.chThread) history.pushState({ ...history.state, chThread: true }, "");
    void seek(have.id, message);
  }
  function closeThread() {
    const have = shown.current, thread = have?.thread;
    if (!have || !thread) return;
    stopRecording("keep");
    const was = chatWas.current, chat = was?.room.id === have.id ? was.room : null;
    chatWas.current = null; turn.current++; seeking.current = false;
    // What waits in the input still goes where it was meant to: the bar above it says so.
    setReply(left);
    shown.current = chat; place.current = chat ? was!.top : "end"; setRoom(chat); setMenu(""); setSelected(null);
    requestAnimationFrame(() => stream.current?.querySelector<HTMLElement>(`[data-thread="${thread}"]`)?.focus({ preventScroll: true }));
    if (chat) queue.current?.request(); else void seek(have.id);
  }
  const leaveThread = () => { if (history.state?.chThread) history.back(); else closeThread(); };
  useEffect(() => {
    if (!room?.thread) return;
    // A sheet or step on top of the thread keeps the mark: going back from it leaves the thread where it is.
    const back = () => { if (!history.state?.chThread) closeThread(); };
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
    } catch (e) { failed(e); return false; }
    finally { setBusy(false); }
  }
  // A Mitteilung opens its chat; the way back from another app opens it at a message or with a thing to send.
  useEffect(() => {
    if (!jump) return;
    if (jump.id !== current.current) choose(jump.id, jump.task);
    else if (jump.task && side === "lumen" && matchMedia("(max-width: 760px)").matches) { setSide(""); setBack(true); }
    setWanted(jump.task ?? "");
    if (jump.meeting) meet.arrive(jump.id, jump.meeting);
    if (forLumen.chat === jump.id && forLumen.words) {
      setToAsk({ chat: jump.id, words: forLumen.words, meeting: "" });
      forLumen.chat = forLumen.words = undefined;
    }
    if (offered.chat === jump.id && offered.share) {
      setArrived({ chat: jump.id, ...offered.share });
      offered.chat = offered.share = undefined;
    }
    if (offered.chat === jump.id && offered.card) {
      if (jump.id) addThing(offered.card);
      else { first.current = offered.card; void show("chat"); }
      offered.chat = offered.card = undefined;
    }
  }, [jump]);
  // What another app shared stands after what is written and picked in that chat, once both are back from the device.
  // It waits for a change of a message or a recording to end. She reads it and sends it herself.
  useEffect(() => {
    if (!arrived || open !== arrived.chat || looked !== open || editing || recording !== null) return;
    setArrived(undefined);
    if (arrived.text) setText(old => [old, arrived.text].filter(Boolean).join("\n"));
    if (arrived.files.length) pick(open, added(files.current.get(open), arrived.files));
    arrived.done();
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
    else if (room.thread) closeThread();
    else if (!seeking.current) void seek(open, wanted);
  }, [wanted, room]);

  /** Words, a file, references or several of these: they leave the input at once and show in the chat as on their way. */
  function post(id: string, value: string, attached: Waiting | null, things: Card[] = [], ask?: string) {
    // A recording goes on its own and leaves the words being written where they are.
    if (!attached?.voice) keepOn("draft", me, id, "");
    if (current.current === id) {
      if (!attached?.voice) { setText(""); setPending([]); }
      setWaiting(null); setReply(null); place.current = "end";
    }
    setError(""); setMadeSaid("");
    // What she says now stands at the end: the page goes there.
    if (shown.current?.id === id && shown.current.detached) void seek(id);
    const now = Date.now(), entry = () => ({ key: crypto.randomUUID(), chat: id, owner: me, session: csrf });
    sending.add({ ...entry(), created: new Date(now).toISOString(), text: value, reply: answers, links: things, attached: attached && { ...attached, more: undefined, said: true }, ask });
    // Each further file is a message of its own; a later time each keeps their order over a reload. Only in a thread they
    // answer what the first one does: they belong there with it.
    attached?.more?.forEach((file, at) => sending.add({ ...entry(), created: new Date(now + at + 1).toISOString(), text: "", reply: answers?.thread ? answers : null, links: [], attached: { file, said: true } }));
    // Only once the outbox has it.
    if (attached) pick(id, null);
    field.current?.focus();
  }
  function send(event?: FormEvent) {
    event?.preventDefault();
    if (editing) return save();
    if (!open || busy || looked !== open || !text.trim() && !waiting && !pending.length) return;
    // A voice message that waits goes alone: its words and references stay where they are.
    if (waiting?.voice) return post(open, "", waiting);
    if (asksLumen(text) && alone[open] !== false) return void askAlone(open, text, answers?.seq, undefined, true);
    post(open, text, waiting, pending, asked(text, answers?.seq, answers?.thread));
  }
  /** The task her words make if they ask Lumen. */
  const asked = (words: string, quoted?: number, thread?: number | null) => asksLumen(words) ? lumenPrompt(words.trim(), titleOf(head!), open, false, quoted, undefined, undefined, thread) : undefined;
  /** „Nur ich“: nothing goes into the chat. Question and answer show in the panel, to her alone. `composed`: her
      words stood in the chat's input, which they leave and, if nothing was sent, come back to. `meeting`: the meeting
      she asks about. `bare`: the words are not about this chat (her next appointment), so Lumen is told nothing of it. */
  async function askAlone(chat: string, words: string, quoted?: number, since?: number, composed = false, { meeting, bare }: { meeting?: string; bare?: boolean } = {}) {
    const key = crypto.randomUUID(), question = bare ? words : lumenPrompt(words.trim(), titleOf(head!), chat, true, quoted, since, meeting, chat === open ? view?.thread ?? (composed ? answers?.thread ?? undefined : undefined) : undefined);
    const last = privateRuns.at(-1);
    if (composed) { keepOn("draft", me, chat, ""); setText(""); setReply(null); }
    setError(""); setAbout(undefined); setSide("lumen");
    setAsking(old => [...old, { chat, key, question, created: new Date().toISOString() }]);
    try {
      await api(`/chats/${chat}/lumen`, { key, prompt: question, after: last && !active(last) ? last.task : undefined, about: quoted });
      queue.current?.request();
      return true;
    } catch (e) {
      setAsking(old => old.filter(row => row.key !== key));
      // The words come back, unless new ones are there by now.
      if (current.current !== chat) { if (composed && !read("draft", me, chat)) keepOn("draft", me, chat, words); return false; }
      if (composed) setText(old => old || words);
      failed(e);
      return false;
    }
  }
  /** „Übernehmen“ only fills the input: she reads, changes and sends it herself. */
  const adopt = (words: string) => { setText(old => (old.trim() ? old.trimEnd() + "\n\n" + words : words).slice(0, 8000)); field.current?.focus(); };
  function edit(next: Editing) {
    const element = stream.current, ended = !!element && element.scrollHeight - element.scrollTop - element.clientHeight < 80;
    // At once, within the tap: a phone opens its keyboard only then, and nothing moves the cursor later.
    flushSync(() => { setEditing(next); setMenu(""); setError(""); });
    // The bar above the input takes room: whoever was at the end stays there.
    if (ended) element!.scrollTop = element!.scrollHeight;
    const input = field.current; input?.focus(); input?.setSelectionRange(input.value.length, input.value.length);
  }
  // What Lumen wrote, and what others said, is not hers to reword under their name; she can take it back.
  const changeable = (message: Message) => message.sender === me && !message.note && !message.withdrawn && !message.voice && !message.lumen && !message.forwarded;
  const editSent = (message: Message) => edit({ message, text: message.text, bare: !!message.file || linked(message.id).length > 0 });
  const editUnsent = (entry: Sending) => edit({ entry, text: entry.text, bare: !!entry.attached || entry.links.length > 0 });
  function save() {
    if (!editing || !view) return;
    const { entry, message, text: value, bare } = editing, words = value.trim();
    if (!words && !bare) return;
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
    if (!view || recording !== null) return;
    setError("");
    if (files.current.has(open)) pick(open, added(files.current.get(open), found));
    else additions.current.set(open, [...additions.current.get(open) ?? [], ...found]);
    aside();
  }
  async function record() {
    const chat = open, mine = { chat, stop: new AbortController(), then: "" as "" | "send" | "keep" | "drop" };
    take.current = mine; setRecording(0); setError("");
    const name = `${tr("Sprachnachricht")} ${moment()}.wav`;
    let seconds = 0, block = 0;
    try {
      const { blob } = await recordAudio(mine.stop.signal, (_, at, pcm) => {
        seconds = at;
        if (!mine.then && pcm.length) pickedFiles.part(me, chat, name, block++, pcm);
        setRecording(Math.floor(at));
      }, false, 0, longest);
      if (mine.then === "drop" || seconds < 0.5) { pickedFiles.put(me, chat, null); return; }
      const taken = { file: new File([blob], name, { type: "audio/wav" }), voice: Math.max(1, Math.round(seconds)) };
      if (mine.then === "send" && current.current === chat) post(chat, "", taken);
      // Ended by the limit, the browser or a change of chat: it waits there for them to send it.
      else pick(chat, taken);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(tr("Das Mikrofon ist nicht verfügbar. Bitte im Browser erlauben."));
    } finally {
      if (take.current === mine) { take.current = null; setRecording(null); }
    }
  }
  const loadProjects = () => api<{ items: typeof projects }>("/project-collections").then(page => setProjects(page.items.filter(item => !item.archived)), failed);
  async function grant(message: string, link: Link) {
    const names = new Intl.ListFormat(locale()).format(link.blind!.map(nameOf));
    if (await change(`/messages/${message}/access`, { kind: link.kind, id: link.id }))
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
      first.current = undefined;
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
      case "meeting": return tr(message.text ? "Besprechung beendet" : "Besprechung beendet. Die Mitschrift war aus, darum gibt es kein Protokoll.");
      case "guest": return mine ? say("Du hast {0} als Gast dazugeholt", message.text) : say("{0} hat {1} als Gast dazugeholt", actor, message.text);
      case "guest_left": return mine ? say("Du hast den Zugang von {0} beendet", message.text) : say("{0} hat den Zugang von {1} beendet", actor, message.text);
      default: return "";
    }
  }
  const partner = (members: Member[]) => members.find(member => member.id !== me)?.id ?? "";
  const titleOf = (chat: Row | Room) => chat.kind === "group" ? chat.name : nameOf(partner(chat.members));
  const face = (chat: Row | Room, large?: boolean) => <Face group={chat.kind === "group"} icon={chat.icon} person={partner(chat.members)} name={titleOf(chat)} large={large} />;

  const listed = useMemo(() => (chats ?? []).filter(chat => filter === "all" || chat.kind === "group"), [chats, filter]);
  const view = room?.id === open ? room : null;
  const row = chats?.find(chat => chat.id === open);
  const head = view ?? row;
  const group = head?.kind === "group";
  const meet = useMeetings(open, head ? titleOf(head) : "", me, nameOf, () => setSide(""), (chat, began) => {
    if (chat !== current.current) choose(chat);
    setToAsk({ chat, words: tr("Was hab ich in dieser Besprechung verpasst?"), meeting: began });
  }, side === "lumen", meeting => readScript(meeting));
  const members = view?.members ?? [];
  const messages = view?.messages ?? [];
  const inside = view?.thread, joined = members.find(member => member.id === me)?.since ?? 0;
  const threadOf = (thread: number) => view?.threads?.find(row => row.thread === thread);
  // In a thread everything goes there: to what she chose, else to its first message, or (written before she joined, or
  // gone with its account) to the newest one she reads.
  const opening = inside ? messages.find(message => message.seq === inside) ?? threadOf(inside)?.first : undefined;
  const standing = inside ? opening ?? messages.filter(message => message.id && !message.note).at(-1) : undefined;
  // `thread` on what is answered says that the answer goes into that thread; without it, it is a quote in the chat. The
  // draft, the outbox and the send carry it with the message.
  const chosen = reply ?? standing;
  const answers = chosen ? inside ? { ...chosen, thread: inside } : chosen : null;
  // In the chat a thread is one line, at its newest answer on the page.
  const newestIn = new Map<number, number>();
  if (!inside) for (const message of messages) if (message.thread) newestIn.set(message.thread, message.seq);
  const drawn = newestIn.size ? messages.filter(message => !message.thread || newestIn.get(message.thread) === message.seq) : messages;
  // „Neu ab hier“ stands before the first line from that message on, also where the message itself is in a thread.
  const newAt = line.chat === open && messages.some(message => message.seq === line.from) ? drawn.find(message => message.seq >= line.from)?.seq : undefined;
  const guests = view?.guests ?? [];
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
  const outgoing = queued.filter(entry => entry.owner === me);
  const stored = new Set(messages.map(message => message.key));
  // An entry leaves once the chat itself shows its message.
  const shownNow = (entry: Sending) => !!view && entry.chat === open && (stored.has(entry.key) || !!entry.seq && newest >= entry.seq);
  const unsent = view ? outgoing.filter(entry => entry.chat === open && !shownNow(entry)) : [];
  // Behind one that did not go, or that waits for a connection.
  const waits = (at: number) => unsent.slice(0, at).some(row => row.error || row.held);
  useEffect(() => { sending.drop(shownNow); }, [queued, view]);
  // Without the event stream nobody says that something was stored.
  const storedKeys = outgoing.filter(entry => entry.seq).map(entry => entry.key).join();
  useEffect(() => { if (storedKeys && !liveConnected()) queue.current?.request(); }, [storedKeys]);
  // The words under a message that did not go grow at the end: whoever is there stays there.
  const refusedKeys = unsent.filter(entry => entry.error || entry.held).map(entry => entry.key).join();
  useLayoutEffect(() => {
    const element = stream.current;
    if (element && refusedKeys && element.scrollHeight - element.scrollTop - element.clientHeight < 200) element.scrollTop = element.scrollHeight;
  }, [refusedKeys]);
  // A reference that is gone: the message comes back into the empty input, to take it out there.
  useEffect(() => {
    const gone = unsent.find(entry => entry.gone);
    if (!gone || looked !== open || text || pending.length || waiting || reply || editing) return;
    setText(gone.text); setPending(gone.links); pick(open, gone.attached); setReply(gone.reply); setError(gone.error!);
    sending.drop(entry => entry.key === gone.key);
  }, [queued, view?.id, looked]);
  const linked = (id: string | null | undefined, how: Link["how"] = "shared") => view?.links.filter(link => link.message === id && link.how === how) ?? [];
  const pins = view?.pins ?? [];
  const markOf = (id: string | null | undefined) => view?.marks?.find(mark => mark.message === id);
  const ticked = (id: string | null | undefined) => linked(id, "made").some(link => link.kind === "project");
  // The name a further message most likely belongs to: the newest one not ticked off yet.
  const openMark = view?.marks?.filter(mark => !ticked(mark.message)).at(-1)?.label;
  const askAbout = (mark: string) => {
    setFollow({ chat: open, mark, label: say("„{0}“ abhaken", mark), words: doneSentence(mark) });
    void askAlone(open, groupSentence(mark));
  };
  async function unmark(marked: Marked[]) {
    setError("");
    try { for (const mark of marked) await api(`/chats/${mark.chat}/messages/${mark.message}/mark`, undefined, "DELETE"); }
    catch (e) { failed(e); }
    queue.current?.request();
  }
  const pin = (id: string, on: boolean) => void change(`/messages/${id}/pin`, { on });
  // A message as it is by now: it may have been changed or taken back since it was picked.
  const latest = (picked: Message) => messages.find(message => message.id === picked.id) ?? picked;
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
  /** The words of a message with the people they name set off. */
  function spoken(words: string, mentions?: string[]) {
    const called = [...(mentions ?? []).flatMap(id => names[id] ? [names[id]] : []), "Lumen"].sort((a, b) => b.length - a.length);
    const mine = names[me]?.toLocaleLowerCase();
    return words.split(new RegExp(`(?<![\\p{L}\\p{N}_])(@(?:${called.map(literal).join("|")}))(?![\\p{L}\\p{N}_-])`, "giu"))
      .map((part, at) => at % 2 ? <span key={at} className={"ch-mention" + (part.slice(1).toLocaleLowerCase() === mine ? " me" : "")}>{part}</span> : part);
  }
  // On a phone the sheet is a step of its own, so that „Zurück“ closes it and nothing else.
  function openRead(message: Message, card: Card) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setThing({ message: message.id!, kind: card.kind!, id: card.id!, from: nameOf(message.sender) });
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
  /** The transcript of a meeting beside the chat, from a button; closing it gives the focus back to that button. */
  function readScript(meeting: string, at?: number) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setScript({ meeting, at, visit: Date.now() }); setSide("script");
  }
  function closeScript() {
    const to = opener.current;
    opener.current = null; setSide("");
    requestAnimationFrame(() => { if (to?.isConnected) to.focus(); });
  }
  /** The words of the minutes: a time in them opens the transcript at its line. */
  const minuteWords = (words: string, meeting: string | null | undefined, mentions?: string[]) => !meeting ? spoken(words, mentions)
    : parts(words).map((part, at) => typeof part === "string" ? <Fragment key={at}>{spoken(part, mentions)}</Fragment>
      : <button key={at} type="button" className="ch-stamp" aria-label={say("Beleg bei {0} zeigen", part.stamp)} onClick={() => readScript(meeting, part.seconds)}>{part.stamp}</button>);
  // Whether the new message asks Lumen. The bar about that takes room: whoever was at the end stays there.
  const calls = !editing && !waiting?.voice && asksLumen(text);
  useLayoutEffect(() => {
    const element = stream.current;
    if (calls && element && element.scrollHeight - element.scrollTop - element.clientHeight < 140) element.scrollTop = element.scrollHeight;
  }, [calls]);
  // What is in the input: the new message, or the words being changed.
  const value = editing ? editing.text : text;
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
  }
  function closeFind() { setFinding(false); setHit(""); lens.current?.focus(); }

  // Her own runs show after their question, or among the messages by their time; -1 is before the first one.
  const runs = view?.runs ?? [];
  const madeAt = useMade(runs, { unmark, failed, withdraw: id => {
    const sent = messages.find(message => message.id === id);
    return sent ? () => { setWithdrawing(sent); setDialog("withdraw"); } : undefined;
  } });
  // What the others read the question of stands among the messages; what she asks herself, in the Lumen panel.
  const boxes = runs.filter(run => run.message && !run.retried && !settled(run));
  const privateRuns = [
    ...runs.filter(run => !run.message && !run.retried),
    // What she just asked for herself shows at once, before the server has it.
    ...asking.filter(row => row.chat === open && !runs.some(run => run.key === row.key))
      .map((row): Run => ({ task: "", key: row.key, message: null, created: row.created, state: "queued", question: row.question })),
  ];
  const about = aboutIn?.chat === open ? aboutIn.seq : undefined;
  // What her quiet time holds waits, also a message to her: it is not offered here until the quiet time ends.
  const mine = forYou((chats ?? []).filter(chat => !onHold(chat)));
  /** A sentence about a chat on a card of „Was braucht mich?“: the chat opens beside Lumen's answer, with what is new for her. */
  const needs = (chat: Row, words: string) => { choose(chat.id); setToAsk({ chat: chat.id, words, fresh: true }); };
  /** „Was ist passiert?“, at the line „Neu ab hier“ and in the panel: from the first message she had not read, else since yesterday. */
  const happened = () => {
    const from = line.chat === open ? line.from : 0;
    void askAlone(open, from ? tr("Was ist passiert?") : tr("Was ist seit gestern passiert?"), undefined, from || undefined);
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
  const lumenAt = (index: number) => spots.get(index)?.map(run => <LumenRun key={run.key} run={run} newest={run === boxes.at(-1)}
    take={editing ? undefined : adopt} unmark={unmark} changed={() => queue.current?.request()} failed={failed} />);

  return <div className="ch-page" data-open={!!open} data-side={side === "lumen" || side === "read" ? "talk" : !!side} data-meeting={meet.mode}>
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
          const chat = open || chats[0].id;
          if (chat !== open) choose(chat);
          setToAsk({ chat, words: tr("Ich möchte Ruhe: Meine Mitteilungen sollen warten. Frag mich, bis wann und aus welchen Chats trotzdem Nachrichten durchkommen sollen."), bare: true });
        }}>{tr("Ruhe")}</button>}
        <button className="ch-search" aria-haspopup="dialog" onClick={() => openSearch({ app: "chat" })}>{tr("Suchen")}</button>
      </div>
      <QuietNote listed={quietUntil} />
      {/* Asked beside the open chat, else beside the first one. */}
      {!!chats?.length && <NextAppointment ask={next => {
        const chat = open || chats[0].id, { know, again } = nextSentences(next);
        setFollow(again ? { chat, label: tr("Um 9:30 nochmal zeigen"), words: again, bare: true } : null);
        if (chat !== open) choose(chat);
        setToAsk({ chat, words: know, bare: true });
      }} />}
      {filter === "all" && !!mine.length && <section className="ch-foryou" aria-labelledby="ch-foryou">
        <h2 id="ch-foryou">{tr("Was braucht mich?")}</h2>
        <ul>{mine.map(chat => <li key={chat.id}>
          <button type="button" onClick={() => choose(chat.id)}><b>{titleOf(chat)}</b><small>{chat.mentioned ? tr("Du wurdest erwähnt") : tr("Direkt an dich")}</small></button>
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
        {listed.map((chat, at) => {
          const last = chat.last;
          const group = chat.pinned ? at === 0 && tr("Angeheftet") : listed[at - 1]?.pinned && tr("Weitere");
          return <Fragment key={chat.id}>{group && <li className="ch-group">{group}</li>}<li><button aria-current={chat.id === open ? "true" : undefined} onClick={() => choose(chat.id)}>
            {face(chat)}
            <span className="ch-row">
              <span><b>{titleOf(chat)}</b>{last && <small>{stamp(last.created)}</small>}</span>
              <span>
                <small className="ch-preview">
                  {outgoing.some(entry => entry.chat === chat.id && entry.error) ? <span className="ch-unsent">{tr("Nicht gesendet")}</span> : meet.running(chat.id) ? <span className="ch-live">{tr("Besprechung läuft")}</span> : !last ? tr("Noch keine Nachricht") : last.note ? sentence(last, chat.name) : <>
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
        })}
      </ul>
      {chats && !listed.length && <p className="ch-empty">{filter === "groups" ? tr("Noch keine Gruppe.") : tr("Noch keine Chats. Schreib jemandem auf diesem Server mit „Neuer Chat“.")}</p>}
    </nav>

    <section className={"ch-stage" + (dropping ? " drop" : "")} aria-label={head ? titleOf(head) : tr("Chat")}
      onPaste={event => { const found = pasted(event.clipboardData, tr("Bild")); if (found.length) { event.preventDefault(); attach(found); } }}
      onDragStart={() => { ownDrag.current = true; }} onDragEnd={() => { ownDrag.current = false; }}
      onDragOver={event => {
        const types = event.dataTransfer.types;
        // A file is taken also where nothing can be attached right now: else the browser opens it and leaves Lumen.
        if (!ownDrag.current && types.includes("Files") || view && !editing && types.includes("text/lumen")) { event.preventDefault(); setDropping(!!view && !editing); }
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
          <button className="secondary ch-panel" aria-expanded={side === "lumen"} aria-controls="ch-side" aria-label={tr("Lumen öffnen")} title={tr("Lumen öffnen")} onClick={() => setSide(side === "lumen" ? "" : "lumen")}><LumenHalo size={18} active={privateRuns.some(active)} /></button>
        </header> : <header className="ch-head">
          <button className="ch-back" aria-label={tr("Zurück zur Chatliste")} onClick={() => { stopRecording("keep"); setWaiting(null); setPending([]); setEditing(null); setOpen(""); setRoom(null); setSide(""); setError(""); }}><ChevronLeft size={20} aria-hidden="true" /></button>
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
          <button className="secondary ch-panel" aria-expanded={side === "lumen"} aria-controls="ch-side" aria-label={tr("Lumen öffnen")} title={tr("Lumen öffnen")} onClick={() => setSide(side === "lumen" ? "" : "lumen")}><LumenHalo size={18} active={privateRuns.some(active)} /></button>
          <button className="secondary ch-panel ch-wide" aria-expanded={!!side} aria-controls="ch-side" aria-label={side ? tr("Nebenansicht zu") : tr("Aus Lumen")} onClick={() => setSide(side ? "" : "add")}><PanelRight size={18} aria-hidden="true" /><span>{side ? tr("Nebenansicht zu") : tr("Aus Lumen")}</span></button>
        </header>}
        {finding && <ChatFind key={open} chat={open} show={seq => { setHit(seq); if (seq) setWanted(seq); }} close={closeFind} />}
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
        <div className="ch-stream" ref={stream} role="log" aria-label={tr("Nachrichten")} tabIndex={0}>
          {view?.older && <button className="secondary ch-older" onClick={() => void older()}>{tr("Ältere Nachrichten laden")}</button>}
          {view && !messages.length && !unsent.length && !boxes.length && <p className="ch-empty">{tr("Noch keine Nachricht")}</p>}
          {inside && !view!.older && !opening && <p className="ch-note">{tr(inside <= joined ? "Nachricht von vor deinem Beitritt" : "Nachricht nicht mehr da")}</p>}
          {lumenAt(-1)}
          {drawn.map((message, index) => {
            const previous = drawn[index - 1];
            const first = !previous || day(previous.created) !== day(message.created);
            const own = message.sender === me;
            const same = !first && !!previous && !previous.note && !message.note && previous.sender === message.sender && !previous.lumen === !message.lumen && !(previous.thread && !inside);
            const before = <>
              {first && <p className="ch-day">{day(message.created)}</p>}
              {message.seq === newAt && <div className="ch-new"><span role="separator" aria-label={tr("Neu ab hier")}>{tr("Neu ab hier")}</span><button type="button" className="ch-quiet" disabled={privateRuns.some(active)} onClick={happened}>{tr("Was ist passiert?")}</button></div>}
            </>;
            // How many answers a thread has: as the server counts them, else what the page holds.
            const count = (thread: number) => threadOf(thread)?.count ?? messages.filter(row => row.thread === thread && !row.withdrawn).length;
            const answered = (many: number) => many === 1 ? tr("1 Antwort") : say("{0} Antworten", String(many));
            if (!inside && message.thread) {
              const thread = message.thread, root = threadOf(thread)?.first ?? messages.find(row => row.seq === thread), many = count(thread);
              const fresh = line.chat === open && !!line.from ? messages.filter(row => row.thread === thread && row.seq >= line.from && row.sender !== me) : [];
              return <Fragment key={message.seq}>
                {before}
                <button type="button" className="ch-thread" data-thread={thread} title={tr("Faden öffnen")} onClick={() => { openThread(thread); requestAnimationFrame(() => up.current?.focus()); }}>
                  {/* Right below its first message, that needs no repeating. */}
                  {previous?.seq !== thread && <small className="ch-thread-of">↳ {root ? `${author(root)}: ${snippet(root, linked(root.id)[0] ?? root.link)}` : tr(thread <= joined ? "Nachricht von vor deinem Beitritt" : "Nachricht nicht mehr da")}</small>}
                  <span className="ch-thread-last">{author(message)}: {snippet(message, linked(message.id)[0])}</span>
                  <small className="ch-thread-foot">{many > 0 && <b>{answered(many)}</b>}<time dateTime={message.created}>{clock(message.created)}</time>
                    {fresh.some(row => row.mentions?.includes(me)) && <span className="ch-at" role="img" aria-label={tr("Du wurdest erwähnt")}>@</span>}
                    {fresh.length > 0 && <span className="ch-count">{tr("neu")}</span>}</small>
                </button>
                {lumenAt(index)}
              </Fragment>;
            }
            // What answers only the first message of the open thread needs no quote of it.
            const quoted = !!message.reply && !(inside && (!message.quote || message.reply === opening?.id));
            const behalf = !message.lumen ? "" : own ? tr("auf deine Bitte") : say("auf Bitte von {0}", nameOf(message.sender));
            const key = message.id ?? String(message.seq);
            const given = view?.reactions.filter(row => row.message === message.id) ?? [];
            const pinned = pins.some(row => row.id === message.id);
            // What Lumen answers to the note of a meeting are its minutes.
            const minutes = !!message.lumen && message.quote?.note === "meeting";
            const mine = (sign: string) => !!given.find(row => row.sign === sign)?.who.includes(me);
            const react = (sign: string) => { setMenu(""); void change(`/messages/${message.id}/reactions`, { sign, on: !mine(sign) }); };
            const src = `/api/chats/${open}/messages/${message.id}/file`;
            return <Fragment key={message.seq}>
              {before}
              {message.note ? <p className="ch-note">{sentence(message, head.name)}{message.note === "meeting" && message.text && <button type="button" className="ch-quiet" onClick={() => readScript(message.text)}>{tr("Mitschrift lesen")}</button>}</p> :
                <article className={"ch-message" + (own ? " own" : "") + (same ? " same" : "") + (message.lumen ? " lumen" : "") + (selected?.has(key) && !message.withdrawn ? " selected" : "") + (hit && isAt(message, hit) ? " found" : "")} data-message={key} tabIndex={-1} aria-label={`${message.lumen ? "Lumen " + behalf : own ? tr("Du") : nameOf(message.sender)}, ${clock(message.created)}`}>
                  <div className="ch-line">
                    {selected && !message.withdrawn && <label className="ch-select">
                      <input type="checkbox" checked={selected.has(key)} aria-label={say("Nachricht auswählen: {0}", snippet(message, linked(message.id)[0]).slice(0, 60))}
                        onChange={event => setSelected(old => { const next = new Set(old); if (event.target.checked) next.add(key); else next.delete(key); return next; })} />
                    </label>}
                    <div className={"ch-bubble" + (minutes ? " ch-minutes" : "")}>
                      {message.lumen ? <span className="ch-sender ch-by"><LumenHalo size={14} />Lumen<small>{behalf}</small></span>
                        : !own && group && !same && <span className={"ch-sender p" + tint(message.sender)}>{nameOf(message.sender)}</span>}
                      {message.forwarded && <span className="ch-forwarded"><Forward size={12} aria-hidden="true" />{origin(message.forwarded)}</span>}
                      {message.withdrawn && <p className="ch-withdrawn">{tr("Nachricht zurückgenommen")}</p>}
                      {minutes && <h3>{tr("Protokoll der Besprechung")}</h3>}
                      {quoted && !minutes && (message.quote
                        ? <button className={"ch-quote p" + tint(message.quote.sender)} onClick={() => setWanted(message.reply!)}><b>{author(message.quote)}</b><span>{snippet(message.quote, linked(message.reply)[0])}</span></button>
                        : <span className="ch-quote"><span>{tr("Nachricht von vor deinem Beitritt")}</span></span>)}
                      {message.text && <Words text={message.text} mark={words => minutes ? minuteWords(words, message.quote?.meeting, message.mentions) : spoken(words, message.mentions)} />}
                      {message.file && (message.voice ? <Voice src={src} seconds={message.voice} /> : <Attached src={src} file={message.file} show={() => setViewed({ src, id: message.id!, name: message.file!.name, mime: message.file!.mime })} />)}
                      {linked(message.id).map((link, at) => {
                        if (!link.read || link.kind !== "file") return <LinkCard key={at} card={link} at={`/?app=chat&chat=${open}&message=${message.id}`}
                          from={link.read ? nameOf(message.sender) : undefined} onClick={link.read ? () => openRead(message, link) : undefined} />;
                        // A file of Drive its sender lets be read is shown and loaded like an attached one.
                        const file = { name: link.title!, mime: link.mime!, size: link.size! };
                        const path = `/api/chats/${open}/messages/${message.id}/things/file/${link.id}/content`;
                        return <Attached key={link.id} src={path} file={file} from={nameOf(message.sender)} show={() => setViewed({ src: path, id: link.id!, ...file })} />;
                      })}
                      {minutes && <button type="button" className="secondary ch-mytasks" onClick={() => void askAlone(open, tr("Leg meine Aufgaben aus dem Protokoll an."), message.seq)}><LumenHalo size={16} />{tr("Meine Aufgaben anlegen")}</button>}
                      <span className="ch-meta">{pinned && <span role="img" aria-label={tr("angeheftet")} title={tr("angeheftet")}><Pin size={11} aria-hidden="true" /></span>}{message.edited && <span>{tr("bearbeitet")}</span>}<time dateTime={message.created}>{clock(message.created)}</time>{own && !message.withdrawn && <Ticks state={arrival(message, members, names, me)} />}</span>
                    </div>
                    {!message.withdrawn && <button className="ch-more" aria-label={say("Aktionen: {0}", snippet(message, linked(message.id)[0]).slice(0, 60))} aria-expanded={menu === key} onClick={() => setMenu(menu === key ? "" : key)}><MoreHorizontal size={16} aria-hidden="true" /></button>}
                  </div>
                  {given.length > 0 && <div className="ch-reacts">
                    {given.map(row => { const who = row.sign + ": " + row.who.map(quoteName).join(", "); return <button key={row.sign} aria-pressed={mine(row.sign)} aria-label={who} title={who} onClick={() => react(row.sign)}>{row.sign} {row.who.length}</button>; })}
                  </div>}
                  <UnseenList links={linked(message.id)} nameOf={nameOf}>
                    {linked(message.id).map(link => <Fragment key={"rights" + link.id}>
                      {link.blind && <Unseen link={link} who={link.blind.map(nameOf)} several={linked(message.id).length > 1} guests={guests.length > 0} busy={busy} open={() => void grant(key, link)} />}
                      {!link.blind && granted[key + link.id] && <p className="lk-unseen" role="status">{granted[key + link.id]}</p>}
                    </Fragment>)}
                  </UnseenList>
                  <Readable links={linked(message.id).filter(link => link.readable)} several={linked(message.id).length > 1} guests={guests.length > 0} busy={busy}
                    stop={link => void change(`/messages/${message.id}/access`, { kind: link.kind, id: link.id }, "DELETE")} />
                  {linked(message.id).map(link => link.ended && !link.blind && !link.readable && <p className="lk-unseen" role="status" key={"ended" + link.id}>
                    {(linked(message.id).length > 1 ? say("„{0}“", link.title!) + ": " : "") + tr("Freigabe beendet.")}
                  </p>)}
                  {own && message.file && !message.voice && !message.withdrawn && <p className="lk-unseen">
                    <span>{tr("Wer diese Nachricht sieht, kann die Datei öffnen.") + (guests.length ? " " + tr("Gäste sehen angehängte Dateien.") : "")}</span>
                    <button type="button" className="secondary" disabled={busy} onClick={() => { setWithdrawing(message); setDialog("withdraw"); }}>{tr("Nachricht zurücknehmen")}</button>
                  </p>}
                  {(linked(message.id, "made").length > 0 || markOf(message.id) || madeAt(message.seq).length > 0) && <div className="lk-made">
                    {markOf(message.id) && <MarkChip mark={markOf(message.id)!} done={ticked(message.id)} ask={() => askAbout(markOf(message.id)!.label)} />}
                    {linked(message.id, "made").map((link, at) => <MadeChip key={at} card={link} at={`/?app=chat&chat=${open}&message=${message.id}`} />)}
                    <MadeSteps lines={madeAt(message.seq)} />
                  </div>}
                  {!inside && count(message.seq) > 0 && drawn[index + 1]?.thread !== message.seq && <button type="button" className="ch-replies" data-thread={message.seq} title={tr("Faden öffnen")}
                    onClick={() => { openThread(message.seq); requestAnimationFrame(() => up.current?.focus()); }}>{answered(count(message.seq))}</button>}
                  {menu === key && !message.withdrawn && <div className="ch-menu" role="group" aria-label={tr("Aktionen zur Nachricht")}>
                    {[...signs, ...moreOf === key ? moreSigns : []].map(sign => <button key={sign} className="ch-sign" aria-pressed={mine(sign)} aria-label={say("Mit {0} reagieren", sign)} onClick={() => react(sign)}>{sign}</button>)}
                    <button className="ch-sign" aria-label={tr("Mehr Emojis")} aria-expanded={moreOf === key} onClick={() => setMoreOf(moreOf === key ? "" : key)}><Plus size={16} aria-hidden="true" /></button>
                    <button onClick={() => { setMenu(""); void askAlone(open, tr("Mach das."), message.seq); }}><LumenHalo size={16} />{tr("Mach das")}</button>
                    <button className="ch-quiet" onClick={() => answer(message)}>{tr("Antworten")}</button>
                    {!inside && group && <button className="ch-quiet" onClick={() => answerInThread(message)}>{tr("Im Faden antworten")}</button>}
                    <button className="ch-quiet" onClick={() => { setForwarding([message]); setMenu(""); setMadeSaid(""); }}>{tr("Weiterleiten")}</button>
                    <button className="ch-quiet" onClick={() => { setSelected(new Set([key])); setMenu(""); }}>{tr("Nachrichten auswählen")}</button>
                    <button className="ch-quiet" onClick={() => { setMaking(message); setMenu(""); setMadeSaid(""); }}>{tr("Daraus anlegen")}</button>
                    <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); pin(message.id!, !pinned); }}>{pinned ? tr("Lösen") : tr("Anheften")}</button>
                    {markOf(message.id)?.own && <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); void unmark([{ chat: open, message: message.id! }]); }}>{say("Markierung „{0}“ entfernen", markOf(message.id)!.label)}</button>}
                    {changeable(message) && recording === null && <button className="ch-quiet" onClick={() => editSent(message)}>{tr("Ändern")}</button>}
                    {own && message.file && !message.voice && <button className="ch-quiet" disabled={busy} onClick={() => { setMenu(""); void change(`/messages/${message.id}/access`, { kind: "attachment", id: message.id }, message.file!.read ? "DELETE" : "POST"); }}>{message.file.read ? tr("Lumen nicht mehr lesen lassen") : tr("Lumen lesen lassen")}</button>}
                    {own && <button className="ch-quiet" onClick={() => { setWithdrawing(message); setMenu(""); setDialog("withdraw"); }}>{tr("Zurücknehmen")}</button>}
                    {own && message.file && !message.voice && !message.file.read && <small>{tr("Lumen lesen lassen") + ": " + attachedSaid(false)}</small>}
                  </div>}
                </article>}
              {inside === message.seq && <hr className="ch-rule" />}
              {lumenAt(index)}
            </Fragment>;
          })}
          {view?.detached && <button className="secondary ch-older" onClick={() => void newer()}>{tr("Neuere Nachrichten laden")}</button>}
          {!view?.detached && unsent.map((entry, index) => {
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
                  {entry.held && !waits(index) && <span className="ch-held" role="status">{tr("Wartet auf die Verbindung und geht dann von selbst raus.")}</span>}
                  {entry.error && <>
                    <span role="alert">{entry.error}</span>
                    {!entry.lost && <button className="secondary" onClick={() => sending.again(entry.key, { session: csrf, gone: false })}>{tr("Erneut senden")}</button>}
                  </>}
                  {/* A reference that is gone cannot be taken out here: such a one comes back into the empty input. */}
                  {!calling(entry) && !entry.gone && !entry.attached?.voice && recording === null && <button className="ch-quiet" onClick={() => editUnsent(entry)}>{tr("Ändern")}</button>}
                  {!calling(entry) && <button className="ch-quiet" onClick={() => sending.drop(row => row.key === entry.key)}>{tr("Verwerfen")}</button>}
                </div>}
              </article>
              {entry.ask && !entry.error && !entry.held && !waits(index) && <LumenRun run={{ task: "", key: entry.key, message: entry.key, created: entry.created, state: "queued" }} newest />}
            </Fragment>;
          })}
        </div>
        {view?.detached && <button className="secondary ch-latest" onClick={() => void seek(open)}>{tr("Zu den neuesten")}</button>}
        {back && !side && <button type="button" className="secondary ch-backlumen" onClick={() => { setBack(false); setSide("lumen"); }}><LumenHalo size={16} />{tr("Zurück zu Lumen")}</button>}
        <form className="ch-composer" onSubmit={send}>
          {/* Pressing here leaves the cursor in the input (and a phone its keyboard). */}
          {markedId && <ul className="ch-mentions" id="ch-mentions" role="listbox" aria-label={tr("Person erwähnen")} onMouseDown={event => event.preventDefault()}>
            {callable.map((id, at) => <li key={id} id={"ch-mention-" + id} role="option" aria-selected={at === marked} onClick={() => call(id)}>
              {id === "lumen" ? <span className="ch-face" aria-hidden="true"><LumenHalo size={22} /></span> : <Face group={false} person={id} name={nameOf(id)} />}<span>{calledName(id)}</span>
            </li>)}
          </ul>}
          {error && !dialog && <p className="error" role="alert">{error}</p>}
          <p className="ch-status" role="status">{madeSaid}</p>
          {editing && <div className="ch-replybar">
            <span className="ch-quote"><b>{tr("Nachricht ändern")}</b><span>{editing.message ? snippet(latest(editing.message), linked(editing.message.id)[0]) : editing.entry!.text || editing.entry!.attached?.file.name}</span></span>
            <button type="button" aria-label={tr("Ändern abbrechen")} onClick={() => { setEditing(null); field.current?.focus(); }}><X size={18} aria-hidden="true" /></button>
          </div>}
          {!editing && waiting && <WaitingFiles waiting={waiting} busy={busy} change={next => pick(open, next)} />}
          {!editing && waiting && !waiting.voice && <div className="ch-pending"><small role="status">{attachedSaid(guests.length > 0)}</small></div>}
          {!editing && pending.length > 0 && <div className="ch-pending" role="group" aria-label={tr("Wird mitgeschickt")}>
            {pending.map(card => <button type="button" key={card.kind! + card.id} disabled={busy} aria-label={say("{0} entfernen", cardTitle(card))}
              onClick={() => setPending(old => old.filter(row => row !== card))}>
              <AppSign kind={card.kind!} size={18} /><span>{cardLabel(card)}</span><X size={15} aria-hidden="true" />
            </button>)}
            {pending.length >= 10 && <small role="status">{tr("Mehr als zehn Verweise gehen nicht in eine Nachricht.")}</small>}
            {pending.some(card => card.own) && <small role="status">{readersSaid(guests.length > 0, pending)}</small>}
          </div>}
          {!editing && reply && reply.id !== opening?.id && <div className="ch-replybar">
            <span className={"ch-quote p" + tint(reply.sender)}><b>{!inside && reply.thread ? tr("Im Faden") + " · " : ""}{author(reply)}</b><span>{snippet(latest(reply), linked(reply.id)[0])}</span></span>
            <button type="button" aria-label={tr("Antwort verwerfen")} onClick={() => setReply(null)}><X size={18} aria-hidden="true" /></button>
          </div>}
          {calls && <div className="ch-asking">
            <LumenHalo size={18} />
            <span role="status">{tr(alone[open] !== false ? "Nur du siehst die Frage und die Antwort." : "Alle im Chat sehen deine Frage. Lumen sendet erst mit deiner Erlaubnis.")}</span>
            <button type="button" aria-pressed={alone[open] !== false} onClick={() => { setAlone(old => ({ ...old, [open]: old[open] === false })); field.current?.focus(); }}>{tr("Nur ich")}</button>
          </div>}
          {recording !== null ? <div className="ch-input">
            <span className="ch-rec" role="timer">● {say("Aufnahme {0}", mmss(recording))}</span>
            <span className="ch-gap" />
            <button type="button" className="ch-quiet" onClick={() => stopRecording("drop")}>{tr("Verwerfen")}</button>
            <button type="button" className="primary ch-send" aria-label={tr("Sprachnachricht senden")} title={tr("Sprachnachricht senden")} onClick={() => stopRecording("send")}><SendHorizontal size={20} aria-hidden="true" /></button>
          </div> : <div className="ch-input">
            <input ref={picker} type="file" multiple hidden onChange={event => {
              const found = Array.from(event.target.files ?? []);
              event.target.value = "";
              attach(found);
            }} />
            {!editing && <button type="button" className="ch-round quiet" disabled={!view || busy} aria-label={tr("Anhängen: etwas aus Lumen oder vom Gerät")} title={tr("Anhängen: etwas aus Lumen oder vom Gerät")} onClick={() => setSide("add")}><Plus size={22} aria-hidden="true" /></button>}
            <textarea ref={field} rows={1} maxLength={8000} aria-label={tr("Nachricht")} placeholder={inside ? tr("Antworten …") : tr("Nachricht")} value={value}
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
                if (event.key === "Escape") { if (editing) setEditing(null); else setReply(null); }
                // As in other messengers: "up" in the empty input changes the last own message.
                if (event.key === "ArrowUp" && !value && !editing) {
                  const mine = [...drawn].reverse().find(row => (inside || !row.thread) && changeable(row));
                  if (mine) { event.preventDefault(); editSent(mine); }
                }
              }} />
            {/* As usual: without words or a file the microphone, with them the send button. */}
            {editing
              ? <button className="primary ch-send" aria-label={tr(editing.entry?.error ? "Senden" : "Speichern")} title={tr(editing.entry?.error ? "Senden" : "Speichern")} disabled={!view || busy || !value.trim() && !editing.bare}>
                {editing.entry?.error ? <SendHorizontal size={20} aria-hidden="true" /> : <Check size={20} aria-hidden="true" />}
              </button>
              : !text.trim() && !waiting && !pending.length
              ? <button type="button" className="ch-round" disabled={!view || busy || looked !== open} aria-label={tr("Sprachnachricht aufnehmen")} title={tr("Sprachnachricht aufnehmen")} onClick={() => void record()}><Mic size={20} aria-hidden="true" /></button>
              : <button className="primary ch-send" aria-label={tr("Senden")} title={tr("Senden")} disabled={!view || busy || looked !== open}><SendHorizontal size={20} aria-hidden="true" /></button>}
          </div>}
          {!editing && looked !== open && <div className="ch-loading" role="status" aria-busy="true">{tr("Wird geladen …")}</div>}
        </form>
      </>}
    </section>

    {side === "lumen" && view && <LumenPanel key={open} me={me} chat={open} context={about ? tr("Zu dieser Nachricht") : inside ? tr("Zu diesem Faden") : say("Zu {0}", titleOf(view))}
      drop={about ? () => setAbout(undefined) : undefined} runs={privateRuns}
      say={words => askAlone(open, words, about)} unmark={unmark}
      follow={follow?.chat === open && (!follow.mark || view.marks?.some(mark => mark.label === follow.mark && !ticked(mark.message)))
        ? { label: follow.label, go: () => void askAlone(open, follow.words, undefined, undefined, false, follow) } : undefined}
      happened={happened}
      take={editing ? undefined : words => { aside(); adopt(words); }} close={() => setSide("")} changed={() => queue.current?.request()} failed={failed} />}
    {side === "script" && view && script && <ChatScript key={script.visit} meeting={script.meeting} at={script.at} close={closeScript} />}
    {side === "read" && view && thing && <ChatRead key={thing.message + thing.id} from={thing.from} close={closeRead}
      path={`/chats/${open}/messages/${thing.message}/things/${thing.kind}/${thing.id}`}
      version={JSON.stringify(linked(thing.message).find(link => link.id === thing.id) ?? null)} />}
    {side && side !== "lumen" && side !== "script" && side !== "read" && view && <aside className="ch-side" id="ch-side" aria-label={tr("Nebenansicht")}>
      <div className="ch-sidehead">
        <button className="ch-tab" aria-pressed={side === "add"} onClick={() => setSide("add")}>{tr("Aus Lumen")}</button>
        <button className="ch-tab" aria-pressed={side === "info"} onClick={() => setSide("info")}>{group ? tr("Gruppeninfo") : tr("Info")}</button>
        <button className="ch-close" aria-label={tr("Nebenansicht schließen")} onClick={() => setSide("")}><X size={18} aria-hidden="true" /></button>
      </div>
      {side === "add" ? <div className="ch-sidebody">
        {/* A change keeps what the message carries; whatever were picked now would only turn up with the next one. */}
        {editing ? <small>{tr("Beim Ändern einer Nachricht lässt sich nichts anhängen.")}</small> : <>
          <small>{tr(matchMedia("(pointer: coarse)").matches ? "Tippe +. Es bleibt in seiner App."
            : "Zieh etwas in den Chat oder drücke +. Es bleibt in seiner App.")}</small>
          <button className="secondary" disabled={busy || recording !== null} onClick={() => picker.current?.click()}>{tr("Datei oder Bild vom Gerät")}</button>
          <FromLumen add={addThing} />
        </>}
      </div> : <div className="ch-sidebody">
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
        <button className="secondary" disabled={busy} onClick={() => void change("/mute", { muted: !view.muted })}>{view.muted ? tr("Stummschaltung aufheben") : tr("Stumm schalten")}</button>
        <small>{!view.muted ? tr("Jede neue Nachricht meldet sich. Wie und wann, stellst du bei den Mitteilungen ein.") : group ? tr("Stumm: Mitteilung nur, wenn dich jemand mit @ erwähnt.") : tr("Stumm: keine Mitteilungen aus diesem Chat.")}</small>
        {watch && <>
          <button className="secondary" disabled={busy} onClick={() => watch(view.id)}>{tr("Lumen achtet hier auf Nachrichten")}</button>
          <small>{tr("Du richtest eine Routine ein: Lumen liest, wenn andere hier schreiben, und handelt mit deinen Rechten. Senden und Ändern brauchen dein Erlauben.")}</small>
        </>}
        <SharedList key={view.id} chat={view.id} nameOf={nameOf} named={named}
          version={JSON.stringify([view.links, view.messages.filter(message => message.file || message.withdrawn).map(message => [message.seq, message.withdrawn])])}
          jump={message => { if (matchMedia("(max-width: 760px)").matches) setSide(""); setWanted(message); }} />
        {group && <>
        <h3>{say("{0} Personen", String(members.length))}</h3>
        <ul className="ch-members">
          {members.map(member => <li key={member.id}>
            <Face group={false} person={member.id} name={nameOf(member.id)} />
            <span>{nameOf(member.id)}{member.id === me && ` (${tr("du")})`}{member.admin && <small>{tr("verwaltet")}</small>}</span>
            {view.admin && member.id !== me && <span className="ch-manage">
              {!member.admin && <button className="secondary" disabled={busy} aria-label={say("{0} verwalten lassen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}/admin`, {})}>{tr("Mitverwalten")}</button>}
              <button className="secondary" disabled={busy} aria-label={say("{0} entfernen", nameOf(member.id))} onClick={() => void change(`/members/${member.id}`, undefined, "DELETE")}>{tr("Entfernen")}</button>
            </span>}
          </li>)}
        </ul>
        {view.admin && <button className="secondary" onClick={() => void show("add")}>{tr("Person dazu")}</button>}
        <small>{tr("Wer verwaltet: Name, Bild, Projekt, Personen dazu und raus, weitere Verwalter. Alle: schreiben, reagieren, stumm schalten und gehen. Wer neu dazukommt, liest ab seinem Beitritt.")}</small>
        <h3>{tr("Gäste")}</h3>
        {!guests.length && <small>{tr("Niemand ohne Konto liest hier mit.")}</small>}
        <ul className="ch-members">
          {guests.map(guest => <li key={guest.id}>
            <Face group={false} person={guest.id} name={guest.name} />
            <span>{guest.name}<small>{tr("Gast, ohne Konto")}</small></span>
            <span className="ch-manage">
              <button className="secondary" aria-haspopup="dialog" aria-label={say("So sieht {0} es", guest.name)} onClick={() => { setGuestSeen(guest); setDialog("sees"); }}>{tr("Ansehen")}</button>
              {guest.key && <button className="secondary" aria-label={say("Link für {0} kopieren", guest.name)} onClick={() => void navigator.clipboard.writeText(guestLink(guest.key!)).then(() => setStatus(tr("Link kopiert.")), () => setStatus(say("Kopieren ging nicht. Der Link: {0}", guestLink(guest.key!))))}>{tr("Link kopieren")}</button>}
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

    {making && view && <MakeDialog chat={view.id} path={`/chats/${view.id}/messages/${making.id}/made`} message={making.id!} text={making.text} links={linked(making.id)}
      project={view.project} close={() => setMaking(null)}
      done={said => { setMaking(null); setMadeSaid(said); queue.current?.request(); }} />}
    {forwarding && view && <ForwardDialog from={view.id} messages={forwarding.map(message => message.id!)}
      links={forwarding.flatMap(message => linked(message.id))} files={forwarding.some(message => !!message.file && !message.voice)} what={forwarding.length === 1 ? snippet(latest(forwarding[0]), linked(forwarding[0].id)[0]) : say("{0} Nachrichten", String(forwarding.length))}
      chats={(chats ?? []).map(chat => ({ id: chat.id, title: titleOf(chat), group: chat.kind === "group", icon: chat.icon, person: partner(chat.members), guests: chat.guests }))}
      close={() => setForwarding(null)}
      done={target => { choose(target.id); setMadeSaid(say("Weitergeleitet an „{0}“.", target.title)); queue.current?.request(); }} />}
    {dialog === "chat" && <Modal title={tr("Neuer Chat")} close={() => { first.current = undefined; setDialog(""); }}>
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
      <p className="muted">{tr("Wer neu dazukommt, liest ab seinem Beitritt.")}</p>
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
    {/* The viewer of Photos, which reads no more of a picture than this. */}
    {viewed && <PhotoLightbox photo={{ ...viewed, ready: true } as Partial<Photo> as Photo} list={[]} source={() => viewed.src + "?preview=1"} select={() => undefined}
      close={() => setViewed(null)} label={tr("Bildansicht")} closeLabel={tr("Schließen")} loading={false} hasMore={false} more={() => undefined}
      actions={<a className="button" href={viewed.src} download={viewed.name}><Download size={16} aria-hidden="true" />{tr("Speichern")}</a>} />}
    {meet.room}
  </div>;
}
