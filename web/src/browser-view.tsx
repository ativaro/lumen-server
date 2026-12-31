// The browser she signs in with herself (`lumen_computer_hand_over`): only pictures of the page arrive here, and what she
// does goes back one request at a time. „Fertig“ is her yes of the card; „Nicht jetzt“ closes the browser first.
import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import { ArrowLeft, Eye, EyeOff, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import "./conversations.css";

/** The answer to each thing she does: `width` and `height` in CSS pixels of the page, `fresh` if the browser was just
 *  started anew, `dialog` the message of the page that waits for her. */
type Shown = { image: string; width: number; height: number; host: string; title: string; loading: boolean; fresh: boolean;
  dialog: { kind: "alert" | "confirm" | "prompt" | "beforeunload"; text: string } | null };
type Step = { do: string; [field: string]: any };
type Point = { x: number; y: number };
/** A finger or a button that is down: where it was on the screen, where in the page, and whether it took hold. */
type Press = { x: number; y: number; at: Point; down: boolean; moved: boolean; timer?: number };

// The keys the picture passes on while it has the focus. So does Tab, which goes on to the next field of the page from the
// picture and from the covered field; Shift+Tab and Escape stay the window's, or she could not leave them.
const passed = ["Enter", "Backspace", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"];

/** The two buttons of the card and, once she opens it, the browser over the app. */
export function BrowserHandover({ path, label, busy, done, decline }: { path: string; label: string; busy: boolean; done: () => void; decline: () => void }) {
  const [open, setOpen] = useState(false), [ending, setEnding] = useState(false);
  const [view, setView] = useState<Shown | null>(null);
  const [failed, setFailed] = useState<{ message: string; status?: number } | null>(null);
  const [restarted, setRestarted] = useState(false), [readable, setReadable] = useState(false), [holding, setHolding] = useState(false);
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null), screen = useRef<HTMLDivElement>(null), canvas = useRef<HTMLCanvasElement>(null);
  const field = useRef<HTMLInputElement>(null), reply = useRef<HTMLInputElement>(null);
  // What outlasts a picture: what waits to be sent, the chain that sends it, the next look, what was shown last.
  const waiting = useRef<Step[]>([]), sent = useRef(Promise.resolve()), next = useRef<number>(undefined), watching = useRef(false);
  const shown = useRef<Shown | null>(null), press = useRef<Press | null>(null);

  const look = () => ({ do: "look", width: Math.round(screen.current!.clientWidth), height: Math.round(screen.current!.clientHeight), scale: devicePixelRatio >= 1.5 ? 2 : 1 });
  /** The next picture a second after the last answer; none while the page is hidden. */
  function soon() {
    clearTimeout(next.current);
    if (watching.current) next.current = window.setTimeout(() => document.hidden ? soon() : void send(look()), 1000);
  }
  /** Forgets what waits to be done in the page. Closing is not done in the page: it stays. */
  const forget = () => { waiting.current = waiting.current.filter(step => step.do === "close"); };
  /** One request at a time, in her order. What only goes on from what still waits is merged into it. */
  function send(step: Step) {
    const queue = waiting.current, last = queue.at(-1);
    if (step.do === "wheel" && last?.do === "wheel") { queue.pop(); step = { ...step, dx: step.dx + last.dx, dy: step.dy + last.dy }; }
    else if (step.phase === "move" && last?.phase === "move") queue.pop();
    if (step.do !== "look") setRestarted(false);
    queue.push(step);
    return sent.current = sent.current.then(pass);
  }
  async function pass() {
    const step = waiting.current.shift();
    if (!step) return;
    clearTimeout(next.current);
    try {
      const answer = await api<Shown>(path, step);
      if (step.do === "close") return;
      await draw(answer);
      setFailed(null);
    } catch (error) {
      const { message, status } = error as Error & { status?: number };
      // What she did while it did not work is not done later on a page she does not see; her words come back.
      const words = [step, ...waiting.current].map(lost => lost.do === "text" ? lost.text : "").join("");
      forget();
      if (words && field.current && !field.current.value) field.current.value = words;
      setFailed({ message, status });
      // 404 and 409 are the server's word: asking again each second would not change it, and would start browsers.
      if (status === 404 || status === 409) return;
    }
    if (!waiting.current.length) soon();
  }
  async function draw(answer: Shown) {
    // A page that asks something before it was drawn once has no picture yet: its message has to show all the same.
    // Without one the picture drawn before goes: it may be of another page than the name above it.
    if (!answer.image) canvas.current?.getContext("2d")?.clearRect(0, 0, canvas.current.width, canvas.current.height);
    else {
      const picture = await createImageBitmap(new Blob([Uint8Array.from(atob(answer.image), c => c.charCodeAt(0))], { type: "image/jpeg" }));
      const target = canvas.current;
      if (target) {
        if (target.width !== picture.width) target.width = picture.width;
        if (target.height !== picture.height) target.height = picture.height;
        target.getContext("2d")!.drawImage(picture, 0, 0);
      }
      picture.close();
    }
    // A browser that started anew stands at the start: nothing she did for the old page goes to it.
    if (answer.fresh && shown.current) { forget(); setRestarted(true); }
    shown.current = answer;
    setView(answer);
  }

  /** How many pixels of the page one pixel of the screen is, and the point of the page under the pointer. */
  const ratio = () => shown.current!.width / canvas.current!.getBoundingClientRect().width;
  function point(event: { clientX: number; clientY: number }): Point {
    const box = canvas.current!.getBoundingClientRect(), page = shown.current!;
    const inside = (value: number, size: number) => Math.min(size - 1, Math.max(0, Math.round(value * ratio())));
    return { x: inside(event.clientX - box.left, page.width), y: inside(event.clientY - box.top, page.height) };
  }
  /** The size of the picture she acts on: another device of hers may have given the page its own since. */
  const seen = () => ({ width: shown.current!.width, height: shown.current!.height });
  function mouse(phase: "down" | "move" | "up", at: Point) {
    // What she typed is for the field that has the focus now: it goes there before the press moves the focus.
    if (phase === "down") insert();
    void send({ do: "mouse", phase, ...at, ...seen() });
  }
  function pressed(event: PointerEvent<HTMLCanvasElement>) {
    if (!event.isPrimary || event.button !== 0 || !view) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const finger: Press = press.current = { x: event.clientX, y: event.clientY, at: point(event), down: event.pointerType !== "touch", moved: false };
    if (finger.down) return mouse("down", finger.at);
    // Held still for a moment, the finger takes hold of what is under it: a slider, a piece of a puzzle.
    finger.timer = window.setTimeout(() => { finger.down = true; setHolding(true); mouse("down", finger.at); }, 400);
  }
  function moved(event: PointerEvent<HTMLCanvasElement>) {
    const finger = press.current;
    if (!finger || !event.isPrimary) return;
    if (finger.down) return mouse("move", finger.at = point(event));
    // A finger that moves before it holds rolls the page.
    const dx = finger.x - event.clientX, dy = finger.y - event.clientY;
    if (!finger.moved && Math.hypot(dx, dy) < 10) return;
    clearTimeout(finger.timer);
    Object.assign(finger, { moved: true, x: event.clientX, y: event.clientY });
    void send({ do: "wheel", ...finger.at, ...seen(), dx: Math.round(dx * ratio()), dy: Math.round(dy * ratio()) });
  }
  /** `cancelled`: the system took the pointer away; what was held is let go where it was. */
  function released(event: PointerEvent<HTMLCanvasElement>, cancelled = false) {
    const finger = press.current;
    if (!finger || !event.isPrimary) return;
    press.current = null; clearTimeout(finger.timer); setHolding(false);
    if (finger.down) mouse("up", cancelled ? finger.at : point(event));
    else if (!finger.moved && !cancelled) { mouse("down", finger.at); mouse("up", finger.at); }
  }

  /** The covered field's words go into the field of the page that has the focus there. */
  function insert() {
    const text = field.current?.value;
    if (!text) return;
    field.current!.value = "";
    void send({ do: "text", text });
  }
  function key(name: string, shift = false) {
    if (name === "Enter" || name === "Tab") insert();
    void send({ do: "key", key: name, shift });
  }
  function typed(event: KeyboardEvent) {
    if (!view) return;
    if (event.metaKey || event.ctrlKey && !event.altKey) { // her browser's own shortcuts
      // What she pastes on the picture lands in the covered field, like a letter.
      if (event.key.toLowerCase() === "v") field.current?.focus();
      return;
    }
    // A letter typed on the picture lands in the covered field: one way for every word, dead keys and all.
    if (event.key.length === 1) field.current?.focus();
    else if (!event.altKey && (passed.includes(event.key) || event.key === "Tab" && !event.shiftKey)) { event.preventDefault(); key(event.key, event.shiftKey); }
  }

  useEffect(() => {
    if (!open) return;
    const picture = canvas.current!;
    watching.current = true;
    dialog.current!.showModal();
    void send(look());
    // The wheel rolls the page there, not Lumen behind it (React's own wheel events cannot hold that back).
    const roll = (event: WheelEvent) => {
      if (event.ctrlKey || !shown.current) return; // with Ctrl she zooms her own window
      event.preventDefault();
      const by = (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? shown.current.height : 1) * ratio();
      void send({ do: "wheel", ...point(event), ...seen(), dx: Math.round(event.deltaX * by), dy: Math.round(event.deltaY * by) });
    };
    picture.addEventListener("wheel", roll, { passive: false });
    return () => {
      watching.current = false; waiting.current = [];
      clearTimeout(next.current); clearTimeout(press.current?.timer); press.current = null;
      picture.removeEventListener("wheel", roll);
    };
  }, [open]);

  function start() {
    setView(null); setFailed(null); setRestarted(false); setReadable(false); setHolding(false); setOpen(true);
  }
  const close = () => dialog.current?.close();
  /** „Fertig“ and „Nicht jetzt“: no more looks, what is under way ends first (a late look would start a browser again). */
  async function end(allow: boolean) {
    // What stands in the field has not reached the page: it goes there first, and she sees it before Lumen may.
    if (allow && !view?.dialog && field.current?.value) return insert();
    setEnding(true);
    watching.current = false;
    clearTimeout(next.current);
    if (!allow) { waiting.current = []; void send({ do: "close" }); }
    await sent.current;
    close();
    (allow ? done : decline)();
    setEnding(false);
  }
  const off = busy || ending;

  return <>
    <button type="button" className="primary" disabled={off} onClick={start}>{label}</button>
    <button type="button" className="secondary" disabled={off} onClick={() => void end(false)}>{tr("Nicht jetzt")}</button>
    {open && createPortal(<dialog ref={dialog} className="browser-view" aria-labelledby={id + "host"} aria-describedby={id + "note"} onClose={() => setOpen(false)}
      // A window of its own: React would hand its keys on to what holds the button, and there Escape ends a conversation.
      onKeyDown={event => event.stopPropagation()}>
      <header>
        <div>
          {/* The computer name as the browser says it, never as the model did; in full, or the end could hide. */}
          <h2 id={id + "host"} aria-live="polite"><bdi>{view?.host || tr("Browser")}</bdi></h2>
          <p className="muted">{view?.loading ? tr("Wird geladen …") : <bdi>{view?.title}</bdi>}</p>
        </div>
        <button type="button" className="secondary" aria-label={tr("Schließen")} title={tr("Schließen")} onClick={close}><X size={18}/></button>
      </header>
      <span id={id + "note"} className="sr-only">{tr("Die Seite kommt hier nur als Bild an: Eine Sprachausgabe kann nicht vorlesen, was auf ihr steht.")} {tr("Tab geht an die Seite. Mit Umschalt+Tab oder Escape kommst du hinaus.")}</span>
      {/* No password field and no form: her password manager would put her Lumen password here and offer to keep this one. */}
      <fieldset disabled={!view || !!view.dialog}>
        <div className="browser-view-row">
          <input ref={field} type="text" className={readable ? undefined : "covered"} aria-label={tr("Text für die Seite")} aria-describedby={id + "note"} placeholder={tr("Für das Feld im Bild")}
            autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
            onKeyDown={event => { if ((event.key === "Enter" || event.key === "Tab" && !event.shiftKey) && !event.nativeEvent.isComposing) { event.preventDefault(); key(event.key); } }}/>
          <button type="button" className="secondary" aria-label={tr(readable ? "Wert verbergen" : "Wert anzeigen")} title={tr(readable ? "Wert verbergen" : "Wert anzeigen")}
            onClick={() => setReadable(value => !value)}>{readable ? <EyeOff size={18}/> : <Eye size={18}/>}</button>
          <button type="button" className="secondary" onClick={insert}>{tr("Einsetzen")}</button>
        </div>
        <div className="browser-view-row">
          <button type="button" className="secondary" onClick={() => { insert(); void send({ do: "back" }); }}><ArrowLeft size={16}/>{tr("Zurück")}</button>
          <button type="button" className="secondary" onClick={() => key("Tab")}>{tr("Tab")}</button>
          <button type="button" className="secondary" onClick={() => key("Backspace")}>{tr("Zeichen löschen")}</button>
          <button type="button" className="secondary" onClick={() => key("Enter")}>{tr("Enter")}</button>
        </div>
        <p className="muted">{tr("Tippe im Bild auf ein Feld, schreib oben und tippe auf Einsetzen. Zum Ziehen kurz halten.")}</p>
      </fieldset>
      <div ref={screen} className="browser-view-screen">
        <canvas ref={canvas} hidden={!view} role="img" tabIndex={0} aria-label={tr("Bild der geöffneten Seite")} aria-describedby={id + "note"} className={holding ? "holding" : undefined}
          onPointerDown={pressed} onPointerMove={moved} onPointerUp={event => released(event)} onPointerCancel={event => released(event, true)}
          onContextMenu={event => event.preventDefault()} onKeyDown={typed}/>
        {!view && !failed && <p role="status">{tr("Der Browser wird gestartet …")}</p>}
        {/* Over the picture: a line that came and went above it would move it under her finger and resize the page. */}
        <div className="browser-view-said">
          {failed && <div role="alert" className="browser-view-row error">
            <span>{failed.status === 404 ? tr("Diese Frage ist nicht mehr offen.") : failed.message}</span>
            {failed.status === 409 && <button type="button" className="secondary" onClick={() => { setFailed(null); void send(look()); }}>{tr("Erneut versuchen")}</button>}
          </div>}
          {restarted && <p role="status">{tr("Der Browser wurde neu gestartet. Die Seite ist wieder am Anfang.")}</p>}
        </div>
        {view?.dialog && <div className="browser-view-message">
          <div role="alertdialog" aria-labelledby={id + "message"}>
            <p className="muted">{tr("Meldung der Seite")}</p>
            <p id={id + "message"} className="words"><bdi>{view.dialog.text || tr("Diese Seite wirklich verlassen?")}</bdi></p>
            {view.dialog.kind === "prompt" && <input ref={reply} type="text" aria-label={tr("Antwort für die Seite")} autoComplete="off" spellCheck={false}
              onKeyDown={event => { if (event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); void send({ do: "dialog", accept: true, text: event.currentTarget.value }); } }}/>}
            <div className="browser-view-row">
              {view.dialog.kind !== "alert" && <button type="button" className="secondary" onClick={() => void send({ do: "dialog", accept: false, text: "" })}>{tr("Abbrechen")}</button>}
              <button type="button" className="primary" autoFocus onClick={() => void send({ do: "dialog", accept: true, text: reply.current?.value ?? "" })}>{tr("OK")}</button>
            </div>
          </div>
        </div>}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={off} onClick={() => void end(false)}>{tr("Nicht jetzt")}</button>
        <button type="button" className="primary" disabled={off || !view} onClick={() => void end(true)}>{tr("Fertig – Lumen darf weitermachen")}</button>
      </footer>
    </dialog>, document.querySelector(".panorama") ?? document.body)}
  </>;
}
