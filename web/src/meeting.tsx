// The meeting itself: entrance, tiles, shared screen, people and controls. It brings LiveKit's library along and is
// loaded only when somebody opens a meeting. A guest and a member see the same, minus what needs an account.
import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import { DisconnectReason, Room, RoomEvent, Track, type Participant } from "livekit-client";
import { ChevronLeft, Link2, MessageSquare, Mic, MicOff, MonitorUp, PhoneOff, Users, Video, VideoOff, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import "./meeting.css";

type Props = {
  title: string;
  /** For a guest, who has no chat to go back to and gives their name. */
  invite?: { heading: string; detail: string };
  enter: (name: string) => Promise<{ url: string; token: string; id?: string; host?: boolean }>;
  back?: () => void;
  talk?: boolean;
  setTalk?: (talk: boolean) => void;
  /** The current guest link, for members. */
  link?: string;
  changed?: () => void;
};

const say = (text: string, value: string) => tr(text).replace("{0}", () => value);
const initial = (name: string) => [...name.trim()][0]?.toLocaleUpperCase() ?? "?";
const tint = (id: string) => 1 + [...id].reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4;
const isGuest = (person: Participant) => person.identity.startsWith("guest:");
const mmss = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
const media = (wanted: MediaStreamConstraints) => navigator.mediaDevices?.getUserMedia(wanted) ?? Promise.reject(new Error("no media devices"));
const stop = (stream?: MediaStream) => stream?.getTracks().forEach(track => track.stop());
const kinds = [["audioinput", "Mikrofon"], ["videoinput", "Kamera"], ["audiooutput", "Lautsprecher"]] as const;

function Face({ person, name, small }: { person: string; name: string; small?: boolean }) {
  return <span className={`mt-face p${tint(person)}${small ? " small" : ""}`} aria-hidden="true">{initial(name)}</span>;
}

/** A picture or a sound of the room in its element, for as long as it is shown. */
function Played({ track, sound, mirrored }: { track: Track; sound?: boolean; mirrored?: boolean }) {
  const element = useRef<HTMLVideoElement>(null);
  useEffect(() => { const player = element.current!; track.attach(player); return () => { track.detach(player); }; }, [track]);
  return sound ? <audio ref={element} autoPlay /> : <video ref={element} autoPlay playsInline muted data-mirrored={mirrored || undefined} />;
}

function Tile({ person, mine, screen, big }: { person: Participant; mine: boolean; screen?: boolean; big?: boolean }) {
  const publication = person.getTrackPublication(screen ? Track.Source.ScreenShare : Track.Source.Camera);
  // One's own screen is not shown back: it would show itself again and again.
  const track = publication && !publication.isMuted && !(screen && mine) ? publication.track : undefined;
  const name = mine ? tr("Du") : person.name || tr("Gast");
  const label = screen ? mine ? tr("Du teilst deinen Bildschirm") : say("Bildschirm von {0}", name) : isGuest(person) && !mine ? `${name} · ${tr("Gast")}` : name;
  return <div className={"mt-tile" + (screen ? " screen" : "") + (big ? " big" : "") + (!screen && person.isSpeaking ? " talking" : "")}>
    {track ? <Played track={track} mirrored={mine && !screen} /> : screen ? <MonitorUp size={48} aria-hidden="true" /> : <Face person={person.identity} name={person.name || "?"} />}
    <span className="mt-tag">{label}</span>
    {!screen && !person.isMicrophoneEnabled && <span className="mt-off-mark" role="img" aria-label={tr("Mikrofon aus")} title={tr("Mikrofon aus")}><MicOff size={16} aria-hidden="true" /></span>}
  </div>;
}

function Toggle({ on, label, click, children, pressed }: { on?: boolean; label: string; click: () => void; children: React.ReactNode; pressed?: boolean }) {
  return <button type="button" className={"mt-round" + (on === false ? " off" : "")} aria-label={label} title={label} aria-pressed={pressed} onClick={click}>{children}</button>;
}

export function MeetingRoom({ title, invite, enter, back, talk, setTalk, link, changed }: Props) {
  const room = useRef<Room | null>(null);
  const alive = useRef(true);
  const entry = useRef<{ id?: string; host?: boolean }>({});
  const speaker = useRef("");
  const since = useRef(0);
  const ended = useRef(false);
  const preview = useRef<HTMLVideoElement>(null);
  const [phase, setPhase] = useState<"before" | "joining" | "in" | "after">("before");
  const [reason, setReason] = useState<DisconnectReason>();
  const [mic, setMic] = useState(true), [cam, setCam] = useState(true);
  const [blocked, setBlocked] = useState(false);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [chosen, setChosen] = useState<Partial<Record<MediaDeviceKind, string>>>({});
  const [name, setName] = useState("");
  const [people, setPeople] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [error, setError] = useState(""), [said, setSaid] = useState("");
  const [, redraw] = useReducer((count: number) => count + 1, 0);
  const before = phase === "before" || phase === "joining";

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; void room.current?.disconnect(); room.current = null; };
  }, []);
  const list = () => void navigator.mediaDevices?.enumerateDevices().then(setDevices, () => undefined);
  // The entrance asks for the microphone once, to say in time that the browser blocks it.
  useEffect(() => {
    if (before) void media({ audio: true }).then(stream => { stop(stream); setBlocked(false); list(); }, () => setBlocked(true));
  }, [before]);
  useEffect(() => {
    if (!before || !cam) return;
    let stream: MediaStream | undefined, gone = false;
    void media({ video: chosen.videoinput ? { deviceId: chosen.videoinput } : true }).then(found => {
      if (gone) return stop(found);
      stream = found;
      if (preview.current) preview.current.srcObject = found;
      list();
    }, () => { if (!gone) setCam(false); });
    return () => { gone = true; stop(stream); };
  }, [before, cam, chosen.videoinput]);
  useEffect(() => {
    if (phase !== "in") return;
    const timer = setInterval(redraw, 1000);
    return () => clearInterval(timer);
  }, [phase]);

  const unavailable = () => setError(tr("Mikrofon oder Kamera sind nicht verfügbar. Bitte im Browser erlauben."));
  const device = (kind: MediaDeviceKind) => chosen[kind] ? { deviceId: chosen[kind] } : undefined;

  async function join(event: FormEvent) {
    event.preventDefault();
    if (invite && !name.trim()) return setError(tr("Bitte gib deinen Namen ein."));
    setPhase("joining"); setError(""); setSaid("");
    let access: Awaited<ReturnType<Props["enter"]>>;
    try { access = await enter(name); }
    catch (e) { setError((e as Error).message); setPhase("before"); return; }
    if (!alive.current) return;
    const next = new Room({ adaptiveStream: true, dynacast: true });
    for (const change of [RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected, RoomEvent.TrackSubscribed, RoomEvent.TrackUnsubscribed, RoomEvent.TrackMuted,
      RoomEvent.TrackUnmuted, RoomEvent.LocalTrackPublished, RoomEvent.LocalTrackUnpublished, RoomEvent.AudioPlaybackStatusChanged] as const) next.on(change, redraw);
    next.on(RoomEvent.ActiveSpeakersChanged, speaking => {
      speaker.current = speaking.find(person => person !== next.localParticipant)?.identity ?? speaker.current;
      redraw();
    });
    next.on(RoomEvent.Reconnecting, () => setReconnecting(true)).on(RoomEvent.SignalReconnecting, () => setReconnecting(true)).on(RoomEvent.Reconnected, () => setReconnecting(false));
    next.on(RoomEvent.Disconnected, why => {
      if (room.current !== next) return;
      room.current = null;
      setReason(why); setReconnecting(false); setPeople(false); setError(""); setTalk?.(false); setPhase("after");
    });
    room.current = next; entry.current = access; ended.current = false;
    try { await next.connect(access.url, access.token); }
    catch {
      room.current = null; void next.disconnect();
      setError(tr("Die Verbindung zur Besprechung klappt nicht. Bitte versuche es noch einmal.")); setPhase("before");
      return;
    }
    since.current = Date.now(); setPhase("in");
    if (mic && !blocked) await next.localParticipant.setMicrophoneEnabled(true, device("audioinput")).catch(unavailable);
    if (cam) await next.localParticipant.setCameraEnabled(true, device("videoinput")).catch(unavailable);
    if (chosen.audiooutput) await next.switchActiveDevice("audiooutput", chosen.audiooutput).catch(() => undefined);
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
      const done = await api<{ closed: boolean }>(`/meetings/${entry.current.id}/end`, {});
      await room.current?.disconnect();
      if (!done.closed) setError(tr("Der Besprechungsdienst antwortet nicht."));
      changed?.();
    } catch (e) { ended.current = false; setError((e as Error).message); }
  }
  async function copy() {
    try { await navigator.clipboard.writeText(link!); setSaid(tr("Gastlink kopiert. Wer ihn hat, kommt ohne Konto in diese Besprechung.")); }
    catch { setSaid(say("Kopieren ging nicht. Der Gastlink: {0}", link!)); }
  }

  const mictoggle = (on: boolean, click: () => void) => <Toggle on={on} label={tr(on ? "Mikrofon ausschalten" : "Mikrofon einschalten")} click={click}>{on ? <Mic size={20} aria-hidden="true" /> : <MicOff size={20} aria-hidden="true" />}</Toggle>;
  const camtoggle = (on: boolean, click: () => void) => <Toggle on={on} label={tr(on ? "Kamera ausschalten" : "Kamera einschalten")} click={click}>{on ? <Video size={20} aria-hidden="true" /> : <VideoOff size={20} aria-hidden="true" />}</Toggle>;
  const copyButton = link && <button type="button" onClick={() => void copy()}><Link2 size={18} aria-hidden="true" />{tr("Gastlink kopieren")}</button>;
  const brand = invite && <p className="mt-brand"><img src="/app-icons/web/lumen-mark.svg" alt="" width="30" height="30" />Lumen</p>;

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
        {invite && <label>{tr("Dein Name")}<input maxLength={60} required autoComplete="name" value={name} onChange={event => setName(event.target.value)} /></label>}
        {blocked && <p className="mt-error" role="alert">{tr("Dein Browser sperrt das Mikrofon. Erlaube es neben der Adresse und lade neu, oder tritt nur zum Zuhören bei.")}</p>}
        {kinds.map(([kind, label]) => {
          const found = devices.filter(row => row.kind === kind && row.deviceId);
          return found.length > 0 && <label key={kind}>{tr(label)}<select value={chosen[kind] ?? found[0].deviceId} onChange={event => setChosen({ ...chosen, [kind]: event.target.value })}>
            {found.map(row => <option key={row.deviceId} value={row.deviceId}>{row.label || tr(label)}</option>)}
          </select></label>;
        })}
        {invite && <p className="mt-hint">{tr("Du brauchst kein Konto. Du siehst und hörst nur diese Besprechung.")}</p>}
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
        <h1>{tr(over ? "Die Besprechung ist beendet" : removed ? "Du wurdest aus der Besprechung entfernt"
          : reason === DisconnectReason.DUPLICATE_IDENTITY ? "Du bist jetzt auf einem anderen Gerät dabei"
          : reason === DisconnectReason.CLIENT_INITIATED ? "Du hast die Besprechung verlassen" : "Die Verbindung ist abgebrochen")}</h1>
        {error && <p className="mt-error" role="alert">{error}</p>}
        <div className="mt-actions">
          {!over && !removed && <button type="button" className="mt-primary" autoFocus onClick={() => setPhase("before")}>{tr("Wieder beitreten")}</button>}
          {back && <button type="button" onClick={back}>{tr("Zum Chat")}</button>}
        </div>
      </div>
    </div>;
  }

  const me = live.localParticipant;
  const others = [...live.remoteParticipants.values()];
  const everyone: Participant[] = [...others, me];
  const sharing = everyone.filter(person => person.isScreenShareEnabled);
  const big = sharing.length ? undefined : others.find(person => person.identity === speaker.current) ?? others[0] ?? me;
  const guests = others.filter(isGuest).length;
  const columns = everyone.length < 2 ? 1 : everyone.length < 5 ? 2 : everyone.length < 10 ? 3 : 4;
  const showable = !!navigator.mediaDevices?.getDisplayMedia;
  return <div className="mt" data-people={people || undefined}>
    <header className="mt-head">
      <h2>{title}</h2>
      <small>{mmss(Math.round((Date.now() - since.current) / 1000))} · {everyone.length === 1 ? tr("1 Person") : say("{0} Personen", String(everyone.length))}
        {guests > 0 && ", " + (guests === 1 ? tr("davon 1 Gast") : say("davon {0} Gäste", String(guests)))}</small>
    </header>
    {reconnecting && <p className="mt-banner" role="status">{tr("Verbindung unterbrochen. Verbinde neu …")}</p>}
    {error && <p className="mt-banner mt-error" role="alert">{error}</p>}
    {!live.canPlaybackAudio && <button type="button" className="mt-primary mt-banner" onClick={() => void live.startAudio().then(redraw)}>{tr("Ton einschalten")}</button>}
    <div className="mt-body">
      <div className={"mt-tiles" + (sharing.length ? " share" : "")} style={{ "--columns": columns, "--rows": Math.max(1, everyone.length) } as React.CSSProperties}>
        {sharing.map(person => <Tile key={"screen" + person.identity} person={person} mine={person === me} screen />)}
        {everyone.map(person => <Tile key={person.identity} person={person} mine={person === me} big={person === big} />)}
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
              <small>{[isGuest(person) && tr("Gast"), !person.isMicrophoneEnabled && tr("Mikrofon aus")].filter(Boolean).join(" · ")}</small></span>
            {entry.current.host && person !== me && <span className="mt-acts">
              {person.isMicrophoneEnabled && <button type="button" onClick={() => manage("mute", { identity: person.identity, track: person.getTrackPublication(Track.Source.Microphone)!.trackSid })}>{tr("Stumm schalten")}</button>}
              <button type="button" className="mt-danger" aria-label={say("{0} entfernen", person.name ?? "")} onClick={() => manage("remove", { identity: person.identity })}>{tr("Entfernen")}</button>
            </span>}
          </li>)}</ul>
          {said && <p className="mt-hint" role="status">{said}</p>}
          {link && <div className="mt-part">
            <p className="mt-hint">{tr("Wer den Gastlink hat, kommt ohne Konto in diese Besprechung und sieht sonst nichts aus Lumen.")}</p>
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
    <div className="mt-controls" role="toolbar" aria-label={tr("Besprechung steuern")}>
      {mictoggle(me.isMicrophoneEnabled, () => { setError(""); void me.setMicrophoneEnabled(!me.isMicrophoneEnabled, device("audioinput")).then(redraw, unavailable); })}
      {camtoggle(me.isCameraEnabled, () => { setError(""); void me.setCameraEnabled(!me.isCameraEnabled, device("videoinput")).then(redraw, unavailable); })}
      {showable && <Toggle label={tr(me.isScreenShareEnabled ? "Bildschirm nicht mehr teilen" : "Bildschirm teilen")} pressed={me.isScreenShareEnabled}
        click={() => { setError(""); void me.setScreenShareEnabled(!me.isScreenShareEnabled, { audio: true }).then(redraw, e => {
          // Closing the browser's own choice is not an error.
          if ((e as Error).name !== "NotAllowedError") setError(tr("Der Bildschirm lässt sich nicht teilen."));
        }); }}><MonitorUp size={20} aria-hidden="true" /></Toggle>}
      {setTalk && <Toggle label={tr("Chat")} pressed={!!talk} click={() => { setPeople(false); setTalk(!talk); }}><MessageSquare size={20} aria-hidden="true" /></Toggle>}
      <Toggle label={tr("Personen")} pressed={people} click={() => { setTalk?.(false); setPeople(!people); }}><Users size={20} aria-hidden="true" /></Toggle>
      <button type="button" className="mt-leave" aria-label={tr("Besprechung verlassen")} onClick={() => void live.disconnect()}><PhoneOff size={20} aria-hidden="true" /><span>{tr("Verlassen")}</span></button>
    </div>
  </div>;
}
