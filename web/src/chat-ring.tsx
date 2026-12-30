// A call: a meeting that began at once in one of my chats rings until I answer, at most as long as the server says
// (`ring`). It lives in the app's frame, so it rings on every page. In a desktop window the desktop rings itself.
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { askLumenIn } from "./chat-links";
import { tr } from "./i18n";
import { liveRefresh } from "./live-refresh";
import { refreshQueue } from "./refresh-queue";
import "./chat-ring.css";

type Call = { id: string; chat: string; ring: { seconds: number; from: string | null; group?: string; quiet?: boolean } | null };
const say = (text: string, value: string) => tr(text).replace("{0}", () => value);

export function ChatRing() {
  const [call, setCall] = useState<Call>();
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined, stop = () => {};
    const updates = refreshQueue(() => api<{ on: boolean; meetings: Call[] }>("/meetings").then(page => {
      // A server without meetings is asked once.
      if (!page.on) return stop();
      const found = page.meetings.find(row => row.ring);
      clearTimeout(timer); setCall(found);
      // Nothing arrives when the ringing is over: the page stops by itself.
      if (found) timer = setTimeout(() => setCall(undefined), found.ring!.seconds * 1000);
    }, () => undefined), 500);
    stop = liveRefresh(updates.request, 60000, kind => kind.startsWith("chat.") || kind.startsWith("notification."));
    updates.request();
    return () => { stop(); updates.dispose(); clearTimeout(timer); };
  }, []);
  // The tone, where the browser allows sound: not in her quiet time, and not into a meeting that is running here.
  useEffect(() => {
    if (!call || call.ring?.quiet || !navigator.userActivation?.hasBeenActive || document.querySelector(".mt")) return;
    const audio = new AudioContext();
    const tone = () => {
      const wave = audio.createOscillator(), loud = audio.createGain();
      wave.frequency.value = 660; loud.gain.value = .08;
      wave.connect(loud).connect(audio.destination);
      wave.start(); wave.stop(audio.currentTime + .4);
    };
    tone();
    const again = setInterval(tone, 2000);
    return () => { clearInterval(again); void audio.close(); };
  }, [call?.id]);
  // The keyboard comes to the card, but never from somebody typing (a frame, such as an app's preview or the text of a
  // mail, has keys of its own too) and never in her quiet time. In a call of two „Annehmen“ opens the microphone: there
  // the card itself takes the keyboard, so that a key pressed without looking answers nothing.
  const card = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!call?.ring || call.ring.quiet || document.activeElement?.closest("input, textarea, select, [contenteditable=true], iframe")) return;
    (call.ring.group ? card.current?.querySelector("button") : card.current)?.focus();
  }, [call?.id]);

  if (!call?.ring) return null;
  const { from, group } = call.ring, name = from ?? "Lumen";
  // Of two, „Annehmen“ leads straight into the room, and going in ends the ringing by itself (join). A group's leads to the
  // entrance: others may be talking there already, and a transcript may be running. Only „Ablehnen“ says no to the caller.
  const answer = (enter: boolean) => {
    setCall(undefined);
    const accept = enter && !group || undefined;
    if (!accept) void api(`/meetings/${call.id}/later`, group ? {} : { declined: true }).catch(() => undefined);
    if (enter) window.dispatchEvent(new CustomEvent("lumen-open", { detail: { page: "chat", jump: { kind: "chat", id: call.chat, meeting: call.id, accept } } }));
  };
  // „Später, Lumen sagt Bescheid“: the ringing ends, and the chat that rang asks Lumen this sentence beside itself, where
  // its answer, or why it could not be asked, shows. Lumen hears the meeting through a wake on its spoken lines.
  const tell = () => {
    answer(false);
    askLumenIn(call.chat, tr("Ich komme später. Sag mir Bescheid, wenn in dieser Besprechung mein Name fällt oder etwas entschieden wird, das mich betrifft."));
  };
  return <div key={call.id} ref={card} tabIndex={-1} className="ring" role="alertdialog" aria-labelledby="ring-who" aria-describedby="ring-where">
    <span className="ring-face" aria-hidden="true">{[...name][0]?.toLocaleUpperCase()}</span>
    <h2 id="ring-who">{say("{0} ruft an", name)}</h2>
    <p id="ring-where">{group ? say("Besprechung in {0}", group) : tr("Anruf")}</p>
    <div>
      <button type="button" className="primary" onClick={() => answer(true)}>{tr("Annehmen")}</button>
      <button type="button" className="secondary" onClick={() => answer(false)}>{tr(group ? "Später" : "Ablehnen")}</button>
      {group && <button type="button" className="secondary" onClick={tell}>{tr("Später, Lumen sagt Bescheid")}</button>}
    </div>
  </div>;
}
