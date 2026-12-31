import { accountFetch } from "./account-request.ts";
import { Answer } from "./conversations";
import { useEngine } from "./engine-program";
import type { Attachment } from "./context-picker";
import { useEffect, useRef, useState } from "react";
import { Mic, Square, X, LoaderCircle } from "lucide-react";
import { LumenHalo } from "./lumen-halo";
import { api, csrf, isWoken, turnBody, waitsForPart, type Task } from "./api";
import { RunCards } from "./run-cards";
import { stepsOf } from "./task-steps";
import { gone } from "./read-requests";
import { recordAudio, pcmWav } from "./audio";
import { uiLanguage, tr } from "./i18n";

export function Dictation({
  attachments,
  parent,
  disabled,
  onText,
  onBusy,
  textOnly = false,
  persona,
}: {
  attachments: Attachment[];
  parent?: string;
  disabled: boolean;
  onText: (text: string) => void;
  onBusy: (busy: boolean) => void;
  /** Only dictation into the draft: no spoken conversation, which sends turns of its own. */
  textOnly?: boolean;
  /** The persona chosen for this conversation, sent as with a typed turn. */
  persona?: string;
}) {
  const [open, setOpen] = useState(false),
    [phase, setPhase] = useState("idle"),
    [conversation, setConversation] = useState(false),
    [voiceReady, setVoiceReady] = useState(false),
    [language, setLanguage] = useState<string>(uiLanguage),
    [said, setSaid] = useState(""),
    [answer, setAnswer] = useState(""),
    // The run whose card waits for her click.
    [asking, setAsking] = useState<Task | null>(null),
    [playNeeded, setPlayNeeded] = useState(false),
    [ready, setReady] = useState(false),
    [error, setError] = useState(""),
    [level, setLevel] = useState(0),
    [seconds, setSeconds] = useState(0),
    [threshold, setThreshold] = useState(0.02);
  const controller = useRef<AbortController | null>(null),
    cancelled = useRef(false),
    mounted = useRef(true),
    button = useRef<HTMLButtonElement>(null),
    player = useRef<HTMLAudioElement>(null),
    answerView = useRef<HTMLDivElement>(null),
    jobs = useRef(new Set<string>()),
    playing = useRef<(() => void) | null>(null),
    spokenUrl = useRef(""),
    conversationParent = useRef(parent),
    alive = useRef(false);
  /** Takes back this task, or every one under way: the question and, while its permission is said, the voice. */
  async function cancelJob(only?: string) {
    const ids = only ? [only] : [...jobs.current];
    for (const id of ids) jobs.current.delete(id);
    for (const id of ids)
      try {
        await api(
          "/tasks/" + id + "/cancel",
          {},
          undefined,
          AbortSignal.timeout(10000),
        );
      } catch {
        if (mounted.current) {
          setOpen(true);
          setError(
            tr(
              "Der Auftrag konnte nicht abgebrochen werden. Bitte unter Aufträge prüfen.",
            ),
          );
        }
      }
  }
  /** Ends listening, speaking and asking. A task under way is not touched: only `stop` takes it back. */
  function quiet() {
    controller.current?.abort();
    player.current?.pause();
    playing.current?.();
    playing.current = null;
  }
  function stop() {
    cancelled.current = true;
    quiet();
    void cancelJob();
  }
  useEffect(() => {
    conversationParent.current = parent;
  }, [parent]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      quiet();
      if (spokenUrl.current) URL.revokeObjectURL(spokenUrl.current);
      onBusy(false);
    };
  }, [onBusy]);
  // A hidden page stops listening and speech that plays. A task under way goes on, as a typed one does, and so does
  // one that waits for her: she may be away to decide it.
  const awaitsHer = phase === "waiting" || asking?.state === "waiting_approval";
  useEffect(() => {
    const hidden = () => {
      if (document.hidden && !awaitsHer && phase !== "thinking" && phase !== "synthesizing") stop();
    };
    document.addEventListener("visibilitychange", hidden);
    return () => document.removeEventListener("visibilitychange", hidden);
  }, [phase, awaitsHer]);
  // The card comes into view inside the panel, once it is drawn: her buttons are not left below the fold.
  const cards = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = cards.current;
    if (!box) return;
    const observer = new MutationObserver(show);
    function show() {
      const card = box!.querySelector(".approval-card");
      if (!card) return;
      observer.disconnect();
      // The panel alone is scrolled: `scrollIntoView` would move what is around the input as well.
      const panel = box!.closest(".dictation-panel")!, at = card.getBoundingClientRect(), view = panel.getBoundingClientRect();
      panel.scrollTop += Math.max(0, Math.min(at.bottom - view.bottom, at.top - view.top));
    }
    observer.observe(box, { childList: true, subtree: true });
    show();
    return () => observer.disconnect();
  }, [asking?.id, asking?.revision]);
  function close() {
    stop();
    setAsking(null);
    setOpen(false);
    button.current?.focus();
  }
  const engine = useEngine(phase === "thinking");
  async function task(
    path: string,
    payload: Record<string, unknown>,
  ): Promise<Task> {
    // Do not abort task creation mid-request: once its ID arrives, Stop can cancel it.
    let value: Task;
    try {
      value = await api<Task>(
        path,
        {
          ...payload,
          idempotency_key: crypto.randomUUID(),
        },
        undefined,
        AbortSignal.timeout(30000),
      );
    } catch (error) {
      if (
        error instanceof TypeError ||
        (error instanceof DOMException &&
          ["AbortError", "TimeoutError"].includes(error.name))
      )
        throw Object.assign(
          new Error(
            tr(
              "Verbindung unterbrochen. Ein Auftrag kann weiterlaufen; bitte unter Aufträge prüfen.",
            ),
          ),
          { uncertain: true },
        );
      throw error;
    }
    return follow(path, value);
  }
  async function follow(path: string, value: Task): Promise<Task> {
    jobs.current.add(value.id);
    // The wait that was said: a run that asks again is at another revision.
    let told = 0;
    while (true) {
      if (cancelled.current || !mounted.current) {
        // The voice has no use without its page; an answer does.
        if (cancelled.current) await cancelJob();
        else if (path !== "/tasks") await cancelJob(value.id);
        throw new DOMException("Stopped", "AbortError");
      }
      if (path === "/tasks" && value.result) setAnswer(value.result);
      if (value.state === "completed") {
        jobs.current.delete(value.id);
        return value;
      }
      // A run of hers may wait for her permission, or for work it started itself: neither ends the conversation.
      const held = path === "/tasks" && value.state === "waiting_approval";
      if (!held && !["queued", "running"].includes(value.state)) {
        jobs.current.delete(value.id);
        if (path === "/tasks") setAsking(null);
        throw Error(
          tr(
            value.error ||
              "Dieser Auftrag braucht deine Aufmerksamkeit. Bitte unter Aufträge öffnen.",
          ),
        );
      }
      if (path === "/tasks") {
        const needsHer = held && !waitsForPart(value);
        setAsking(needsHer ? value : null);
        setPhase(needsHer ? "waiting" : "thinking");
        if (needsHer && told !== value.revision) {
          told = value.revision;
          const id = value.id;
          await announce(async () => (await api<Task>("/tasks/" + id)).state === "waiting_approval");
          continue;
        }
        if (!needsHer) told = 0;
      }
      await new Promise((resolve) => setTimeout(resolve, 700));
      if (cancelled.current || !mounted.current) continue;
      const polling = new AbortController();
      controller.current = polling;
      try {
        value = await api<Task>(
          "/tasks/" + value.id,
          undefined,
          undefined,
          AbortSignal.any([polling.signal, AbortSignal.timeout(15000)]),
        );
      } catch (error) {
        // A question that fails says nothing about the task: it is asked again. Only a task that is gone, or no
        // longer hers, ends the wait.
        if (gone(error)) {
          jobs.current.delete(value.id);
          if (path === "/tasks") setAsking(null);
          throw error;
        }
      }
    }
  }
  async function play(): Promise<void> {
    await new Promise<void>((resolve, reject) => {
      const audio = player.current!;
      const finish = (error?: Error) => {
        audio.onended = null;
        audio.onerror = null;
        playing.current = null;
        setPlayNeeded(false);
        error ? reject(error) : resolve();
      };
      playing.current = () => finish();
      audio.onended = () => finish();
      audio.onerror = () =>
        finish(Error(tr("Die Antwort konnte nicht abgespielt werden.")));
      // Interrupted before it began, the sound is not asked for again.
      void audio.play().catch(() => playing.current && setPlayNeeded(true));
    });
  }
  /** Reads `text` aloud in Lumen's voice; `still` is asked once the voice is made. */
  async function speak(text: string, spoken: string, still?: () => Promise<boolean>) {
    setPhase("synthesizing");
    const audioTask = await task("/media/speak", { text, language: spoken });
    const download = new AbortController();
    controller.current = download;
    const audioResponse = await accountFetch(
      "/api/files/" + audioTask.artifact_id + "/content",
      { signal: download.signal },
    );
    if (!audioResponse.ok)
      throw Error(tr("Die Antwort konnte nicht geladen werden."));
    const audioBlob = await audioResponse.blob();
    if (still && !(await still())) return;
    if (cancelled.current || !mounted.current) return;
    if (spokenUrl.current) URL.revokeObjectURL(spokenUrl.current);
    spokenUrl.current = URL.createObjectURL(
      new Blob([audioBlob], { type: "audio/wav" }),
    );
    player.current!.src = spokenUrl.current;
    setPhase("speaking");
    await play();
  }
  /** Says that Lumen waits for her. The card is there either way: a voice that fails ends nothing. */
  async function announce(still: () => Promise<boolean>) {
    try {
      await speak(tr("Lumen wartet auf deine Entscheidung."), uiLanguage(), still);
    } catch {
      // Nothing to do: the card says it.
    }
    if (mounted.current && !cancelled.current) setPhase("waiting");
  }
  /** Whether a step of this run still waits for her click, or with `made` is being made after it (`acts`). */
  const undecided = async (id: string, made = false) =>
    (await stepsOf<{ task_id: string; state: string; can_decide?: boolean }>([id])).some(
      (step) => step.task_id === id && (step.can_decide || (made && step.state === "executing")),
    );
  const pause = () => new Promise((resolve) => setTimeout(resolve, 700));
  /** One spoken turn, and after her permission to a step the turn that tells what became of it (`wake::allowed`). */
  async function converse(prompt: string) {
    let turn = await task("/tasks", turnBody(prompt, attachments, conversationParent.current, persona));
    while (!cancelled.current && mounted.current) {
      conversationParent.current = turn.id;
      setAnswer(turn.result || "");
      const waits = await undecided(turn.id).catch(() => false);
      setAsking(waits ? turn : null);
      setPhase("synthesizing");
      await new Promise(requestAnimationFrame);
      if (cancelled.current || !mounted.current) return;
      const spokenText =
        answerView.current?.innerText.trim() || turn.result || "";
      if (spokenText.length > 18000)
        throw Error(
          tr(
            "Diese Antwort ist zu lang zum Vorlesen. Du findest sie unter Aufträge.",
          ),
        );
      // A run may end without words, a held step among them: there is nothing to read.
      if (spokenText) await speak(spokenText, language);
      if (!waits) return;
      const id = turn.id;
      await announce(() => undecided(id));
      while (!cancelled.current && mounted.current && (await undecided(id, true).catch(() => true)))
        await pause();
      if (cancelled.current || !mounted.current) return;
      setPhase("thinking");
      // The wake is stored after the step, in its own transaction: it is looked for a few times. Where it comes later
      // (quiet time, budget), Lumen listens again.
      let next: Task | null = null;
      for (let tries = 0; !next && tries < 5 && !cancelled.current && mounted.current; tries++) {
        await pause();
        const latest = await api<Task>("/conversations/" + turn.conversation_id).catch(() => null);
        if (latest && isWoken(latest) && latest.parent_id === id) next = latest;
      }
      if (!next) return;
      turn = await follow("/tasks", next);
    }
  }
  async function start() {
    if (alive.current || disabled || !ready || (conversation && !voiceReady))
      return;
    alive.current = true;
    cancelled.current = false;
    onBusy(true);
    setAsking(null);
    setError("");
    setLevel(0);
    setSeconds(0);
    setPhase("listening");
    try {
      if (conversation && player.current) {
        // Unlock this media element in the Start gesture. Browser policy may still require Play later.
        if (spokenUrl.current) URL.revokeObjectURL(spokenUrl.current);
        spokenUrl.current = URL.createObjectURL(pcmWav([new Int16Array(1600)]));
        player.current.src = spokenUrl.current;
        void player.current.play().catch(() => {});
      }
      do {
        setPhase("listening");
        setLevel(0);
        setSeconds(0);
        let heard = false;
        const capture = new AbortController();
        controller.current = capture;
        const recording = await recordAudio(
          capture.signal,
          (volume, elapsed) => {
            if (volume >= threshold) heard = true;
            if (mounted.current) {
              setLevel(volume);
              setSeconds(elapsed);
            }
          },
          true,
          threshold,
          90,
          false,
          // In the conversation a sentence is over after about a second; a dictated draft keeps its three.
          conversation ? 1.2 : undefined,
        );
        if (!mounted.current || cancelled.current) return;
        if (recording.interrupted)
          throw Error(
            tr("Die Aufnahme wurde unterbrochen. Bitte erneut diktieren."),
          );
        if (!heard) throw Error(tr("Keine Sprache erkannt."));
        setPhase("recognizing");
        const network = new AbortController();
        controller.current = network;
        const response = await accountFetch(
          "/api/speech/dictate",
          {
            method: "POST",
            headers: { "Content-Type": "audio/wav", "X-Lumen-CSRF": csrf },
            body: recording.blob,
            signal: network.signal,
          },
        );
        const data = await response.json();
        if (!response.ok)
          throw Error(
            tr(
              typeof data.detail === "string"
                ? data.detail
                : "Bitte erneut versuchen.",
            ),
          );
        if (!mounted.current || cancelled.current) return;
        if (!data.text?.trim()) throw Error(tr("Keine Sprache erkannt."));
        if (!conversation) {
          onText(data.text.trim());
          setOpen(false);
          break;
        }
        setSaid(data.text.trim());
        setAnswer("");
        setAsking(null);
        setPhase("thinking");
        await converse(data.text.trim());
      } while (!cancelled.current && mounted.current && !document.hidden);
    } catch (e) {
      if (
        mounted.current &&
        (!cancelled.current || (e as { uncertain?: boolean }).uncertain)
      ) {
        setOpen(true);
        setError(
          (e as Error).name === "NotAllowedError"
            ? tr(
                "Mikrofonzugriff abgelehnt. Bitte die Browserberechtigung prüfen.",
              )
            : tr((e as Error).message),
        );
      }
    } finally {
      alive.current = false;
      controller.current = null;
      setPlayNeeded(false);
      if (mounted.current) {
        setPhase("idle");
        onBusy(false);
      }
    }
  }
  return (
    <div
      className="dictation"
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          close();
        }
      }}
    >
      <button
        ref={button}
        type="button"
        className="composer-tool"
        aria-label={tr("Diktieren")}
        aria-expanded={open}
        disabled={disabled && !open}
        onClick={() => {
          if (open) {
            close();
            return;
          }
          setOpen(true);
          setError("");
          void Promise.all([api("/speech/status"), api("/voice/status")])
            .then(([s, v]) => {
              if (mounted.current) {
                setReady(s.ready);
                setVoiceReady(v.ready && v.resources);
              }
            })
            .catch((e) => setError(e.message));
        }}
      >
        <Mic size={20} />
      </button>
      <audio ref={player} preload="none" hidden />
      {open && (
        <section
          className="dictation-panel panel"
          aria-label={tr("Diktieren")}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              close();
            }
            if (e.key === "Enter") e.stopPropagation();
          }}
        >
          <div className="panel-heading">
            <h2>{tr(conversation ? "Mit Lumen sprechen" : "Diktieren")}</h2>
            <button type="button" aria-label={tr("Schließen")} onClick={close}>
              <X size={18} />
            </button>
          </div>
          {!textOnly && <div className="segmented" aria-label={tr("Sprachmodus")}>
            <button
              type="button"
              aria-pressed={!conversation}
              disabled={phase !== "idle"}
              onClick={() => setConversation(false)}
            >
              {tr("Diktieren")}
            </button>
            <button
              type="button"
              aria-pressed={conversation}
              disabled={phase !== "idle"}
              onClick={() => setConversation(true)}
            >
              {tr("Gespräch")}
            </button>
          </div>}
          <p className="muted">
            {tr(
              conversation
                ? "Nach Sprechende sendet Lumen den erkannten Text an deinen KI-Anbieter und liest die Antwort lokal vor. Danach hört es wieder zu. Dein Textentwurf bleibt erhalten."
                : "Bis zu 90 Sekunden. Dein Server erkennt den Text lokal und löscht danach die Aufnahme. Du prüfst den Entwurf vor dem Senden.",
            )}
          </p>
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          {conversation && (
            <div className="voice-transcript">
              {said && <div className="user-message">{said}</div>}
              <div ref={answerView}>{answer && <Answer text={answer} />}</div>
            </div>
          )}
          {/* Only her click decides here: while the card waits, nothing listens. */}
          {conversation && asking && <div ref={cards}><RunCards key={asking.id} task={asking} writable navigation={false} /></div>}
          {phase === "idle" ? (
            <>
              {!ready && (
                <p role="status">
                  {tr(
                    "Spracherkennung muss zuerst unter Meeting & Radio eingerichtet werden.",
                  )}
                </p>
              )}
              <label>
                {tr("Umgebung")}
                <select
                  value={threshold}
                  onChange={(e) => setThreshold(Number(e.target.value))}
                >
                  <option value={0.01}>{tr("Leise")}</option>
                  <option value={0.02}>{tr("Normal")}</option>
                  <option value={0.05}>{tr("Laut")}</option>
                </select>
              </label>
              {conversation && (
                <>
                  {!voiceReady && (
                    <p role="status">
                      {tr(
                        "Installiere zuerst die lokale Stimme unter Meeting & Radio.",
                      )}
                    </p>
                  )}
                  <label>
                    {tr("Gesprochene Sprache")}
                    <select
                      aria-label={tr("Gesprochene Sprache")}
                      value={language}
                      onChange={(e) => setLanguage(e.target.value)}
                    >
                      {[
                        ["de", "Deutsch"],
                        ["en", "English"],
                        ["fr", "Français"],
                        ["it", "Italiano"],
                        ["es", "Español"],
                        ["pt", "Português"],
                        ["ru", "Русский"],
                        ["zh", "中文"],
                        ["ja", "日本語"],
                        ["ko", "한국어"],
                      ].map(([id, name]) => (
                        <option key={id} value={id}>
                          {name}
                        </option>
                      ))}
                    </select>
                  </label>
                </>
              )}
              <button
                type="button"
                className="primary"
                disabled={!ready || disabled || (conversation && !voiceReady)}
                onClick={start}
              >
                <Mic size={17} />
                {tr(conversation ? "Gespräch starten" : "Diktat starten")}
              </button>
            </>
          ) : (
            <>
              <p role="status">
                {playNeeded
                  ? tr("Antwort bereit.")
                  : phase === "listening"
                    ? tr("Lumen hört zu …")
                    : tr(
                        (
                          {
                            recognizing:
                              "Sprache wird auf deinem Server erkannt …",
                            thinking: "Lumen denkt …",
                            synthesizing: "Lumen bereitet die Stimme vor …",
                            speaking: "Lumen spricht …",
                            waiting: "Lumen wartet auf deine Entscheidung.",
                          } as Record<string, string>
                        )[phase],
                      )}{" "}
                {phase === "listening" && ` · ${Math.floor(seconds)} s`}
              </p>
              {engine && <p role="status">{engine}</p>}
              {phase === "listening" ? (
                <>
                  <meter
                    className="recorder-meter"
                    min={0}
                    max={0.15}
                    value={level}
                    aria-label={tr("Mikrofonpegel")}
                  />
                  <button
                    type="button"
                    onClick={() => controller.current?.abort()}
                  >
                    <Square size={16} />
                    {tr("Aufnahme beenden")}
                  </button>
                </>
              ) : (
                phase === "thinking" ? <LumenHalo active size={32}/> : phase !== "waiting" && <LoaderCircle className="spin" aria-hidden="true" />
              )}
              {phase === "speaking" && !playNeeded && (
                <span className="voice-orb" aria-hidden="true" />
              )}
              {phase === "speaking" && (
                <button
                  type="button"
                  className="primary"
                  onClick={() => {
                    player.current?.pause();
                    playing.current?.();
                  }}
                >
                  {!asking && <Mic size={17} />}
                  {tr(asking ? "Antwort unterbrechen" : "Unterbrechen und sprechen")}
                </button>
              )}
              {playNeeded && (
                <button
                  type="button"
                  onClick={() =>
                    player.current
                      ?.play()
                      .then(() => setPlayNeeded(false))
                      .catch(() =>
                        setError(
                          tr("Die Antwort konnte nicht abgespielt werden."),
                        ),
                      )
                  }
                >
                  {tr("Antwort abspielen")}
                </button>
              )}
              <button type="button" onClick={close}>
                {tr(conversation ? "Gespräch beenden" : "Abbrechen")}
              </button>
            </>
          )}
        </section>
      )}
    </div>
  );
}
