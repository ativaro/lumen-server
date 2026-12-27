// The own microphone while muted: whoever speaks into it is told so, and holding the space bar talks.

/** Calls `heard` while somebody speaks into `track`, muted as it is. What is listened to is a copy with a switch of its
 *  own, and it goes into an analyser to tell how loud it is, nowhere else: nothing leaves the computer. Answers how to
 *  stop. */
export function heardWhileMuted(track: MediaStreamTrack, heard: () => void) {
  const copy = track.clone();
  copy.enabled = true;
  const context = new AudioContext(), analyser = context.createAnalyser();
  context.createMediaStreamSource(new MediaStream([copy])).connect(analyser);
  void context.resume();
  const wave = new Float32Array(analyser.fftSize);
  let voiced = 0;
  // A timer, not a frame of the screen: it goes on while the page is not looked at.
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(wave);
    const loud = Math.sqrt(wave.reduce((sum, value) => sum + value * value, 0) / wave.length) >= 0.015;
    // Voice over a few looks, not one knock.
    voiced = loud ? Math.min(voiced + 1, 4) : Math.max(voiced - 1, 0);
    if (loud && voiced >= 3) heard();
  }, 150);
  return () => { clearInterval(timer); copy.stop(); void context.close(); };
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
