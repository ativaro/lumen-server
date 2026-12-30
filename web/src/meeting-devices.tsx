// One device choice at the door and in the room. Device IDs are local to this browser and origin.
import { useEffect, useRef, useState, type RefObject } from "react";
import { Track, type Room } from "livekit-client";
import { tr } from "./i18n";
import { inTurn } from "./refresh-queue";

export const media = (wanted: MediaStreamConstraints) => navigator.mediaDevices?.getUserMedia(wanted) ?? Promise.reject(new Error("no media devices"));
export const stop = (stream?: MediaStream) => stream?.getTracks().forEach(track => track.stop());

const kinds = [
  ["audioinput", "Mikrofon", "Kein Mikrofon verfügbar.", "Mikrofon gewechselt – {0}."],
  ["videoinput", "Kamera", "Keine Kamera verfügbar.", "Kamera gewechselt – {0}."],
  ["audiooutput", "Lautsprecher", "Kein Lautsprecher verfügbar.", "Lautsprecher gewechselt – {0}."],
] as const;
type Choice = Partial<Record<MediaDeviceKind, string>>;
const key = (kind: MediaDeviceKind) => "lumen-meeting-" + kind;
const outputs = () => "setSinkId" in HTMLMediaElement.prototype;
const options = (devices: MediaDeviceInfo[], kind: MediaDeviceKind) => devices.filter(row => row.kind === kind && row.deviceId);
function saved() {
  const ids: Choice = {};
  try {
    for (const [kind] of kinds) {
      const id = localStorage.getItem(key(kind));
      if (id && (kind !== "audiooutput" || outputs())) ids[kind] = id;
    }
  } catch { /* This browser keeps nothing. */ }
  return ids;
}

