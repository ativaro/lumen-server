import { accountFetch } from "./account-request.ts";
// The meeting itself: entrance, tiles, shared screen, people and controls. It brings LiveKit's library along and is
// loaded only when somebody opens a meeting. A guest and a member see the same, minus what needs an account.
import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { DefaultReconnectPolicy, DisconnectReason, Room, RoomEvent, Track, type Participant } from "livekit-client";
import { Captions, CaptionsOff, ChevronLeft, CircleDot, Hand, Link2, MessageSquare, Mic, MicOff, MonitorUp, PhoneOff, PictureInPicture2, Pin, Settings2, Signal, SmilePlus, Square, Users, Video, VideoOff, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { LumenHalo } from "./lumen-halo";
import { Modal } from "./chat-make";
import { media, stop, useDevices } from "./meeting-devices";
import { Menu, type MenuTarget } from "./menu";
import { floatingWindow, openSmall } from "./meeting-float";
import { record, recordingKind } from "./meeting-record";
import { seats } from "./meeting-seats";
import { listen } from "./meeting-speech";
import { dropMeetingStep, holdClose, holdMeeting, holdScreen, mediaKeys } from "./meeting-keys";
import { deliver, keeper, type Post } from "./meeting-upload";
import { hintTime, holdToTalk, watchLevel } from "./meeting-voice";
import { MISSING, signs } from "./chat-script";
import { inTurn } from "./refresh-queue";
import "./meeting.css";

type Props = {
  title: string;
  /** For a guest without an account, who gives their name, or has one from the chat that let them in. */
  invite?: { heading: string; detail: string; name?: string };
  enter: (name: string) => Promise<{ url: string; token: string; meeting: string; ticket: string; script: boolean; ports?: [number, number] | null; id?: string; host?: boolean }>;
  /** Whether the transcript runs, as the entrance knows it. */
  scripted?: boolean;
  /** `false` where this server cannot write what is said: no switch for the transcript is offered beside the sentence. */
  hears?: boolean;
  /** Whether somebody records, as the entrance knows it. */
  recorded?: boolean;
  /** Asks again what the entrance knows, while somebody waits there. */
  look?: () => void;
  back?: () => void;
  talk?: boolean;
  setTalk?: (talk: boolean) => void;
  /** „Was hab ich verpasst?“, while the transcript runs: a member asks Lumen beside the meeting, seen by nobody else. */
  missed?: () => void;
  /** The current guest link, for members. */
  link?: string;
  /** Whether that link is for every time of a repeating meeting. */
  repeats?: boolean;
  changed?: () => void;
  /** „Anrufen“ and „Annehmen“ lead into the room without the entrance: the microphone on, the camera off. */
  now?: boolean;
  /** An unscheduled one-to-one call, including when rejoining through the entrance. */
  pair?: boolean;
  /** This entrance is her own call: leaving while nobody else came ends it for the one who is rung. */
  calling?: boolean;
  /** Of her own call to one person, until somebody is with her: how it stands. */
  call?: { name: string | null; answered: boolean | null; until: number };
  /** Ends her call that nobody took. */
  hungUp?: (meeting: string) => void;
};

// What was said and is not written yet outlives the meeting view, in the memory of this page: sentences on their way
// (one at a time, as the server takes them of one speaker) and those the server has taken and not written yet.
const sending = inTurn(), unsent = new Set<Post>(), kept = keeper(sending);
let hush: (() => void) | undefined;
// A page that closes takes with it what was not written: the transcript says that something is missing there. What
// the server still has waiting, it ignores.
addEventListener("pagehide", event => {
  if (event.persisted) return;
  hush?.();
  const [next] = unsent, [first] = kept.held;
  void next?.("lost").catch(() => undefined);
  void first?.[0]("lost", first[1]).catch(() => undefined);
});

const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const initial = (name: string) => [...name.trim()][0]?.toLocaleUpperCase() ?? "?";
const tint = (id: string) => 1 + [...id].reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4;
/** The room's own word, set by the server alone. */
const running = (metadata: string) => { try { return JSON.parse(metadata).script === true; } catch { return false; } };
// Leave room for a 30 s network change plus LiveKit's two connection timeouts (WebSocket and peer).
const handover = 30_000, giveUp = handover + 15_000 + 15_000;
const weak = (person: Participant) => ["poor", "lost"].includes(person.connectionQuality);
const isGuest = (person: Participant) => person.identity.startsWith("guest:");
const mmss = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
// Clicked with the mouse or a finger, a button keeps no focus, so the space bar talks again. By keyboard it stays.
const letGo = (event: React.MouseEvent) => { if (event.detail) (event.target as Element).closest("button")?.blur(); };

/** Why sound and picture do not come through, and what to do: `answered` says whether the service answered at all,
 *  and then it is the way of its two ports. */
function unreachable(answered: boolean, ports?: [number, number] | null) {
  const [tcp, udp] = ports ?? [];
  return !answered ? tr("Die Verbindung zur Besprechung klappt nicht. Bitte versuche es noch einmal.")
    : tcp ? say("Ton und Bild kommen nicht durch: Wer Lumen betreibt, muss im Router oder in der Firewall den Anschluss (Port) {0} für „TCP“ und {1} für „UDP“ freigeben.", String(tcp)).replace("{1}", String(udp))
    : tr("Ton und Bild kommen nicht durch: Wer Lumen betreibt, muss im Router oder in der Firewall die Anschlüsse (Ports) des Besprechungsdienstes freigeben.");
}

/** „Ton und Bild prüfen“: into a room of its own and out again, without microphone or camera. The library says it is in
 *  only once the way for sound and picture stands (`waitForPCInitialConnection`). Empty: they come through. */
export async function reach(access: { url: string; token: string; ports?: [number, number] | null }) {
  const room = new Room();
  let answered = false;
  room.on(RoomEvent.SignalConnected, () => { answered = true; });
  try { await room.connect(access.url, access.token); return ""; }
  // „Try again“ helps nobody here: whoever presses this runs Lumen.
  catch { return answered ? unreachable(true, access.ports) : tr("Der Besprechungsdienst antwortet nicht: Wer Lumen betreibt, muss prüfen, ob er läuft und ob ein vorgeschalteter Proxy „WebSocket“-Verbindungen durchlässt."); }
  finally { void room.disconnect(); }
}

function Face({ person, name, small }: { person: string; name: string; small?: boolean }) {
  return <span className={`mt-face p${tint(person)}${small ? " small" : ""}`} aria-hidden="true">{initial(name)}</span>;
}

/** A raised hand travels as a small data message of the room, topic "hand". */
const signal = (room: Room, up: boolean, to?: string[]) =>
  room.localParticipant.publishData(new TextEncoder().encode(JSON.stringify({ up })), { reliable: true, topic: "hand", destinationIdentities: to });

/** A picture or a sound of the room in its element, for as long as it is shown. */
function Played({ track, sound, mirrored }: { track: Track; sound?: boolean; mirrored?: boolean }) {
  const element = useRef<HTMLVideoElement>(null);
  useEffect(() => { const player = element.current!; track.attach(player); return () => { track.detach(player); }; }, [track]);
  return sound ? <audio ref={element} autoPlay /> : <video ref={element} autoPlay playsInline muted data-mirrored={mirrored || undefined} />;
}

/** One without a place keeps its tile, unseen: only of a picture whose element it knows does LiveKit see that nobody
 *  looks, and stops sending it. */
function Tile({ person, mine, screen, big, main, pinned, pin, hand, sign, blind, unseen }: { person: Participant; mine: boolean; screen?: boolean; big?: boolean; hand?: boolean; sign?: string;
  /** Sound only: the picture is not shown, so LiveKit does not send it. */ blind?: boolean; unseen?: boolean;
  /** Takes the room beside the others: a shared screen, or whoever is held large. */ main?: boolean; pinned?: boolean; pin?: () => void }) {
  const publication = person.getTrackPublication(screen ? Track.Source.ScreenShare : Track.Source.Camera);
  // One's own screen is not shown back: it would show itself again and again.
  const track = publication && !publication.isMuted && !(screen && mine) ? publication.track : undefined;
  const name = mine ? tr("Du") : person.name || tr("Gast");
  const label = screen ? mine ? tr("Du teilst deinen Bildschirm") : say("Bildschirm von {0}", name) : isGuest(person) && !mine ? `${name} · ${tr("Gast")}` : name;
  return <div className={"mt-tile" + (screen ? " screen" : "") + (big ? " big" : "") + (main ? " main" : "") + (!screen && person.isSpeaking ? " talking" : "") + (hand ? " hand" : "") + (blind ? " blind" : "")} hidden={unseen}>
    {track && <Played track={track} mirrored={mine && !screen} />}
    {(!track || blind) && (screen ? <MonitorUp size={48} aria-hidden="true" /> : <Face person={person.identity} name={person.name || "?"} />)}
    {pin && <button type="button" className="mt-pin" aria-label={mine ? tr("Mein Bild groß halten") : say("{0} groß halten", name)} aria-pressed={!!pinned} onClick={pin} />}
    <span className="mt-tag">{pinned && <Pin size={14} aria-hidden="true" />}{hand && <Hand size={14} aria-hidden="true" />}{hand ? `${label} · ${tr("Hand gehoben")}` : label}</span>
    {sign && <span className="mt-sign" role="img" aria-label={`${name}: ${sign}`}>{sign}</span>}
    {!screen && <span className="mt-marks">
      {!mine && weak(person) && <span className="mt-weak" role="img" aria-label={tr("Schwache Verbindung")} title={tr("Schwache Verbindung")}><Signal size={16} aria-hidden="true" /></span>}
      {!person.isMicrophoneEnabled && <span className="mt-off-mark" role="img" aria-label={tr("Mikrofon aus")} title={tr("Mikrofon aus")}><MicOff size={16} aria-hidden="true" /></span>}
    </span>}
  </div>;
}

function Toggle({ on, label, click, children, pressed }: { on?: boolean; label: string; click: () => void; children: React.ReactNode; pressed?: boolean }) {
  return <button type="button" className={"mt-round" + (on === false ? " off" : "")} aria-label={label} title={label} aria-pressed={pressed} onClick={click}>{children}</button>;
}

export function MeetingRoom({ title, invite, enter, back, talk, setTalk, link, repeats, changed, scripted, hears, recorded, look, missed, now, pair, calling, call, hungUp }: Props) {
  const room = useRef<Room | null>(null);
  const alive = useRef(true);
  // Her call, while nobody else came into it: leaving ends it, so it rings no longer.
  const ringing = useRef<string>(undefined);
  const hangUp = () => {
    const meeting = ringing.current;
    ringing.current = undefined;
    if (meeting) hungUp?.(meeting);
    return !!meeting;
  };
  const entry = useRef<{ id?: string; host?: boolean; meeting?: string; ticket?: string }>({});
  const [script, setScript] = useState(false);
  // Chosen at the entrance: the transcript is switched on once she is inside.
  const [toWrite, setToWrite] = useState(false);
  // How one's own recording stands; `halt` ends it, and it ends by itself when the room is left.
  const [taping, setTaping] = useState<"" | "asked" | "on">(""), halt = useRef<() => void>(undefined);
  // Recordings of hers that are over and not in the chat yet, and what is said of the last one that got further.
  const [saving, setSaving] = useState(0), [filed, setFiled] = useState("");
  // Whether she left the room herself or was put out; else a room that is gone may come back (the server starts anew).
  const left = useRef(false);
  const [caption, setCaption] = useState<{ from: string; words: string; late: number }>();
  const speaker = useRef("");
  const hands = useRef(new Set<string>());
  // A sign somebody gave: one per person, gone after a few seconds, kept nowhere. Many at once are drawn together.
  const given = useRef(new Map<string, { sign: string; until: number }>()), drawing = useRef<ReturnType<typeof setTimeout>>(undefined);
  const [picking, setPicking] = useState<MenuTarget>();
  const since = useRef(0);
  const ended = useRef(false);
  const preview = useRef<HTMLVideoElement>(null);
  const [phase, setPhase] = useState<"before" | "joining" | "in" | "after">(now ? "joining" : "before");
  const [reason, setReason] = useState<DisconnectReason>();
  /** „Für alle beenden“ closed only the room: the time of a repeating meeting is still to come. */
  const [stays, setStays] = useState(false);
  const [mic, setMic] = useState(true), [cam, setCam] = useState(!now);
  const [blocked, setBlocked] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const { fields, status: deviceStatus, resume, error: deviceError, failed, list, device, switching, micId, camId } = useDevices(room, phase === "in");
  const [name, setName] = useState(invite?.name ?? "");
  const [people, setPeople] = useState(false);
  // Whether everyone was asked for where not everyone fits, and who has a picture meanwhile.
  const [all, setAll] = useState(false), seated = useRef<string[]>([]);
  // The meeting in a small window over everything else, and the video that stands for it where only a video can float.
  const [mini, setMini] = useState<Window>(), floating = useRef<HTMLDivElement>(null), floated = useRef<Track>(undefined);
  const [reconnecting, setReconnecting] = useState(false);
  const [missing, setMissing] = useState<string>();
  const timedOut = useRef(false);
  const connected = phase === "in" ? room.current : null;
  const interrupted = reconnecting || connected?.localParticipant.connectionQuality === "lost";
  const others = connected ? [...connected.remoteParticipants.values()] : [];
  const away = others.filter(person => person.connectionQuality === "lost").map(person => person.name || tr("Gast")).join(", ")
    || (pair && !others.length ? missing : undefined);
  // The clock runs only for the other person of a call of two: her own outage the SDK retries and gives up itself,
  // and a participant going away never closes a group meeting or a room in which someone else is still present.
  const waiting = !interrupted && !!(pair && away && others.every(person => person.connectionQuality === "lost"));
  // Asked for on a weak line: the pictures of the others are off.
  const [soundOnly, setSoundOnly] = useState(false);
  // Who is held large, and whether one's own picture is put away: only on this page.
  const [pinned, setPinned] = useState<string>(), [noSelf, setNoSelf] = useState(false);
  const [error, setError] = useState(""), [said, setSaid] = useState("");
  const [, redraw] = useReducer((count: number) => count + 1, 0);
  const before = phase === "before" || phase === "joining";
  const give = (identity: string, sign: string) => {
    given.current.set(identity, { sign, until: Date.now() + 4000 });
    drawing.current ??= setTimeout(() => { drawing.current = undefined; redraw(); }, 100);
  };
  const signOf = (person: Participant) => { const got = given.current.get(person.identity); return got && got.until > Date.now() ? got.sign : undefined; };

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; left.current = true; hangUp(); void room.current?.disconnect(); room.current = null; };
  }, []);
  // Once, also where React mounts twice.
  const started = useRef(false);
  useEffect(() => { if (now && !started.current) { started.current = true; void join(); } }, []);
  // The entrance asks for the microphone once, to say in time that the browser blocks it.
  useEffect(() => {
    if (before) void media({ audio: true }).then(stream => { stop(stream); setBlocked(false); list(); }, () => setBlocked(true));
  }, [before]);
  useEffect(() => {
    if (!before || !cam) return;
    let stream: MediaStream | undefined, gone = false;
    void media({ video: device("videoinput") ?? true }).then(found => {
      if (gone) return stop(found);
      stream = found;
      if (preview.current) preview.current.srcObject = found;
      list();
    }, () => { if (!gone) setCam(false); });
    return () => { gone = true; stop(stream); };
  }, [before, cam, camId]);
  useEffect(() => {
    if (!connected) return;
    const until = Date.now() + giveUp;
    const timer = setInterval(() => {
      if (!waiting || Date.now() < until || room.current !== connected) return redraw();
      clearInterval(timer);
      timedOut.current = true;
      void connected.disconnect();
    }, 1000);
    return () => clearInterval(timer);
  }, [connected, waiting]);
  useEffect(() => {
    if (!before || !look) return;
    const timer = setInterval(() => { if (!document.hidden) look(); }, 5000);
    return () => clearInterval(timer);
  }, [before]);

  // While the transcript runs, what she says goes to her server sentence by sentence; muted, nothing does.
  const own = connected?.localParticipant;
  const heard = own?.isMicrophoneEnabled ? own.getTrackPublication(Track.Source.Microphone)?.track?.mediaStreamTrack : undefined;
  useEffect(() => {
    if (!script || !heard) return;
    return hush = listen(heard, (wav, age) => {
      const { meeting, ticket } = entry.current, began = Math.round(Date.now() - age);
      let away = 0;
      const post: Post = async (kind, receipt) => {
        // Joined again after a restart, she hands in under her ticket of now; what was taken keeps its own.
        const now = !receipt && entry.current.meeting === meeting ? entry.current.ticket! : ticket!;
        const answer = await accountFetch(`/api/meetings/${meeting}/speech?age_ms=${Math.round(Date.now() - began)}&began=${began}${receipt ? `&receipt=${receipt}` : ""}${kind === "sound" ? "" : `&${kind}=true`}`,
          { method: "POST", headers: { "Content-Type": "audio/wav", "X-Lumen-Speak": now }, body: kind === "sound" ? wav : undefined, keepalive: kind === "lost", signal: AbortSignal.timeout(100_000) });
        // „Not in the room“ while it is not back yet after a restart means later.
        return answer.status === 404 && !left.current && ++away < 20 ? new Response(null, { status: 503 }) : answer;
      };
      unsent.add(post);
      void sending(() => deliver(post).then(receipt => { if (receipt) kept.keep(post, receipt); }).finally(() => unsent.delete(post)));
    });
  }, [script, heard]);
  // The server takes nothing of one who has gone: what was just said is answered before she leaves.
  const saidAll = () => { hush?.(); return Promise.race([sending(), new Promise(done => setTimeout(done, 8000))]); };

  const unavailable = () => setError(tr("Mikrofon oder Kamera sind nicht verfügbar. Bitte im Browser erlauben."));
  // One switch after the other: a tap of the space bar ends muted.
  const microphone = (on: boolean) => { resume.current.delete("audioinput"); setError(""); void switching(async () => { await room.current?.localParticipant.setMicrophoneEnabled(on, device("audioinput")).then(redraw, unavailable); }); };
  // Whether the microphone as chosen at the entrance is there: while it is being published she is not muted yet.
  const [opened, setOpened] = useState(false);
  useEffect(() => {
    if (phase !== "in" || !opened) return;
    return holdToTalk(window, () => !room.current?.localParticipant.isMicrophoneEnabled, microphone);
  }, [phase, opened]);
  // While she is in: the screen stays on, the keys of the browser (and of some headsets) mute and hang up, and
  // „Zurück“ asks before it hangs up.
  useEffect(() => {
    if (phase !== "in") return;
    const hangup = () => void saidAll().then(() => room.current?.disconnect());
    const release = holdScreen(), unhold = holdMeeting(hangup);
    const unwire = mediaKeys({ togglemicrophone: () => microphone(!room.current?.localParticipant.isMicrophoneEnabled), hangup });
    return () => { release(); unhold(); unwire(); };
  }, [phase]);
  useEffect(() => { if ((phase === "before" || phase === "after") && back) return holdClose(back); }, [phase]);

  useEffect(() => {
    if (!mini) return;
    const unbind = holdToTalk(mini, () => !room.current?.localParticipant.isMicrophoneEnabled, microphone);
    return () => { unbind(); mini.close(); };
  }, [mini]);
  useEffect(() => { if (phase !== "in") setMini(undefined); }, [phase]);

  // Muted and speaking: said for as long as it goes on. A copy of the muted microphone is listened to; joined muted,
  // there is none yet, and the page opens one of its own.
  const [hushed, setHushed] = useState(false), [flat, setFlat] = useState(false);
  useEffect(() => {
    if (!heard) return;
    const stop = watchLevel(heard, { silent: setFlat });
    return () => { stop(); setFlat(false); };
  }, [heard]);
  const silent = phase === "in" && opened && !!room.current && !room.current.localParticipant.isMicrophoneEnabled;
  const quiet = silent ? room.current!.localParticipant.getTrackPublication(Track.Source.Microphone)?.track?.mediaStreamTrack : undefined;
  // What the browser shows beside those keys.
  useEffect(() => { if (phase === "in") navigator.mediaSession?.setMicrophoneActive?.(!silent); }, [phase, silent]);
  useEffect(() => {
    if (!silent || blocked) return;
    let gone = false, mine: MediaStream | undefined, unhear: (() => void) | undefined, passed: ReturnType<typeof setTimeout>;
    const speaks = () => { setHushed(true); clearTimeout(passed); passed = setTimeout(() => setHushed(false), hintTime); };
    if (quiet) unhear = watchLevel(quiet, { heard: speaks });
    else void media({ audio: device("audioinput") ?? true }).then(found => {
      if (gone) return stop(found);
      mine = found; unhear = watchLevel(found.getAudioTracks()[0], { heard: speaks });
    }, () => undefined);
    return () => { gone = true; unhear?.(); stop(mine); clearTimeout(passed); setHushed(false); };
  }, [silent, quiet, micId]);

  async function join(event?: FormEvent) {
    event?.preventDefault();
    if (invite && !name.trim()) return setError(tr("Bitte gib deinen Namen ein."));
    setPhase("joining"); setChoosing(false); setError(""); setSaid(""); setTaping(""); setFiled(""); setAll(false); setSoundOnly(false); setPinned(undefined); setNoSelf(false); setOpened(false);
    let access: Awaited<ReturnType<Props["enter"]>>;
    try { access = await enter(name); }
    catch (e) { setError((e as Error).message); setPhase("before"); return; }
    // Only the way in that began the call may end it: on a way back the other may be in.
    if (calling && !since.current) ringing.current = access.id;
    if (!alive.current) return void hangUp();
    // Keep the SDK's backoff. With jitter and immediately failed attempts it can otherwise run out before Wi-Fi returns.
    const retries = new DefaultReconnectPolicy();
    const next = new Room({ adaptiveStream: true, dynacast: true, reconnectPolicy: {
      nextRetryDelayInMs(context) {
        return retries.nextRetryDelayInMs(context) ?? (context.elapsedMs < handover ? handover - context.elapsedMs : null);
      },
    } });
    timedOut.current = false;
    setMissing(undefined);
    for (const change of [RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected, RoomEvent.TrackSubscribed, RoomEvent.TrackUnsubscribed, RoomEvent.TrackMuted,
      RoomEvent.TrackUnmuted, RoomEvent.LocalTrackPublished, RoomEvent.LocalTrackUnpublished, RoomEvent.AudioPlaybackStatusChanged, RoomEvent.ParticipantAttributesChanged, RoomEvent.ConnectionQualityChanged] as const) next.on(change, redraw);
    next.on(RoomEvent.ActiveSpeakersChanged, speaking => {
      speaker.current = speaking.find(person => person !== next.localParticipant)?.identity ?? speaker.current;
      redraw();
    });
    hands.current.clear(); given.current.clear();
    setScript(access.script); setCaption(undefined);
    next.on(RoomEvent.RoomMetadataChanged, metadata => setScript(running(metadata)));
    next.on(RoomEvent.DataReceived, (data, from, _kind, topic) => {
      let message: { up?: unknown; from?: unknown; words?: unknown; late?: unknown; sign?: unknown };
      try { message = JSON.parse(new TextDecoder().decode(data)) ?? {}; } catch { return; }
      // A caption comes from the server alone: what someone in the room sends names them as its sender.
      if (topic === "line" && !from) setCaption({ from: String(message.from), words: String(message.words), late: Number(message.late) || 0 });
      // What waited last had no words: the transcript lags no more.
      if (topic === "caught-up" && !from) setCaption(now => now && { ...now, late: 0 });
      // Whose hand or sign it is comes from the service, never from the message: guests send these too.
      if (topic === "sign" && from && signs.includes(message.sign as string)) give(from.identity, message.sign as string);
      if (topic !== "hand" || !from) return;
      if (message.up === true) hands.current.add(from.identity); else hands.current.delete(from.identity);
      redraw();
    });
    // Who arrives later is told of a hand that is up, as soon as they can receive.
    next.on(RoomEvent.ParticipantActive, person => { if (hands.current.has(next.localParticipant.identity)) void signal(next, true, [person.identity]).catch(() => undefined); });
    next.on(RoomEvent.ParticipantConnected, () => { ringing.current = undefined; setMissing(undefined); });
    next.on(RoomEvent.ParticipantDisconnected, (person, why) => {
      hands.current.delete(person.identity); setPinned(now => now === person.identity ? undefined : now);
      // A full reconnect removes the remote participants too: without a reason, or, seen from the other side, with the
      // goodbye of a hang-up. So a leave while one of the two is cut off is not taken for one.
      const cut = [person, next.localParticipant].some(one => one.connectionQuality === "lost");
      if (why !== DisconnectReason.PARTICIPANT_REMOVED && (cut || why !== DisconnectReason.CLIENT_INITIATED))
        setMissing(person.name || tr("Gast"));
      redraw();
    });
    next.on(RoomEvent.Reconnecting, () => setReconnecting(true)).on(RoomEvent.SignalReconnecting, () => setReconnecting(true)).on(RoomEvent.Reconnected, () => {
      setReconnecting(false);
      if (next.remoteParticipants.size) setMissing(undefined);
      if (hands.current.has(next.localParticipant.identity)) void signal(next, true).catch(() => undefined);
    });
    left.current = false;
    next.on(RoomEvent.Disconnected, why => {
      if (room.current !== next) return;
      if (timedOut.current) why = DisconnectReason.CONNECTION_TIMEOUT;
      room.current = null;
      dropMeetingStep();
      // Taken over on another device, or gone after she was in: the call is no longer this page's to end. (A first way
      // in that fails says this too, before `connect` throws: there the call ends below.)
      // A takeover during the first connection also makes every later attempt here a rejoin.
      if (why === DisconnectReason.DUPLICATE_IDENTITY) since.current ||= Date.now();
      if (since.current && why !== DisconnectReason.CLIENT_INITIATED) ringing.current = undefined;
      // Hung up before anybody came: the call is over, and she is back at the chat.
      if (why === DisconnectReason.CLIENT_INITIATED && hangUp()) return back?.();
      left.current = why === DisconnectReason.CLIENT_INITIATED || why === DisconnectReason.PARTICIPANT_REMOVED || why === DisconnectReason.ROOM_DELETED;
      setReason(why); setReconnecting(false); setPeople(false); setError(""); setTalk?.(false); setPhase("after");
    });
    room.current = next; entry.current = access; ended.current = false;
    // Whether the service answered: then what fails after it is the way of sound and picture, its two ports.
    let answered = false;
    next.on(RoomEvent.SignalConnected, () => { answered = true; });
    try { await next.connect(access.url, access.token); }
    catch {
      room.current = null; void next.disconnect();
      hangUp();
      setError(unreachable(answered, access.ports));
      setPhase("before");
      return;
    }
    if (next.remoteParticipants.size) ringing.current = undefined;
    since.current = Date.now(); setPhase("in");
    // For this once: coming back never switches it on again. Before the devices: it clears what was said as an error.
    if (toWrite && !access.script) void transcribe(true);
    setToWrite(false);
    if (mic && !blocked) await next.localParticipant.setMicrophoneEnabled(true, device("audioinput")).catch(unavailable);
    setOpened(true);
    if (cam) await next.localParticipant.setCameraEnabled(true, device("videoinput")).catch(unavailable);
    const output = device("audiooutput");
    if (output && !await next.switchActiveDevice("audiooutput", output.deviceId).catch(() => false)) failed();
    list();
    redraw();
  }
  const manage = (what: "mute" | "remove" | "link", body: object) => {
    setError(""); setSaid("");
    void api(`/meetings/${entry.current.id}/${what}`, body).then(() => {
      if (what === "link") { setSaid(tr("Neuer Gastlink. Der alte gilt nicht mehr.")); changed?.(); }
    }, e => setError((e as Error).message));
  };
  async function end() {
    setError("");
    ended.current = true;
    try {
      await saidAll();
      const done = await api<{ closed: boolean; stays?: boolean }>(`/meetings/${entry.current.id}/end`, {});
      setStays(!!done.stays);
      await room.current?.disconnect();
      if (!done.closed) setError(tr("Der Besprechungsdienst antwortet nicht."));
      changed?.();
    } catch (e) { ended.current = false; setError((e as Error).message); }
  }
  /** The protocol is an ordinary job of whoever switched the transcript on first: under Routinen, open to change, gone
   *  after its one run. Its text only names the skill lumen-chat, which says how the minutes are written. Sending it into
   *  the chat waits for her Erlauben like every message of Lumen's. */
  async function protocol(chat: string) {
    const made = await api<{ id: string; revision: number }>("/routines", {
      name: tr("Protokoll der Besprechung"), trigger: "meeting.ended", chat_id: chat, once: true,
      prompt: tr("Schreib das Protokoll der Besprechung in den Chat (Anleitung lumen-chat)."),
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    });
    await api(`/routines/${made.id}`, { enabled: true, revision: made.revision }, "PATCH");
  }
  async function transcribe(on: boolean) {
    setError(""); setSaid(""); setCaption(undefined);
    try {
      const done = await api<{ script: boolean; first: boolean; chat: string }>(`/meetings/${entry.current.id}/script`, { on });
      setScript(done.script);
      if (done.first) await protocol(done.chat).then(
        () => setSaid(tr("Nach dem Ende schreibt Lumen das Protokoll und fragt dich vor dem Senden. Den Auftrag findest du unter Routinen.")),
        () => setSaid(tr("Den Auftrag für das Protokoll konnte Lumen hier nicht anlegen.")));
    } catch (e) { setError((e as Error).message); }
  }
  async function tape(live: Room) {
    setError("");
    if (taping === "on") return halt.current?.();
    setTaping("asked");
    try {
      halt.current = await record(live, entry.current.meeting!, title, (problem, saved) => {
        setTaping(""); setFiled(""); setSaving(count => count + 1);
        if (problem) setError(problem);
        void saved.then(state => {
          setSaving(count => count - 1);
          if (state === "none") return;
          const note = tr(state === "chat" ? "Deine Aufnahme liegt im Chat." : "Deine Aufnahme ist gesichert und kommt in den Chat, sobald es geht.");
          setFiled(note); setSaid(note);
          setTimeout(() => setSaid(now => now === note ? "" : now), 8000);
        });
      });
      setTaping(now => now === "asked" ? "on" : now);
    } catch (e) { setTaping(""); setError((e as Error).message); }
  }
  function react(live: Room, sign: string) {
    give(live.localParticipant.identity, sign);
    void live.localParticipant.publishData(new TextEncoder().encode(JSON.stringify({ sign })), { reliable: true, topic: "sign" })
      .catch(() => setError(tr("Die Reaktion lässt sich gerade nicht zeigen.")));
  }
  async function float() {
    setError("");
    try {
      if (!floatingWindow()) return void await floating.current?.querySelector("video")?.requestPictureInPicture();
      const view = await openSmall(title);
      if (!room.current) return view.close(); // The meeting ended while the browser opened it.
      view.addEventListener("pagehide", () => setMini(now => now === view ? undefined : now));
      setMini(view);
    } catch { setError(tr("Das kleine Fenster lässt sich nicht öffnen.")); }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(link!); setSaid(tr(repeats ? "Gastlink kopiert. Wer ihn hat, kommt ohne Konto zu jedem Mal, bis der Link erneuert wird." : "Gastlink kopiert. Wer ihn hat, kommt ohne Konto in diese Besprechung.")); }
    catch { setSaid(say("Kopieren ging nicht. Der Gastlink: {0}", link!)); }
  }

  const mictoggle = (on: boolean, click: () => void) => <Toggle on={on} label={tr(on ? "Mikrofon ausschalten" : "Mikrofon einschalten")} click={click}>{on ? <Mic size={20} aria-hidden="true" /> : <MicOff size={20} aria-hidden="true" />}</Toggle>;
  const camtoggle = (on: boolean, click: () => void) => <Toggle on={on} label={tr(on ? "Kamera ausschalten" : "Kamera einschalten")} click={click}>{on ? <Video size={20} aria-hidden="true" /> : <VideoOff size={20} aria-hidden="true" />}</Toggle>;
  const copyButton = link && <button type="button" onClick={() => void copy()}><Link2 size={18} aria-hidden="true" />{tr("Gastlink kopieren")}</button>;
  const brand = invite && <p className="mt-brand"><img src="/app-icons/web/lumen-mark.svg" alt="" width="30" height="30" />Lumen</p>;
  const unsaved = saving > 0 && tr("Deine Aufnahme wird noch gesichert. Lass diese Seite offen.");
  const recordingNote = (unsaved || filed) && <p className="mt-hint" role="status">{unsaved || filed}</p>;
  // Without a transcript there are no minutes: members read it before it is too late, not only when the meeting ended.
  const unwritten = tr("Ohne Mitschrift kommt Gesagtes nicht ins Protokoll.");

  if (before) return <div className="mt">
    {brand || <header className="mt-head">
      <button type="button" className="mt-quiet" aria-label={tr("Zurück zum Chat")} onClick={back}><ChevronLeft size={20} aria-hidden="true" /></button>
      <h2>{title}</h2>
    </header>}
    <div className="mt-before">
      <div>
        <div className="mt-tile mt-preview">
          {cam ? <video ref={preview} autoPlay playsInline muted data-mirrored /> : <Face person="" name={name || title} />}
          <span className="mt-tag">{tr("So sehen dich die anderen")}</span>
        </div>
        <div className="mt-toggles">{mictoggle(mic && !blocked, () => setMic(!mic))}{camtoggle(cam, () => setCam(!cam))}</div>
      </div>
      <form onSubmit={join}>
        <h1>{invite ? invite.heading : tr("Bereit?")}</h1>
        {invite && <p className="mt-hint">{invite.detail}</p>}
        {invite && !invite.name && <label>{tr("Dein Name")}<input maxLength={60} required autoComplete="name" value={name} onChange={event => setName(event.target.value)} /></label>}
        {blocked && <p className="mt-error" role="alert">{tr("Dein Browser sperrt das Mikrofon. Erlaube es neben der Adresse und lade neu, oder tritt nur zum Zuhören bei.")}</p>}
        {fields}
        {invite && <p className="mt-hint">{tr("Du brauchst kein Konto. Du siehst und hörst nur diese Besprechung.")}</p>}
        {recorded && <p className="mt-live rec" role="status">{tr("Aufnahme läuft – alle sehen das")}</p>}
        {scripted && <p className="mt-live" role="status">{tr("Mitschrift läuft – alle sehen das")}</p>}
        {!invite && !scripted && (hears === false ? <p className="mt-hint">{unwritten}</p>
          : <label className="mt-offer"><input type="checkbox" role="switch" checked={toWrite} onChange={event => setToWrite(event.target.checked)} /><span>{tr("Mitschrift einschalten")}<small>{unwritten}</small></span></label>)}
        {recordingNote}
        {error && <p className="mt-error" role="alert">{error}</p>}
        {said && <p className="mt-hint" role="status">{said}</p>}
        <div className="mt-actions">
          <button className="mt-primary" autoFocus={!invite} disabled={phase === "joining"}>{phase === "joining" ? tr("Wird geladen …") : blocked ? tr("Nur zuhören") : tr("Beitreten")}</button>
          {copyButton}
          {back && <button type="button" className="mt-quiet" onClick={back}>{tr("Abbrechen")}</button>}
        </div>
      </form>
    </div>
  </div>;

  const live = room.current;
  if (phase === "after" || !live) {
    const over = ended.current || reason === DisconnectReason.ROOM_DELETED || reason === DisconnectReason.ROOM_CLOSED;
    const removed = reason === DisconnectReason.PARTICIPANT_REMOVED;
    return <div className="mt">
      {brand}
      <div className="mt-after">
        <h1>{tr(over ? stays ? "Der Raum ist zu, die Besprechung bleibt angesetzt" : ended.current ? "Die Besprechung ist beendet" : "Der Raum wurde geschlossen" : removed ? "Du wurdest aus der Besprechung entfernt"
          : reason === DisconnectReason.DUPLICATE_IDENTITY ? "Du bist jetzt auf einem anderen Gerät dabei"
          : reason === DisconnectReason.CLIENT_INITIATED ? "Du hast die Besprechung verlassen" : "Die Verbindung ist abgebrochen")}</h1>
        {error && <p className="mt-error" role="alert">{error}</p>}
        {recordingNote}
        <div className="mt-actions">
          {!ended.current && !removed && <button type="button" className="mt-primary" autoFocus onClick={() => setPhase("before")}>{tr("Wieder beitreten")}</button>}
          {back && <button type="button" onClick={back}>{tr("Zum Chat")}</button>}
        </div>
      </div>
    </div>;
  }

  const me = live.localParticipant;
  const up = (person: Participant) => hands.current.has(person.identity);
  const everyone: Participant[] = [...others, me];
  const sharing = everyone.filter(person => person.isScreenShareEnabled);
  // Who has a tile: whoever is alone sees themselves all the same.
  const pictured = noSelf && others.length ? others : everyone;
  const held = pictured.find(person => person.identity === pinned);
  const split = sharing.length > 0 || !!held;
  const big = split ? undefined : others.find(person => person.identity === speaker.current) ?? others[0] ?? me;
  const guests = others.filter(isGuest).length;
  // How many places stay large enough to tell who is there. Beyond that: who speaks, raised hands, oneself, who spoke
  // last and who shows a camera; the rest is one click away, and a picture nobody sees is not loaded.
  const places = matchMedia("(max-width: 760px)").matches ? split ? 6 : 7 : split ? 6 : 12;
  const crowded = pictured.length > places;
  const first = [...pictured].sort((a, b) => Number(b === held) - Number(a === held) || Number(b === big) - Number(a === big) || Number(up(b)) - Number(up(a)) || Number(b === me) - Number(a === me)
    || Number(b.isSpeaking) - Number(a.isSpeaking) || Number(b.lastSpokeAt ?? 0) - Number(a.lastSpokeAt ?? 0) || Number(b.isCameraEnabled) - Number(a.isCameraEnabled));
  // One place belongs to the button.
  seated.current = crowded && !all ? seats(seated.current, first.slice(0, places - 1).map(person => person.identity)) : pictured.map(person => person.identity);
  const shown = seated.current.map(identity => pictured.find(person => person.identity === identity)!);
  const unseenHands = pictured.filter(person => up(person) && !shown.includes(person)).length;
  const unseenSigns = pictured.filter(person => !shown.includes(person)).flatMap(person => signOf(person) ?? []);
  const cells = shown.length + (crowded ? 1 : 0);
  const columns = cells < 2 ? 1 : cells < 5 ? 2 : cells < 10 ? 3 : 4;
  const showable = !!navigator.mediaDevices?.getDisplayMedia;
  // What floats: a screen somebody else shares, else whoever speaks.
  const presenter = sharing.find(person => person !== me);
  const talker = others.find(person => person.identity === speaker.current) ?? others[0] ?? me;
  const publication = (presenter ?? talker).getTrackPublication(presenter ? Track.Source.ScreenShare : Track.Source.Camera);
  // A video that floats keeps its element: the last picture stays where the one who speaks shows none.
  if (publication?.track && !publication.isMuted) floated.current = publication.track;
  const floats = !!floatingWindow() || !soundOnly && !!document.pictureInPictureEnabled && !!floated.current;
  // The newest sign, said once to whoever does not see the tiles; and the signs of those without a place.
  const newest = everyone.filter(signOf).sort((a, b) => given.current.get(b.identity)!.until - given.current.get(a.identity)!.until)[0];
  const leave = () => void saidAll().then(() => live.disconnect());
  const pickDevice = () => { list(); setChoosing(true); };
  const hint = hushed && !me.isMicrophoneEnabled && <p>
    <span>{tr("Du bist stumm.")}<small>{tr("Halte die Leertaste, um zu sprechen.")}</small></span>
    <button type="button" className="mt-primary" onClick={() => microphone(true)}>{tr("Mikrofon einschalten")}</button>
  </p>;
  // Who records: of the others the server says it (an attribute only it can set), of oneself the page knows.
  const taped = everyone.filter(person => person === me ? taping === "on" : !!person.attributes.recording);
  const recording = taped.length > 0 && <span className="mt-live rec" role="status">{taped.length === 1 && taped[0] === me ? tr("Du nimmst auf")
    : say("Aufnahme läuft: {0}", taped.map(person => person === me ? tr("Du") : person.name || tr("Gast")).join(", "))}</span>;
  // The list can lag a departure. Only while waiting for the first arrival can a call still ring or go unanswered.
  const calls = ringing.current && !interrupted && !away && !others.length && call?.name && call.answered !== true
    ? say(call.answered === false ? "{0} hat abgelehnt" : Date.now() < call.until ? "Es klingelt bei {0}" : "{0} nimmt nicht ab", call.name) : "";
  const writing = <span className={"mt-live" + (script ? "" : " off")} role="status">{tr(script ? "Mitschrift läuft – alle sehen das" : "Mitschrift aus")}</span>;
  return <div className="mt" data-people={people || undefined} onClick={letGo}>
    <header className="mt-head">
      <h2>{title}</h2>
      {recording}
      {writing}
      {floats && <button type="button" className="mt-quiet mt-window" aria-label={tr("Kleines Fenster")} title={tr("Kleines Fenster")}
        aria-pressed={floatingWindow() ? !!mini : undefined} onClick={() => { if (mini) setMini(undefined); else void float(); }}><PictureInPicture2 size={18} aria-hidden="true" /></button>}
      <small>{mmss(Math.round((Date.now() - since.current) / 1000))} · {everyone.length === 1 ? tr("1 Person") : say("{0} Personen", String(everyone.length))}
        {guests > 0 && ", " + (guests === 1 ? tr("davon 1 Gast") : say("davon {0} Gäste", String(guests)))}</small>
      {!invite && !script && <p className="mt-unwritten"><span className="mt-hint">{unwritten}</span>
        {hears !== false && <button type="button" onClick={() => void transcribe(true)}>{tr("Einschalten")}</button>}</p>}
    </header>
    {calls && <div className="mt-banner mt-line">
      <span role="status">{calls}</span>
      {setTalk && !talk && <button type="button" onClick={() => { setPeople(false); setTalk(true); }}>{tr("Nachricht schreiben")}</button>}
    </div>}
    {(interrupted || away) && <p className="mt-banner" role="status">{interrupted
      ? tr("Deine Verbindung ist unterbrochen. Lumen verbindet dich wieder …")
      : say("Die Verbindung zu {0} ist unterbrochen. Lumen wartet …", away!)}</p>}
    {script && caption && caption.late >= 30 && <p className="mt-banner" role="status">{say("Die Mitschrift hinkt {0} Sekunden nach.", String(caption.late))}</p>}
    {(soundOnly || !interrupted && weak(me)) && <div className="mt-banner mt-line" role="status">
      <span>{tr(soundOnly ? "Nur Ton: Die Bilder der anderen sind aus." : "Deine Verbindung ist schwach.")}</span>
      <button type="button" onClick={() => setSoundOnly(!soundOnly)}>{tr(soundOnly ? "Bilder wieder zeigen" : "Nur Ton")}</button>
    </div>}
    {error && <p className="mt-banner mt-error" role="alert">{error}</p>}
    {deviceStatus && !choosing && <div className="mt-banner mt-line"><span role="status">{deviceStatus}</span></div>}
    {deviceError && !choosing && <p className="mt-banner mt-error" role="alert">{deviceError}</p>}
    {unsaved && <p className="mt-banner" role="status">{unsaved}</p>}
    {!live.canPlaybackAudio && <button type="button" className="mt-primary mt-banner" onClick={() => void live.startAudio().then(redraw)}>{tr("Ton einschalten")}</button>}
    <div className="mt-body">
      <div className={"mt-tiles" + (crowded && all ? " all" : split ? " share" : "")} style={{ "--columns": columns, "--rows": Math.max(1, split ? sharing.length + cells - 1 : cells) } as React.CSSProperties}>
        {sharing.map((person, at) => <Tile key={"screen" + person.identity} person={person} mine={person === me} screen main={!held && at === 0} blind={soundOnly && person !== me} />)}
        {[...shown, ...pictured.filter(person => !shown.includes(person))].map(person => <Tile key={person.identity} person={person} mine={person === me}
          main={person === held} pinned={person === held} pin={() => setPinned(person === held ? undefined : person.identity)}
          big={!(crowded && all) && person === big} hand={up(person)} sign={signOf(person)} blind={soundOnly && person !== me} unseen={!shown.includes(person)} />)}
        {crowded && <button type="button" className="mt-more" aria-expanded={all} onClick={() => setAll(!all)}>
          <Users size={24} aria-hidden="true" />{all ? tr("Weniger zeigen") : say("{0} weitere", String(pictured.length - shown.length))}
          {unseenHands > 0 && <small><Hand size={14} aria-label={tr("Hand gehoben")} /> {unseenHands}</small>}
          {unseenSigns.length > 0 && <small>{unseenSigns.slice(0, 3).join(" ")}</small>}
        </button>}
      </div>
      {people && <aside className="mt-side" aria-label={tr("Personen")}>
        <div className="mt-sidehead">
          <h2>{say("Personen ({0})", String(everyone.length))}</h2>
          <button type="button" className="mt-quiet" aria-label={tr("Schließen")} onClick={() => setPeople(false)}><X size={18} aria-hidden="true" /></button>
        </div>
        <div className="mt-sidebody">
          <ul>{[me, ...others].map(person => <li key={person.identity}>
            <Face person={person.identity} name={person.name || "?"} small />
            <span><span>{person === me ? tr("Du") : person.name}</span>
              <small>{[up(person) && tr("Hand gehoben"), isGuest(person) && tr("Gast"), !person.isMicrophoneEnabled && tr("Mikrofon aus")].filter(Boolean).join(" · ")}</small></span>
            {person === me && others.length > 0 && <span className="mt-acts"><button type="button" onClick={() => setNoSelf(!noSelf)}>{tr(noSelf ? "Mein Bild zeigen" : "Mein Bild bei mir ausblenden")}</button></span>}
            {entry.current.host && person !== me && <span className="mt-acts">
              {person.isMicrophoneEnabled && <button type="button" onClick={() => manage("mute", { identity: person.identity, track: person.getTrackPublication(Track.Source.Microphone)!.trackSid })}>{tr("Stumm schalten")}</button>}
              <button type="button" className="mt-danger" aria-label={say("{0} entfernen", person.name ?? "")} onClick={() => manage("remove", { identity: person.identity })}>{tr("Entfernen")}</button>
            </span>}
          </li>)}</ul>
          {said && <p className="mt-hint" role="status">{said}</p>}
          {link && <div className="mt-part">
            <p className="mt-hint">{tr(repeats ? "Wer den Gastlink hat, kommt ohne Konto zu jedem Mal, bis der Link erneuert wird, und sieht sonst nichts aus Lumen." : "Wer den Gastlink hat, kommt ohne Konto in diese Besprechung und sieht sonst nichts aus Lumen.")}</p>
            <div className="mt-actions">{copyButton}{entry.current.host && <button type="button" onClick={() => manage("link", {})}>{tr("Link erneuern")}</button>}</div>
          </div>}
          {entry.current.host && <div className="mt-part"><button type="button" className="mt-danger" onClick={() => void end()}>{tr("Für alle beenden")}</button></div>}
        </div>
      </aside>}
    </div>
    {others.flatMap(person => [Track.Source.Microphone, Track.Source.ScreenShareAudio].map(source => {
      const track = person.getTrackPublication(source)?.track;
      return track && <Played key={person.identity + source} track={track} sound />;
    }))}
    {script && caption ? <p className="mt-caption"><b>{caption.from}:</b> {caption.words === MISSING ? tr(MISSING) : caption.words}</p>
      : said && !people && <p className="mt-caption" role="status">{said}</p>}
    <div className="mt-hush" role="status">{hint}
      {flat && heard && !choosing && <p><span>{tr("Dein Mikrofon liefert keinen Ton.")}</span>
        <button type="button" className="mt-primary" onClick={pickDevice}>{tr("Mikrofon wählen")}</button></p>}
    </div>
    <div className="mt-controls" role="toolbar" aria-label={tr("Besprechung steuern")}>
      {mictoggle(me.isMicrophoneEnabled, () => microphone(!me.isMicrophoneEnabled))}
      {camtoggle(me.isCameraEnabled, () => { resume.current.delete("videoinput"); setError(""); void me.setCameraEnabled(!me.isCameraEnabled, device("videoinput")).then(redraw, unavailable); })}
      <button type="button" className="mt-round" aria-label={tr("Geräte wählen")} title={tr("Geräte wählen")} aria-haspopup="dialog"
        onClick={pickDevice}><Settings2 size={20} aria-hidden="true" /></button>
      {showable && <Toggle label={tr(me.isScreenShareEnabled ? "Bildschirm nicht mehr teilen" : "Bildschirm teilen")} pressed={me.isScreenShareEnabled}
        click={() => { setError(""); void me.setScreenShareEnabled(!me.isScreenShareEnabled, { audio: true }).then(redraw, e => {
          // Closing the browser's own choice is not an error.
          if ((e as Error).name !== "NotAllowedError") setError(tr("Der Bildschirm lässt sich nicht teilen."));
        }); }}><MonitorUp size={20} aria-hidden="true" /></Toggle>}
      <Toggle label={tr(up(me) ? "Hand senken" : "Hand heben")} pressed={up(me)} click={() => {
        const raise = !up(me), show = (now: boolean) => { if (now) hands.current.add(me.identity); else hands.current.delete(me.identity); redraw(); };
        show(raise);
        void signal(live, raise).catch(() => { show(!raise); setError(tr("Die Hand lässt sich gerade nicht zeigen.")); });
      }}><Hand size={20} aria-hidden="true" /></Toggle>
      <button type="button" className="mt-round" aria-label={tr("Reagieren")} title={tr("Reagieren")} aria-haspopup="menu" aria-expanded={!!picking}
        onClick={event => { const at = event.currentTarget.getBoundingClientRect(); setPicking({ id: "signs", opener: event.currentTarget, x: at.left, y: at.top - 70 }); }}><SmilePlus size={20} aria-hidden="true" /></button>
      {!invite && recordingKind() && <Toggle on={taping === "on" ? false : undefined} pressed={taping === "on"} label={tr(taping === "on" ? "Aufnahme beenden" : "Aufnehmen")}
        click={() => { if (taping !== "asked") void tape(live); }}>{taping === "on" ? <Square size={18} aria-hidden="true" /> : <CircleDot size={20} aria-hidden="true" />}</Toggle>}
      {!invite && <Toggle label={tr(script ? "Mitschrift ausschalten" : "Mitschrift einschalten")} pressed={script} click={() => void transcribe(!script)}>
        {script ? <Captions size={20} aria-hidden="true" /> : <CaptionsOff size={20} aria-hidden="true" />}</Toggle>}
      {setTalk && <Toggle label={tr("Chat")} pressed={!!talk} click={() => { setPeople(false); setTalk(!talk); }}><MessageSquare size={20} aria-hidden="true" /></Toggle>}
      <Toggle label={tr("Personen")} pressed={people} click={() => { setTalk?.(false); setPeople(!people); }}><Users size={20} aria-hidden="true" /></Toggle>
      {missed && script && <button type="button" className="mt-missed" onClick={() => { setPeople(false); missed(); }}><LumenHalo size={20} /><span>{tr("Was hab ich verpasst?")}</span></button>}
      <button type="button" className="mt-leave" aria-label={tr("Besprechung verlassen")} onClick={leave}><PhoneOff size={20} aria-hidden="true" /><span>{tr("Verlassen")}</span></button>
    </div>
    {choosing && <Modal title={tr("Geräte wählen")} done={tr("Schließen")} close={() => setChoosing(false)}>{fields}</Modal>}
    {picking && <Menu target={picking} label={tr("Reagieren")} close={() => setPicking(undefined)}>
      <div className="mt-signs">{signs.map(sign => <button key={sign} type="button" role="menuitem" onClick={event => {
        react(live, sign);
        // Picked by mouse or finger: the button the menu came from keeps no focus either.
        if (event.detail) { const { opener } = picking; setTimeout(() => opener.blur()); }
      }}>{sign}</button>)}</div>
    </Menu>}
    <p className="sr-only" role="status">{newest && `${newest === me ? tr("Du") : newest.name || tr("Gast")}: ${signOf(newest)}`}</p>
    {!floatingWindow() && floats && <div className="mt-float" ref={floating} aria-hidden="true"><Played track={floated.current!} /></div>}
    {mini && createPortal(<div className="mt mt-mini">
      {(recording || script) && <div className="mt-running">{recording}{script && writing}</div>}
      <Tile person={presenter ?? talker} mine={(presenter ?? talker) === me} screen={!!presenter} hand={up(presenter ?? talker)} sign={presenter ? undefined : signOf(talker)} blind={soundOnly && (presenter ?? talker) !== me} />
      <div className="mt-hush" role="status">{hint}</div>
      <div className="mt-controls" role="toolbar" aria-label={tr("Besprechung steuern")}>
        {mictoggle(me.isMicrophoneEnabled, () => microphone(!me.isMicrophoneEnabled))}
        <button type="button" className="mt-leave" aria-label={tr("Besprechung verlassen")} onClick={leave}><PhoneOff size={20} aria-hidden="true" /></button>
      </div>
    </div>, mini.document.body)}
  </div>;
}
