// What the browser and the device bring for being in a meeting; where one of it is missing, nothing happens. With it:
// the steps of history that a meeting, a thread or a sheet leave behind without anything to show.
import { tr } from "./i18n";

/** The mark of the meeting she is in, 0 while she is in none. */
let step = 0;
let asking: ((event: PopStateEvent) => void) | undefined;
let closing: (() => void) | undefined;
/** Whether she stands on the step of the meeting with this mark itself. */
const own = (id: number) => history.state?.chMeeting === id && history.state.chThread === false && history.state.chRead === false
  && !history.state.chShared;

const nothing = () => false;
let shows = nothing, waits = nothing;
/** The Chat page says whether it shows a thread, and whether „Geteiltes“ waits behind the chat. Answers how to end
 *  that. */
export function tellShown(thread: typeof nothing, shared: typeof nothing) { shows = thread; waits = shared; return () => { shows = waits = nothing; }; }
/** A step that shows nothing of its own: a sheet's (every „Zurück“ and „Vorwärts“ closes it), a thread's without it or
 *  that of a list that no longer waits (neither comes back by itself), or that of a meeting that is over, which is the
 *  one below it once more. „Zurück“ and „Vorwärts“ pass over it. */
const empty = () => !!history.state?.chRead || (history.state?.chThread ? !shows()
  : history.state?.chShared ? !waits() : !step && !!history.state?.chMeeting && own(history.state.chMeeting));
// Which way the last step led, where the browser says (`navigation`); else it counts as back. Firefox leaves out the
// entry here or there while it declines a step.
const way = (globalThis as { navigation?: Navigation }).navigation;
let forth = false;
way?.addEventListener("currententrychange", event => { forth = (way.currentEntry?.index ?? -1) > (event.from?.index ?? Infinity); });

// A „Zurück“ or „Vorwärts“ that the page takes by itself is not one of hers.
let ours = false;
export const goBack = (to: "back" | "forward" = "back") => { ours = true; history[to](); };
let passing: ReturnType<typeof setTimeout> | undefined;
/** She stays where she was (a „no“ to leaving the page): the step is not passed over. Answers false. */
export const stays = () => { clearTimeout(passing); return false; };
/** Over a step that shows nothing. Where nothing lies ahead, „Vorwärts“ goes back. It is tried and not asked
 *  (`canGoForward`): Firefox can say no although a step lies there. */
function pass(on: boolean) {
  goBack(on ? "forward" : "back");
  if (on) passing = setTimeout(goBack, 300);
}
// Registered as the page loads and so before every other listener: what she declines, nobody else hears of. (The browser
// calls those of the window in this order, capture or not.)
addEventListener("popstate", event => {
  const hers = !ours;
  ours = false;
  // A step came: what waited for one is settled.
  clearTimeout(passing);
  asking?.(event);
  // Once all have read it: closing draws the page anew, and a listener made anew during the step would not hear it.
  if (hers && closing) setTimeout(closing);
  // Not while she is brought back after a „no“. The others still read it: they close what belongs to it. And a moment
  // later: what the page asks while reading it can still call this off.
  if (!event.cancelBubble && empty()) passing = setTimeout(pass, 0, forth);
});
// Reloaded while standing on one.
if (empty()) history.back();

/** Before anything takes her out of a meeting she is in: asked, always with this sentence. */
export const mayLeaveMeeting = () => !step || confirm(tr("Dabei verlässt du die Besprechung. Trotzdem weiter?"));

/** While she is in: „Zurück“ (key or swipe), reload and closing ask first. For „Zurück“ the meeting is a step of its
 *  own (the same page, marked), which back takes and nothing else. `leave` hangs up. Answers how to end this. */
export function holdMeeting(leave: () => void) {
  // Its own mark: what an earlier meeting left behind is not taken for this one.
  const id = Date.now(), mark = () => history.state?.chMeeting === id;
  // It does not take over the marks of the chat's own steps (thread, sheet): those stay below it, and the chat closes
  // them by itself instead of going back, which would ask about the meeting.
  history.pushState({ ...history.state, chMeeting: id, chThread: false, chRead: false, chShared: false }, "");
  step = id;
  const at: number = history.state.position ?? 0;
  // An event a page sends itself is nobody leaving: the chat window of Lumen Desktop probes for a draft with one.
  const stay = (event: BeforeUnloadEvent) => { if (!event.isTrusted) return; event.preventDefault(); event.returnValue = ""; };
  const end = () => { step = 0; asking = undefined; removeEventListener("beforeunload", stay); };
  let undoing = false;
  asking = event => {
    // The way back onto the step after a „no“ is nobody else's business either.
    if (mark()) { if (undoing) event.stopImmediatePropagation(); undoing = false; return; }
    const steps = 1 + at - (history.state?.position ?? at);
    if (mayLeaveMeeting()) { end(); leave(); return; }
    event.stopImmediatePropagation();
    undoing = true;
    history.go(steps);
  };
  addEventListener("beforeunload", stay);
  return end;
}

/** The meeting ended where she stands: its step goes too, so that the next „Zurück“ leads where she came from. */
export function dropMeetingStep() {
  if (step && own(step)) goBack();
  step = 0;
}
/** While the entrance or the end of a meeting covers the page: her „Zurück“ closes it, as its button does. Answers how to
 *  end this. */
export function holdClose(close: () => void) { closing = close; return () => { closing = undefined; }; }
/** Keeps the screen on until the answered function is called. The browser lets go when the page is not looked at, so
 *  it is asked again on return. */
export function holdScreen() {
  let lock: WakeLockSentinel | undefined, over = false;
  const hold = () => {
    if (document.visibilityState === "visible") void navigator.wakeLock?.request("screen").then(got => { if (over) void got.release(); else lock = got; }, () => undefined);
  };
  hold();
  document.addEventListener("visibilitychange", hold);
  return () => { over = true; document.removeEventListener("visibilitychange", hold); void lock?.release(); };
}

/** Wires the media keys for muting and hanging up, as far as the browser knows them. Answers how to free them. */
export function mediaKeys(keys: Record<"togglemicrophone" | "hangup", () => void>) {
  const set = (action: string, handler: (() => void) | null) => {
    try { navigator.mediaSession?.setActionHandler(action as MediaSessionAction, handler); } catch { /* not known here */ }
  };
  for (const [action, handler] of Object.entries(keys)) set(action, handler);
  return () => { for (const action of Object.keys(keys)) set(action, null); };
}