export function useDevices(room: RefObject<Room | null>, inside: boolean) {
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [chosen, setChosen] = useState(saved);
  const [error, setError] = useState("");
  const [changes, setChanges] = useState<Choice>({});
  const [switching] = useState(inTurn);
  // The headset key and hold-to-talk stay wired through a change.
  const active = useRef(chosen), previous = useRef<MediaDeviceInfo[]>([]);
  const device = (kind: MediaDeviceKind) => {
    const deviceId = active.current[kind];
    return deviceId ? { deviceId } : undefined;
  };
  const select = (kind: MediaDeviceKind, id?: string) => {
    active.current = { ...active.current, [kind]: id };
    setChosen(active.current);
  };
  const failed = () => setError(tr("Das Gerät lässt sich nicht auswählen. Wähle ein anderes Gerät."));
  const switchTo = async (kind: MediaDeviceKind, id: string, live: Room | null) => {
    if (live && live !== room.current) return false;
    if (live && !await live.switchActiveDevice(kind, id).catch(() => false)) return false;
    setError("");
    select(kind, id);
    return true;
  };
  const choose = (kind: MediaDeviceKind, id: string) => {
    const live = inside ? room.current : null;
    void switching(async () => {
      if (!await switchTo(kind, id, live)) return failed();
      setChanges(now => ({ ...now, [kind]: undefined }));
      try { localStorage.setItem(key(kind), id); } catch { /* The choice still applies here. */ }
    });
  };

  // A change is said for a while; what is missing stays said.
  const passing = (kind: MediaDeviceKind, text: string) => {
    setChanges(now => ({ ...now, [kind]: text }));
    setTimeout(() => setChanges(now => now[kind] === text ? { ...now, [kind]: undefined } : now), 8000);
  };

  // An ended capture may be muted by LiveKit when it cannot restart. Only restore one that was on when it ended, and
  // only with a device that is there then: later ones never switch a microphone or camera on by themselves.
  const resume = useRef(new Set<MediaDeviceKind>());
  const me = inside ? room.current?.localParticipant : undefined;
  const mic = me?.getTrackPublication(Track.Source.Microphone)?.track?.mediaStreamTrack;
  const cam = me?.getTrackPublication(Track.Source.Camera)?.track?.mediaStreamTrack;
  useEffect(() => {
    if (!me) { resume.current.clear(); return; }
    const ended = (event: Event) => {
      if (event.target === mic && me.isMicrophoneEnabled) resume.current.add("audioinput");
      if (event.target === cam && me.isCameraEnabled) resume.current.add("videoinput");
      list(true);
    };
    mic?.addEventListener("ended", ended);
    cam?.addEventListener("ended", ended);
    return () => { mic?.removeEventListener("ended", ended); cam?.removeEventListener("ended", ended); };
  }, [me, mic, cam]);

  // Compare whole inventories. LiveKit may already have switched the default, or the default's ID may have stayed
  // the same while its label changed. A temporary fallback never overwrites a preference for the next meeting.
  const list = (changed = false) => {
    const live = inside ? room.current : null;
    return switching(async () => {
      const rows = await navigator.mediaDevices?.enumerateDevices();
      if (!rows || live && live !== room.current) return;
      const before = previous.current;
      previous.current = rows;
      setDevices(rows);
      for (const [kind, label, missing, switched] of kinds) {
        if (kind === "audiooutput" && !outputs()) continue;
        const was = options(before, kind), found = options(rows, kind);
        const id = active.current[kind];
        const old = was.find(row => row.deviceId === id) ?? was[0];
        const same = found.find(row => row.deviceId === old?.deviceId);
        if (!changed) {
          if (id && found.length && !found.some(row => row.deviceId === id)) select(kind);
          continue;
        }
        if (!found.length) {
          resume.current.delete(kind);
          if (old) setChanges(now => ({ ...now, [kind]: tr(missing) }));
          continue;
        }
        const restoring = resume.current.has(kind);
        if (!restoring && (same && (!old.label || old.label === same.label) || !old && !id)) {
          const added = found.find(row => !was.some(prior => prior.deviceId === row.deviceId));
          const ready = (row: MediaDeviceInfo) => tr("{0} ist verfügbar.").replace("{0}", () => row.label || tr(label));
          if (added) passing(kind, ready(added));
          else {
            // Only what is said of a device that has just gone goes with it.
            const gone = was.filter(row => !found.some(left => left.deviceId === row.deviceId)).map(ready);
            setChanges(now => gone.includes(now[kind] ?? "") ? { ...now, [kind]: undefined } : now);
          }
          continue;
        }
        // The first listed device can be busy. Prefer a working switch already made by the browser or LiveKit.
        const current = live?.getActiveDevice(kind);
        let next = !restoring && found.find(row => row.deviceId === current);
        if (next) select(kind, next.deviceId);
        else {
          for (const row of found) {
            if (await switchTo(kind, row.deviceId, live)) { next = row; break; }
          }
          if (!next) { resume.current.delete(kind); failed(); continue; }
        }
        if (resume.current.delete(kind) && live && live === room.current) {
          const own = live.localParticipant;
          if (kind === "audioinput" && !own.isMicrophoneEnabled) await own.setMicrophoneEnabled(true, device(kind)).catch(failed);
          if (kind === "videoinput" && !own.isCameraEnabled) await own.setCameraEnabled(true, device(kind)).catch(failed);
        }
        const name = next.label || tr(label);
        passing(kind, tr(switched).replace("{0}", () => name));
      }
    });
  };
  useEffect(() => {
    list();
    const update = () => list(true);
    navigator.mediaDevices?.addEventListener("devicechange", update);
    return () => navigator.mediaDevices?.removeEventListener("devicechange", update);
  }, [inside]);
  // Some browsers return a blank camera ID until permission is granted. Ask only on an explicit click and
  // never publish this temporary stream into the room.
  const cameras = async () => {
    const stream = await media({ video: true }).catch(() => undefined);
    if (!stream) return setError(tr("Die Kamera lässt sich nicht öffnen. Prüfe den Kamerazugriff im Browser."));
    setError("");
    try { await list(); } finally { stop(stream); }
  };
  const status = Object.values(changes).filter(Boolean).join(" ");
  const fields = <div className="mt-devices">
    {kinds.map(([kind, label]) => {
      const found = options(devices, kind);
      if (kind === "audiooutput" && !outputs()) return <p className="mt-hint" key={kind}>{tr("Den Lautsprecher wählst du in den Systemeinstellungen.")}</p>;
      if (kind === "videoinput" && !found.length && devices.some(row => row.kind === kind))
        return <button key={kind} type="button" onClick={() => void cameras()}>{tr("Kamera kurz für die Auswahl öffnen")}</button>;
      // Nothing listed is no proof that nothing is there (blocked, or not allowed yet): no field, and no claim.
      return found.length > 0 && <label key={kind}>{tr(label)}<select value={chosen[kind] ?? found[0].deviceId} onChange={event => choose(kind, event.target.value)}>
        {found.map(row => <option key={row.deviceId} value={row.deviceId}>{row.label || tr(label)}</option>)}
      </select></label>;
    })}
    {status && <p role="status">{status}</p>}
    {error && <p className="mt-error" role="alert">{error}</p>}
  </div>;
  return { fields, status, resume, error, failed, list, device, switching, micId: chosen.audioinput, camId: chosen.videoinput };
}
