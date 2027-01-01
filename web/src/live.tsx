// Talking live: the microphone goes over WebRTC straight to the provider, the server opens that session (POST
// /api/live), and a narrow bar stands above the input. The voice is only ear and mouth: what she asks goes out like a
// typed turn or message, and what Lumen answers goes back to be spoken. Nothing here allows anything: a run that waits
// for her shows its card, and only that card decides. What the provider's events mean stands in live-openai.ts.
import { useEffect, useRef, useState } from "react";
import { AudioLines, Mic, MicOff, X } from "lucide-react";
import { accountSignal } from "./account-request.ts";
import { api, isHers, isWoken, sayToRun, startTurn, takesWords, turnBody, waitsForPart, type Task } from "./api";
import { isDesktopPresentation, isMobilePresentation } from "./app-routes";
import type { Attachment } from "./context-picker";
import { locale, tr } from "./i18n";
import { heard, say, step, type Hand, type Heard } from "./live-openai.ts";
import { priced, type LiveConnection } from "./live-setup";
import { LumenHalo } from "./lumen-halo";
import { originOf } from "./provider-options";
import { noAnswer } from "./signed-in";
import { undecided } from "./task-steps";

/** What the conversation page gives a session: the turn it shows, and where what was said lands. */
export type LivePage = {
  task: Task | null;
  /** A turn of hers was made or added to by voice; `attached`: what stood in the input went along. */
  turn: (task: Task, attached: boolean) => void;
};
/** With what stands in the input, as a typed turn takes it. */
type Input = LivePage & { attachments: Attachment[]; persona: string; draft: (words: string) => void };
type View = {
  stage: "connecting" | "on" | "ended";
  heard: Heard;
  muted: boolean;
  /** The browser would not play by itself. */
  silent: boolean;
  since: number;
  /** Lumen works on something she asked by voice, or her words are on their way. */
  working: boolean;
  asking: boolean;
  /** Something she asked still runs, or its answer was not read. */
  open: boolean;
  why: string;
  message: string;
  /** What the page says where the last words were not taken. */
  refused: string;
};

const over = (task: Task) => ["completed", "failed", "cancelled", "interrupted"].includes(task.state);
const asks = () => tr("Lumen wartet auf deine Entscheidung. Die Frage steht auf dem Bildschirm; ein gesprochenes Ja erlaubt nichts.");
/** The one session of this browser: a second one would be billed as well. Its release, or null where another tab holds it. */
const hold = () => new Promise<(() => void) | null>(taken => {
  if (!navigator.locks) return taken(() => {});
  void navigator.locks.request("lumen-live", { ifAvailable: true },
    lock => lock ? new Promise<void>(release => taken(release)) : taken(null));
});
/** The last session until its connection is closed. */
let closing: Promise<void> = Promise.resolve();
let appends = 0;

