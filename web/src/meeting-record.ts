import { accountFetch } from "./account-request.ts";
// The recording of a meeting, made on the page of who records: the picture is drawn here from the tracks of the room
// (what is shared, else who speaks), everyone's sound is mixed, and the pieces go to the server while it runs
// (rust/src/meeting_recording.rs). Only what is not yet handed in waits here: with a line that keeps up, nothing grows
// with the length of the meeting.
import { RoomEvent, Track, type Participant, type RemoteVideoTrack, type Room } from "livekit-client";
import { api, csrf } from "./api";
import { tr } from "./i18n";

/** What one piece may hold, as the server takes it. */
const CHUNK = 4 * 1024 * 1024;
// MP4 first: it plays on every device of the chat.
const kinds = ["video/mp4;codecs=avc1.4d002a,mp4a.40.2", "video/mp4;codecs=avc1.4d002a,opus", "video/webm;codecs=vp8,opus", "video/webm"];

/** The type this browser records a meeting in; none where it cannot, and then there is nothing to press. */
export const recordingKind = () => typeof MediaRecorder === "function" && typeof AudioContext === "function" && "captureStream" in HTMLCanvasElement.prototype
  ? kinds.find(kind => MediaRecorder.isTypeSupported(kind)) : undefined;

/** LiveKit stops sending a picture that nobody sees, and in a tab that is hidden nobody does: this stands for someone
 *  who sees it (as a picture in a picture would), for as long as the recording needs it. */
const viewer = (width: number, height: number) => ({ element: {}, width: () => width, height: () => height, visible: true, pictureInPicture: true,
  visibilityChangedAt: 0, observe: () => undefined, stopObserving: () => undefined }) as unknown as Parameters<RemoteVideoTrack["observeElementInfo"]>[0];

/** How a recording that is over ended up: in the chat, safe on the server until it can be filed, or nowhere. */
export type Saved = "chat" | "waits" | "none";

/** Records `room` until the answered function is called or the room is left. `over` hears it once, with the reason
 *  where it ended on its own and what becomes of it; until that is known, the browser asks before the page closes.
 *  Throws where the server does not take the recording; then nothing was recorded. */
