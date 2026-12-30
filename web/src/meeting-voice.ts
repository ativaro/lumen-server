// The same local meter for both microphone hints. It never plays or sends audio.
export const hintTime = 4000;

/** Listen to the actual input while unmuted. Only the muted check needs a separately enabled copy. */
export function watchLevel(track: MediaStreamTrack, check: { heard: () => void } | { silent: (flat: boolean) => void }) {
  const copy = "heard" in check ? track.clone() : undefined;
  if (copy) copy.enabled = true;
  let context: AudioContext | undefined, analyser: AnalyserNode;
  const end = () => { copy?.stop(); void context?.close(); };
  try {
    context = new AudioContext(); analyser = context.createAnalyser();
    context.createMediaStreamSource(new MediaStream([copy ?? track])).connect(analyser);
  } catch { end(); return () => {}; } // No meter, no hint: the call does not depend on it.
  void context.resume();
  const wave = new Float32Array(analyser.fftSize);
  let voiced = 0, since: number | undefined, warned = false;
  // A timer, not a frame of the screen: it goes on while the page is not looked at.
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(wave);
    if ("silent" in check) {
      // A low level is still a signal. A suspended meter has measured nothing.
      if (context.state !== "running" || !track.enabled || track.readyState !== "live" || wave.some(value => value !== 0)) since = undefined;
      else since ??= context.currentTime;
      const flat = since !== undefined && (context.currentTime - since) * 1000 >= hintTime;
      if (warned !== flat) check.silent(warned = flat);
      return;
    }
    const loud = Math.sqrt(wave.reduce((sum, value) => sum + value * value, 0) / wave.length) >= 0.015;
    // Voice over a few looks, not one knock.
    voiced = loud ? Math.min(voiced + 1, 4) : Math.max(voiced - 1, 0);
    if (loud && voiced >= 3) check.heard();
  }, 150);
  return () => { clearInterval(timer); end(); };
}

/** What has a use of its own for the space bar. */
const controls = "input, textarea, select, button, a[href], summary, audio, video, dialog, [role=dialog], [contenteditable], [role=button], [role=textbox], [role=menuitem], [tabindex]:not([tabindex='-1'])";

/** Holding space in `view` talks while muted; releasing it, or leaving the window, mutes again. Not while writing and
 *  not on a control with the focus. Answers how to stop. */
export function holdToTalk(view: Window, muted: () => boolean, talk: (on: boolean) => void) {
  let held = false;
  const release = () => { if (held) { held = false; talk(false); } };
  const down = (event: KeyboardEvent) => {
    if (event.code !== "Space" || event.ctrlKey || event.metaKey || event.altKey || (event.target as Element).closest?.(controls)) return;
    if (!held && !muted()) return;
    event.preventDefault();
    if (!held) { held = true; talk(true); }
  };
  const up = (event: KeyboardEvent) => { if (event.code === "Space" && held) { event.preventDefault(); release(); } };
  view.addEventListener("keydown", down); view.addEventListener("keyup", up); view.addEventListener("blur", release);
  view.document.addEventListener("visibilitychange", release);
  return () => {
    release();
    view.removeEventListener("keydown", down); view.removeEventListener("keyup", up); view.removeEventListener("blur", release);
    view.document.removeEventListener("visibilitychange", release);
  };
}