/** One session, outside React: it ends and hands over what is under way also when the page is gone. */
function talk(input: () => Input, show: (view: View) => void) {
  const first = input().task, account = accountSignal(), audio = new Audio();
  audio.autoplay = true;
  let state = heard(), tip = first, conversation = first?.conversation_id;
  let view: View = { stage: "connecting", heard: state, muted: false, silent: false, since: 0, working: false, asking: false, open: false, why: "", message: "", refused: "" };
  let pc: RTCPeerConnection | undefined, channel: RTCDataChannel | undefined, stream: MediaStream | undefined;
  let release: (() => void) | null = null, gone = false, draining = false;
  /** The tasks that carry what she asked by voice, each with the delegation its answer goes back under. */
  const ours = new Map<string, string>(), done = new Set<string>(), told = new Map<string, number>();
  /** Messages added to a run that works: one it did not read becomes the next turn. */
  const added: { key: string; task: string; text: string }[] = [];
  const queue: (Hand & { after?: { id: string; key: string } })[] = [];
  const ended = () => view.stage === "ended";

  function change(patch: Partial<View> = {}) {
    const mine = tip && ours.has(tip.id) ? tip : null;
    view = { ...view, ...patch, heard: state, working: draining || !!mine && !over(mine),
      asking: mine?.state === "waiting_approval" && !waitsForPart(mine),
      open: draining || state.reading === "unread" || [...ours.keys()].some(id => !done.has(id)) };
    if (!gone) show(view);
  }
  const post = (message: object) => { if (channel?.readyState === "open") channel.send(JSON.stringify(message)); };
  const tellMuted = () => post({ type: view.muted ? "session.input_audio.mute" : "session.input_audio.unmute", event_id: `lumen-${++appends}` });
  function announce(delegation: string, text: string, result: boolean) {
    if (ended()) return;
    const at = ++appends, out = say(state, delegation, text, result, part => `lumen-${at}-${part}`);
    state = out.state;
    out.send.forEach(post);
    change();
  }
  function receive(data: string) {
    let event;
    try { event = JSON.parse(data); } catch { return; }
    const next = step(state, event, performance.now());
    state = next.state;
    next.send?.forEach(post);
    if (next.hand) { queue.push(next.hand); void drain(); }
    change();
    if (state.ended) end(state.ended);
  }

  const read = (id: string) => void api<Task>("/tasks/" + id).then(task => { if (!ended()) follow(task); }, () => {});
  function newest(task: Task) {
    const before = tip;
    tip = task;
    conversation ??= task.conversation_id;
    // A turn the conversation went past before its end was seen here: it is read once.
    if (before && before.id !== task.id && ours.has(before.id) && !done.has(before.id)) read(before.id);
  }
  /** What became of a turn that carries her words: a question, a failure or the answer goes back to the voice. */
  function follow(task: Task) {
    if (!ours.has(task.id)) {
      // The turn Lumen wakes with after her click belongs to the same order.
      const before = task.parent_id && ours.get(task.parent_id);
      if (!before || !isWoken(task)) return;
      ours.set(task.id, before);
    }
    const delegation = ours.get(task.id)!;
    if (task.state === "waiting_approval" && !waitsForPart(task) && told.get(task.id) !== task.revision) {
      told.set(task.id, task.revision);
      announce(delegation, asks(), false);
    }
    if (!over(task) || done.has(task.id)) return change();
    const mine = added.filter(message => message.task === task.id);
    // A row of a list says nothing of what was read.
    if (mine.length && !task.said) return read(task.id);
    done.add(task.id);
    if (task.state === "completed") {
      // The first it did not read becomes the next turn, the others go to that one.
      mine.filter(message => !task.said!.find(said => said.key === message.key)?.read).forEach((message, index) =>
        queue.push({ delegation, text: message.text, ...(index ? {} : { after: { id: task.id, key: message.key } }) }));
      if (task.result) announce(delegation, task.result, true);
      void undecided(task.id).then(held => { if (held) announce(delegation, asks(), false); }, () => {});
      void drain();
    } else if (task.state === "cancelled") announce(delegation, tr("Der Auftrag wurde abgebrochen."), false);
    else announce(delegation, tr("Der Auftrag ist fehlgeschlagen.") + (task.error ? " " + tr(task.error) : ""), true);
    change();
  }

  /** Her words become what typing them would: a message to the run that works, else the next turn. */
  async function hand(item: (typeof queue)[number]) {
    const key = item.after?.key ?? crypto.randomUUID();
    let next!: Task, message = false, attached = false;
    async function send(again: boolean, turn = tip): Promise<void> {
      message = attached = false;
      try {
        // A message the run did not read: the very same request as „resend“ at the conversation.
        if (item.after) next = await startTurn({ prompt: item.text, parent_id: item.after.id }, key);
        else if (turn && takesWords(turn)) {
          try {
            next = await sayToRun(turn.id, item.text, key);
            message = true;
          } catch (error) {
            if ((error as { status?: number }).status !== 409) throw error;
            // The run takes no word any more.
            next = await startTurn({ prompt: item.text, parent_id: turn.id }, key);
          }
        } else {
          const { attachments, persona } = input();
          next = await startTurn(turnBody(item.text, attachments, turn?.id, persona), key);
          attached = attachments.length > 0;
        }
      } catch (error) {
        // Without an answer it may have arrived: the same key again at the same turn is the same message.
        if (again && noAnswer(error)) return send(false, turn);
        // The conversation went on elsewhere: its newest turn is the one to follow.
        if (again && (error as { status?: number }).status === 409 && !item.after && turn?.conversation_id) {
          newest(await api<Task>("/conversations/" + turn.conversation_id));
          return send(false);
        }
        throw error;
      }
    }
    try {
      await send(true);
    } catch (error) {
      if (!gone) input().draft(item.text);
      const refused = noAnswer(error)
        ? tr("Lumen hat nicht geantwortet. Vielleicht ist das Gesagte angekommen: Sieh im Gespräch nach, bevor du es aus dem Eingabefeld sendest.")
        : tr("Das Gesagte wurde nicht an Lumen übergeben. Es steht in deinem Eingabefeld.") + " " + (error as Error).message;
      change({ refused });
      announce(item.delegation, refused, false);
      return;
    }
    ours.set(next.id, item.delegation);
    if (message) {
      added.push({ key, task: next.id, text: item.text });
      // The run ended, and its end was handled, before this answer came: what it did not read becomes the next turn.
      if (done.has(next.id) && next.state === "completed" && !next.said?.find(said => said.key === key)?.read)
        queue.push({ delegation: item.delegation, text: item.text, after: { id: next.id, key } });
    }
    newest(next);
    if (!gone) input().turn(next, attached);
    change({ refused: "" });
    follow(next);
  }
  /** One after another: a second delegation waits until the first has its turn. */
  async function drain() {
    if (draining || !queue.length) return;
    draining = true;
    change();
    while (queue.length) {
      const item = queue.shift()!;
      // Fragments of one sentence that arrived meanwhile go together.
      while (!item.after && queue[0]?.delegation === item.delegation && !queue[0].after) item.text += queue.shift()!.text;
      if (item.text.trim()) await hand({ ...item, text: item.text.trim() });
    }
    draining = false;
    change();
  }

  /** The microphone is off at once; the connection stays until the provider has said its last word. */
  function end(why: string, message = "") {
    if (ended()) return;
    stream?.getTracks().forEach(track => track.stop());
    audio.pause();
    audio.srcObject = null;
    removeEventListener("pagehide", away);
    account.removeEventListener("abort", away);
    const open = channel, peer = pc;
    const close = () => {
      if (open) open.onmessage = open.onclose = null;
      if (peer) peer.onconnectionstatechange = null;
      peer?.close();
      release?.();
      release = null;
    };
    // A lost connection takes no last word.
    if (open?.readyState === "open" && !state.ended && why !== "lost") {
      open.send(JSON.stringify({ type: "session.close" }));
      closing = new Promise(resolve => {
        // 15 seconds: as long as OpenAI's own example waits for `session.closed`.
        const timer = setTimeout(finish, 15000);
        function finish() { clearTimeout(timer); close(); resolve(); }
        open.onmessage = event => { if (String(event.data).includes('"session.closed"')) finish(); };
        open.onclose = finish;
      });
    } else close();
    change({ stage: "ended", why, message, refused: why === "user" ? "" : view.refused });
  }
  /** Leaving the page or signing out. Shown all the same: a page the browser brings back has no bar then. */
  const away = () => end("gone");
  /** This conversation's input is gone: the bar goes with the session, and nothing more is shown or put into it. */
  function leave() {
    end("gone");
    gone = true;
  }

  async function connect() {
    addEventListener("pagehide", away);
    account.addEventListener("abort", away);
    change();
    await closing;
    const held = await hold();
    if (!held) return end("busy");
    if (ended()) return held();
    release = held;
    try {
      // The microphone first: refused, no session is opened and nothing billed.
      const microphone = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      if (ended()) return microphone.getTracks().forEach(track => track.stop());
      stream = microphone;
      // She may have muted while the browser asked for the microphone.
      microphone.getAudioTracks().forEach(track => { track.enabled = !view.muted; });
      const peer = pc = new RTCPeerConnection();
      peer.ontrack = event => {
        audio.srcObject = event.streams[0];
        void audio.play().catch(() => { if (!ended()) change({ silent: true }); });
      };
      // No quiet second try: a connection that is lost ends the session.
      peer.onconnectionstatechange = () => { if (["failed", "closed"].includes(peer.connectionState)) end("lost"); };
      for (const track of microphone.getTracks()) {
        peer.addTrack(track, microphone);
        track.addEventListener("ended", () => end("unplugged"));
      }
      channel = peer.createDataChannel("oai-events");
      channel.onopen = () => { if (view.muted) tellMuted(); change({ stage: "on", since: Date.now() }); };
      channel.onmessage = event => receive(event.data);
      channel.onclose = () => end("lost");
      await peer.setLocalDescription(await peer.createOffer());
      // The offer goes with its addresses; OpenAI's example waits up to 10 seconds for them.
      await new Promise<void>(resolve => {
        if (peer.iceGatheringState === "complete") return resolve();
        const timer = setTimeout(resolve, 10000);
        peer.addEventListener("icegatheringstatechange", () => {
          if (peer.iceGatheringState === "complete") { clearTimeout(timer); resolve(); }
        });
      });
      if (ended()) return;
      const answer = await api<{ sdp: string }>("/live",
        { sdp: peer.localDescription!.sdp, ...(tip ? { parent_id: tip.id } : {}) }, "POST", account, { wait: 45000 });
      if (ended()) return;
      await peer.setRemoteDescription({ type: "answer", sdp: answer.sdp });
    } catch (error) {
      const { name, message } = error as Error;
      end(name === "NotAllowedError" ? "mic" : "failed", name === "NotFoundError" ? tr("Kein Mikrofon gefunden.") : message);
    }
  }

  void connect();
  return {
    end,
    leave,
    /** The turn the page shows now. */
    task(next: Task | null) {
      if (ended()) return;
      if (conversation && next?.conversation_id !== conversation) return leave();
      if (next) { newest(next); follow(next); }
      change();
    },
    mute(muted: boolean) {
      stream?.getAudioTracks().forEach(track => { track.enabled = !muted; });
      change({ muted });
      tellMuted();
    },
    play() { void audio.play().then(() => change({ silent: false }), () => {}); },
  };
}