export async function record(room: Room, meeting: string, title: string, over: (problem: string | undefined, saved: Promise<Saved>) => void) {
  const kind = recordingKind()!;
  // Before the first await: a browser starts sound only from a click.
  const audio = new AudioContext(), mixed = audio.createMediaStreamDestination();
  void audio.resume();
  const path = `/meetings/${meeting}/recording/${crypto.randomUUID()}`;
  const file = `${tr("Aufnahme")} ${title} ${new Date().toLocaleString("sv-SE").replace(/:/g, ".")}`.replace(/[\\/\p{Cc}]/gu, " ").slice(0, 180)
    + (kind.startsWith("video/mp4") ? ".mp4" : ".webm");
  const announce = () => api(path, { name: file, kind });
  try { await announce(); } catch (error) { void audio.close(); throw error; }
  // While it runs and until it is saved, closing the page would lose what is only here: the browser warns in its own
  // words.
  const hold = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };

  const canvas = Object.assign(document.createElement("canvas"), { width: 1280, height: 720 });
  const paint = canvas.getContext("2d")!;
  const video = Object.assign(document.createElement("video"), { muted: true, playsInline: true });
  const sounds = new Map<MediaStreamTrack, MediaStreamAudioSourceNode>();
  // The one picture of the room that is drawn: only it counts as seen, so no other is loaded for the recording.
  let watched: { track: RemoteVideoTrack; info: ReturnType<typeof viewer> } | undefined;
  const watch = (track?: RemoteVideoTrack, screen?: boolean) => {
    if (watched?.track === track) return;
    watched?.track.stopObservingElementInfo(watched.info);
    watched = track && { track, info: screen ? viewer(1920, 1080) : viewer(640, 360) };
    watched?.track.observeElementInfo(watched.info);
  };
  let speaker: Participant | undefined;

  function draw() {
    const people: Participant[] = [room.localParticipant, ...room.remoteParticipants.values()];
    // Everyone's sound as it is now: who comes, goes, mutes or changes the microphone is taken up here.
    const heard = new Set(people.flatMap(person => [Track.Source.Microphone, Track.Source.ScreenShareAudio].flatMap(source => {
      const publication = person.getTrackPublication(source);
      return publication?.track && !publication.isMuted ? [publication.track.mediaStreamTrack] : [];
    })));
    for (const [track, node] of sounds) if (!heard.has(track)) { node.disconnect(); sounds.delete(track); }
    for (const track of heard) if (!sounds.has(track)) {
      const node = audio.createMediaStreamSource(new MediaStream([track]));
      node.connect(mixed);
      sounds.set(track, node);
    }
    const sharer = people.find(person => person.isScreenShareEnabled && person.getTrackPublication(Track.Source.ScreenShare)?.track);
    speaker = room.activeSpeakers[0] ?? (speaker && people.includes(speaker) ? speaker : people[1] ?? people[0]);
    const shown = sharer ?? speaker;
    const publication = shown.getTrackPublication(sharer ? Track.Source.ScreenShare : Track.Source.Camera);
    const track = publication && !publication.isMuted ? publication.track?.mediaStreamTrack : undefined;
    watch(track && shown !== room.localParticipant ? publication!.track as RemoteVideoTrack : undefined, !!sharer);
    if (track && (video.srcObject as MediaStream | null)?.getVideoTracks()[0] !== track) {
      video.srcObject = new MediaStream([track]);
      void video.play().catch(() => undefined);
    }
    // The first frame of a new source is on its way: the last picture stays until then.
    if (track && !video.videoWidth) return;
    const name = shown.name || tr("Gast");
    paint.fillStyle = "#0b0d10";
    paint.fillRect(0, 0, canvas.width, canvas.height);
    paint.textAlign = "center"; paint.textBaseline = "middle";
    if (track) {
      const scale = Math.min(canvas.width / video.videoWidth, canvas.height / video.videoHeight);
      const width = video.videoWidth * scale, height = video.videoHeight * scale;
      paint.drawImage(video, (canvas.width - width) / 2, (canvas.height - height) / 2, width, height);
    } else {
      paint.strokeStyle = "#9ad1ff"; paint.lineWidth = 3;
      paint.beginPath(); paint.arc(640, 360, 110, 0, 2 * Math.PI); paint.stroke();
      paint.fillStyle = "#9ad1ff"; paint.font = "600 96px system-ui, sans-serif";
      paint.fillText([...name.trim()][0]?.toLocaleUpperCase() ?? "?", 640, 364);
    }
    const label = sharer ? tr("Bildschirm von {0}").replace("{0}", () => name) : name;
    paint.font = "24px system-ui, sans-serif"; paint.textAlign = "left";
    paint.fillStyle = "#000a"; paint.fillRect(16, canvas.height - 56, paint.measureText(label).width + 24, 40);
    paint.fillStyle = "#fff"; paint.fillText(label, 28, canvas.height - 36);
  }

  draw();
  const stream = new MediaStream([...canvas.captureStream(15).getVideoTracks(), ...mixed.stream.getAudioTracks()]);
  // A key frame every two seconds: an MP4 is handed in only from one key frame to the next, and with a picture that
  // hardly changes a browser waits many seconds for one of its own. It also lets the finished file be wound finely.
  const recorder = new MediaRecorder(stream, { mimeType: kind, videoBitsPerSecond: 1_000_000, audioBitsPerSecond: 96_000,
    videoKeyFrameIntervalDuration: 2000 } as MediaRecorderOptions);
  // A worker's clock: the page's own timers slow to once a second while the tab is hidden.
  const clock = new Worker(new URL("./meeting-record-clock.ts", import.meta.url), { type: "module" });
  clock.onmessage = draw;

  let offset = 0, sent = Promise.resolve(), stopped = false, lost = false;
  async function send(piece: Blob) {
    // The server takes a page that hands in nothing for a minute to be gone: until shortly before, it is tried again.
    for (const until = Date.now() + 45_000; !lost;) {
      let refused = "";
      try {
        const response = await accountFetch(`/api${path}?offset=${offset}`, { method: "PUT", body: piece, signal: AbortSignal.timeout(30_000),
          headers: { "Content-Type": "application/octet-stream", "X-Lumen-CSRF": csrf } });
        if (response.ok) { offset += piece.size; return; }
        // What the server will not take now, it will not take later.
        if (response.status < 500 && response.status !== 429) refused = (await response.json().catch(() => ({}))).detail ?? "";
        if (response.status === 507) refused ||= "Der Server kann gerade nicht mehr speichern, die Aufnahme ist beendet. Was bis dahin da war, wird gesichert.";
      } catch { /* no connection: tried again */ }
      if (refused || Date.now() > until) { lost = true; stop(tr(refused || "Die Aufnahme ließ sich nicht weiter hochladen. Was bis dahin da war, wird gesichert.")); return; }
      await new Promise(next => setTimeout(next, 2000));
    }
  }
  // with a line slower than the recording (about 1.1 Mbit/s at most) the pieces wait here as blobs, which the
  // browser may lay on disk; a bound, or a lower rate chosen at the start, would be the next step.
  recorder.ondataavailable = ({ data }) => {
    if (data.size) sent = sent.then(async () => { for (let from = 0; from < data.size; from += CHUNK) await send(data.slice(from, from + CHUNK)); });
  };
  async function finish(): Promise<Saved> {
    void audio.close();
    stream.getTracks().forEach(track => track.stop());
    video.srcObject = null;
    watch();
    // The server files it by itself; the page asks until it lies in the chat. No answer means later.
    for (;;) {
      const answer = await api<{ state: Saved | "saving" }>(`${path}/finish`, {})
        .catch((error: { status?: number }) => error.status === 401 || error.status === 403 ? { state: "none" as const } : undefined);
      if (answer && answer.state !== "saving") {
        removeEventListener("beforeunload", hold);
        return answer.state;
      }
      await new Promise(next => setTimeout(next, 2000));
    }
  }
  const left = () => stop();
  const again = () => void announce().catch(error => stop((error as Error).message));
  function stop(problem?: string) {
    if (stopped) return;
    stopped = true;
    room.off(RoomEvent.Disconnected, left).off(RoomEvent.Reconnected, again);
    clock.terminate();
    over(problem, new Promise<Saved>(done => {
      const save = () => void sent.then(finish).then(done);
      // The last piece comes to `ondataavailable` before this.
      recorder.onstop = save;
      if (recorder.state === "inactive") save(); else recorder.stop();
    }));
  }
  room.on(RoomEvent.Disconnected, left).on(RoomEvent.Reconnected, again);
  recorder.onerror = () => stop(tr("Der Browser konnte nicht weiter aufnehmen."));
  // Small pieces: what is lost with a browser that dies is what has not been handed in yet.
  recorder.start(2000);
  addEventListener("beforeunload", hold);
  // Left while the server was asked.
  if (room.state === "disconnected") stop();
  return () => stop();
}
