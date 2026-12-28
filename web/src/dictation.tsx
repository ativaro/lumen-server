import { accountFetch } from "./account-request.ts";
import { Answer } from "./conversations";
import { useEngine } from "./engine-program";
import type { Attachment } from "./context-picker";
import { useEffect, useRef, useState } from "react";
import { Mic, Square, X, LoaderCircle } from "lucide-react";
import { LumenHalo } from "./lumen-halo";
import { api, csrf, type Task } from "./api";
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
}: {
  attachments: Attachment[];
  parent?: string;
  disabled: boolean;
  onText: (text: string) => void;
  onBusy: (busy: boolean) => void;
  /** Only dictation into the draft: no spoken conversation, which sends turns of its own. */
  textOnly?: boolean;
}) {
  const [open, setOpen] = useState(false),
    [phase, setPhase] = useState("idle"),
    [conversation, setConversation] = useState(false),
    [voiceReady, setVoiceReady] = useState(false),
    [language, setLanguage] = useState<string>(uiLanguage),
    [said, setSaid] = useState(""),
    [answer, setAnswer] = useState(""),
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
    job = useRef<string | null>(null),
    playing = useRef<(() => void) | null>(null),
    spokenUrl = useRef(""),
    conversationParent = useRef(parent),
    alive = useRef(false);
  async function cancelJob() {
    const id = job.current;
    job.current = null;
    if (id)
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
  // A hidden page stops listening and speech that plays. A task under way goes on, as a typed one does.
  useEffect(() => {
    const hidden = () => {
      if (document.hidden && phase !== "thinking" && phase !== "synthesizing") stop();
    };
    document.addEventListener("visibilitychange", hidden);
    return () => document.removeEventListener("visibilitychange", hidden);
  }, [phase]);
  function close() {
    stop();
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
    job.current = value.id;
    while (true) {
      if (cancelled.current || !mounted.current) {
        // The voice has no use without its page; an answer does.
        if (cancelled.current || path !== "/tasks") await cancelJob();
        throw new DOMException("Stopped", "AbortError");
      }
      if (path === "/tasks" && value.result) setAnswer(value.result);
      if (value.state === "completed") {
        job.current = null;
        return value;
      }
      if (!["queued", "running"].includes(value.state)) {
        job.current = null;
        throw Error(
          tr(
            value.error ||
              "Dieser Auftrag braucht deine Aufmerksamkeit. Bitte unter Aufträge öffnen.",
          ),
        );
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
          job.current = null;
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
      void audio.play().catch(() => setPlayNeeded(true));
    });
  }
  async function start() {
    if (alive.current || disabled || !ready || (conversation && !voiceReady))
      return;
    alive.current = true;
    cancelled.current = false;
    onBusy(true);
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
        setPhase("thinking");
        const responseTask = await task("/tasks", {
          prompt: data.text.trim(),
          kind: "assistant",
          attachments: attachments.map(({ id, kind, revision, mode }) => ({
            id,
            kind,
            revision,
            mode,
          })),
          ...(conversationParent.current
            ? { parent_id: conversationParent.current }
            : {}),
        });
        conversationParent.current = responseTask.id;
        setAnswer(responseTask.result || "");
        setPhase("synthesizing");
        await new Promise(requestAnimationFrame);
        if (cancelled.current || !mounted.current) break;
        const spokenText =
          answerView.current?.innerText.trim() || responseTask.result || "";
        if (!spokenText || spokenText.length > 18000)
          throw Error(
            tr(
              "Diese Antwort ist zu lang zum Vorlesen. Du findest sie unter Aufträge.",
            ),
          );
        const audioTask = await task("/media/speak", {
          text: spokenText,
          language,
        });
        const download = new AbortController();
        controller.current = download;
        const audioResponse = await accountFetch(
          "/api/files/" + audioTask.artifact_id + "/content",
          { signal: download.signal },
        );
        if (!audioResponse.ok)
          throw Error(tr("Die Antwort konnte nicht geladen werden."));
        const audioBlob = await audioResponse.blob();
        if (cancelled.current || !mounted.current) break;
        if (spokenUrl.current) URL.revokeObjectURL(spokenUrl.current);
        spokenUrl.current = URL.createObjectURL(
          new Blob([audioBlob], { type: "audio/wav" }),
        );
        player.current!.src = spokenUrl.current;
        setPhase("speaking");
        await play();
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
                phase === "thinking" ? <LumenHalo active size={32}/> : <LoaderCircle className="spin" aria-hidden="true" />
              )}
              {phase === "speaking" && !playNeeded && (
                <span className="voice-orb" aria-hidden="true" />
              )}
              {phase === "speaking" && (
                <button
                  type="button"
                  onClick={() => {
                    player.current?.pause();
                    playing.current?.();
                  }}
                >
                  {tr("Antwort unterbrechen")}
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