const reason = (view: View) => view.why === "mic" ? tr("Mikrofonzugriff abgelehnt. Bitte die Browserberechtigung prüfen.")
  : view.why === "user" ? tr("Live reden ist beendet.")
  : view.why === "busy" ? tr("Live reden läuft schon in einem anderen Fenster.")
  : view.why === "unplugged" ? tr("Das Mikrofon ist nicht mehr da.")
  : view.why === "shared" ? tr("Live reden geht nur in deinen eigenen Gesprächen, die niemand sonst liest.")
  : view.why === "expired" ? tr("Die Sitzung hat ihre Höchstdauer erreicht.")
  : view.why === "content" ? tr("Der Anbieter der Stimme hat die Sitzung beendet.")
  : view.message || tr("Die Sprachverbindung ist abgebrochen.");

/** The button beside the input and the bar above it, for her own conversation that nobody else reads. Without `page`
 *  (another app is shown) a session ends. `dictating`: the microphone is Diktieren's. */
export function useLive(page: Input | undefined, dictating: boolean) {
  const [connection, setConnection] = useState<LiveConnection | null>(null);
  const [view, setView] = useState<View | null>(null);
  const [, tick] = useState(0);
  const session = useRef<ReturnType<typeof talk> | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const latest = useRef(page);
  if (page) latest.current = page;
  const here = !!page, task = page?.task ?? null;
  useEffect(() => {
    // The server opens a session for her signed-in browser only.
    if (!here || isDesktopPresentation() || isMobilePresentation()) return;
    let alive = true;
    void api<{ live?: LiveConnection }>("/provider").then(value => { if (alive) setConnection(value.live ?? null); }, () => {});
    return () => {
      alive = false;
      session.current?.leave();
      session.current = null;
      setView(null);
    };
  }, [here]);
  // Others read along: no key, and a session under way ends, as the server would not open one here. Decided before the
  // turn is looked at, so that nothing of it goes to the voice.
  const shared = !!task && (!isHers(task) || !!task.project_context || !!task.read_by_chat);
  useEffect(() => {
    if (!here) return;
    if (shared) session.current?.end("shared");
    else session.current?.task(task);
  }, [here, task, shared]);
  const on = !!view && view.stage !== "ended";
  useEffect(() => {
    if (!on) return;
    // The clock of the session, and of the voice's words.
    const timer = setInterval(() => tick(count => count + 1), 500);
    return () => clearInterval(timer);
  }, [on]);

  const own = !task || !shared && task.read_by_chat === false;
  const usable = here && own && !!connection?.configured && connection.consent && connection.address_approved === true
    && !!navigator.mediaDevices?.getUserMedia && typeof RTCPeerConnection === "function";
  const end = () => {
    session.current?.end("user");
    button.current?.focus();
  };
  const start = () => {
    session.current?.leave();
    session.current = talk(() => latest.current!, setView);
  };
  const control = (usable || on) && <button ref={button} type="button" className="composer-tool live-button"
    aria-label={tr("Live reden")} title={tr("Live reden")} aria-pressed={on} disabled={!on && dictating}
    onClick={() => on ? end() : start()}><AudioLines size={20}/></button>;

  // After her own ending only words that did not get through bring the bar back.
  if (!view || view.why === "user" && !view.refused || view.why === "gone") return { on, button: control, bar: null };
  const { heard } = view;
  const seconds = Math.max(heard.seconds, view.since ? (Date.now() - view.since) / 1000 : 0);
  const clock = `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
  // OpenAI's list price, the active rate for every second (standby is cheaper); 15 seconds are billed at least.
  const cost = connection?.provider === "openai" && !connection.base_url && priced.includes(connection.model.replace(/^openai\//, ""))
    ? tr("höchstens etwa {0} US-Dollar (Listenpreis vom 01.01.2027)").replace("{0}",
      (Math.max(15, seconds) * 0.05 / 60).toLocaleString(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }))
    : "";
  const speaking = heard.speaksUntil > performance.now();
  const status = !on ? reason(view)
    : view.stage === "connecting" ? tr("Verbinden …")
    : view.asking ? tr("Lumen wartet auf deine Entscheidung.")
    : speaking ? tr("Lumen spricht")
    : view.working ? tr("Lumen arbeitet")
    : view.muted ? tr("Mikrofon ist stumm")
    : heard.paused ? tr("Pausiert. Sprich, um weiterzumachen.")
    : tr("Lumen hört zu");
  const notes = [
    view.refused,
    heard.reading === "unread" && tr("Die Antwort steht im Gespräch. Vorgelesen wurde sie noch nicht."),
    heard.reading === "failed" && tr("Die Antwort steht im Gespräch. Sie konnte nicht vorgelesen werden."),
    heard.reading === "read" && heard.long && tr("Die ganze Antwort steht im Gespräch."),
    on && heard.error && tr("Der Anbieter der Stimme meldet einen Fehler."),
    !on && view.open && tr("Laufende Aufträge laufen weiter; die Antworten stehen im Gespräch."),
  ].filter(Boolean) as string[];
  const bar = <section className="live-bar" aria-label={tr("Live reden")}>
    <div className="live-head">
      <LumenHalo active={on && (view.working || speaking) && !view.asking}/>
      <p className={on ? "live-state" : "live-state error"} role="status">{status}</p>
      {on && <span className="live-time">{clock}{cost && " · " + cost}</span>}
      <span className="live-actions">
        {on ? <>
          <button type="button" aria-pressed={view.muted} onClick={() => session.current?.mute(!view.muted)}>
            {view.muted ? <MicOff size={16}/> : <Mic size={16}/>}{tr("Stumm")}
          </button>
          <button type="button" onClick={end}><X size={16}/>{tr("Beenden")}</button>
        </> : <button type="button" aria-label={tr("Schließen")} onClick={() => setView(null)}><X size={16}/></button>}
      </span>
    </div>
    {/* The words are read along, not announced one by one. */}
    {on && heard.captions.map(caption => <p key={caption.who} className="live-caption">
      <strong>{caption.who === "person" ? tr("Du") : "Lumen"}:</strong> {caption.text.length > 200 ? "…" + caption.text.slice(-200) : caption.text}
    </p>)}
    {on && <p className="live-note">{tr("Ton und vorgelesene Antworten gehen an {0}.").replace("{0}",
      () => connection?.base_url ? originOf(connection.base_url) || connection.base_url : "OpenAI")}</p>}
    {notes.map(note => <p key={note} className="live-note" role="status">{note}</p>)}
    {on && view.silent && <button type="button" onClick={() => session.current?.play()}>{tr("Antwort abspielen")}</button>}
  </section>;
  return { on, button: control, bar };
}
