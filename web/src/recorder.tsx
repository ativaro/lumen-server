import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { recordAudio } from "./audio";
import { locale, tr } from "./i18n";

// The contents of the recording dialog, from the first click to the saved sound. The sound stays in this
// browser until one of the two save buttons is pressed; text is only made when the user asks for it.
export function Recorder({
  disabled,
  canText,
  onDirty,
  save,
  close,
}: {
  disabled: boolean;
  canText: boolean;
  onDirty: (dirty: boolean) => void;
  save: (blob: Blob, title: string, toText: boolean) => Promise<void>;
  close: () => void;
}) {
  const [active, setActive] = useState(false),
    [pending, setPending] = useState(false);
  const small = useRef<Blob | undefined>(undefined);
  const [blob, setBlob] = useState<Blob | null>(null),
    [url, setUrl] = useState(""),
    [title, setTitle] = useState("");
  const [seconds, setSeconds] = useState(0),
    [level, setLevel] = useState(0);
  const [autoStop, setAutoStop] = useState(false),
    [threshold, setThreshold] = useState(0.02);
  const [error, setError] = useState(""),
    [saving, setSaving] = useState(false);
  const capture = useRef<AbortController | null>(null),
    discard = useRef(false),
    mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      capture.current?.abort();
    };
  }, []);
  useEffect(() => {
    onDirty(active || !!blob);
    return () => onDirty(false);
  }, [active, blob, onDirty]);
  useEffect(() => {
    if (!blob) {
      setUrl("");
      return;
    }
    const value = URL.createObjectURL(blob);
    setUrl(value);
    return () => URL.revokeObjectURL(value);
  }, [blob]);
  async function start() {
    if (capture.current || disabled || blob) return;
    const controller = new AbortController();
    capture.current = controller;
    discard.current = false;
    setError("");
    setSeconds(0);
    setLevel(0);
    setActive(true);
    setPending(true);
    try {
      const value = await recordAudio(
        controller.signal,
        (volume, elapsed) => {
          if (!mounted.current) return;
          setPending(false);
          setLevel(volume);
          setSeconds(elapsed);
        },
        autoStop,
        threshold,
        undefined,
        true,
      );
      if (mounted.current && !discard.current) {
        if (value.blob.size <= 44)
          setError(tr("Es wurde kein Audio aufgenommen."));
        else {
          setTitle(tr("Aufnahme") + " " + new Date().toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }));
          small.current = value.small;
          setBlob(value.blob);
          if (value.interrupted)
            setError(
              tr(
                "Die Aufnahme wurde unterbrochen. Der bisherige Teil ist erhalten.",
              ),
            );
        }
      }
    } catch (e) {
      if (mounted.current && !discard.current)
        setError(
          (e as Error).name === "NotAllowedError"
            ? tr(
                "Mikrofonzugriff abgelehnt. Bitte die Browserberechtigung prüfen.",
              )
            : tr((e as Error).message),
        );
    } finally {
      capture.current = null;
      if (mounted.current) {
        setActive(false);
        setPending(false);
        setLevel(0);
      }
    }
  }
  async function keep(toText: boolean) {
    if (saving || !blob) return;
    setSaving(true);
    setError("");
    try {
      // The title becomes the file name in the personal Lumen Drive.
      // Kept small where the browser can; the WAV is what plays here before saving.
      await save(small.current ?? blob, title.trim().replace(/[/\\]/g, "-"), toText);
      if (mounted.current) setBlob(null);
    } catch (e) {
      if (mounted.current) setError((e as Error).message);
    } finally {
      if (mounted.current) setSaving(false);
    }
  }
  const clock = Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");
  return (
    <div className="recorder">
      <div className="audio-dialog-heading">
        <h2 id="audio-record-title">
          {active ? tr("Lumen nimmt auf") : blob ? tr("Aufnahme fertig") + ": " + clock + " " + tr("Min.") : tr("Neue Aufnahme")}
        </h2>
        <button disabled={saving} aria-label={tr("Aufnahme schließen")} onClick={close}>
          <X size={18} />
        </button>
      </div>
      {error && (
        <p role="alert" className="error">
          {tr(error)}
        </p>
      )}
      {!active && !blob && (
        <>
          <div className="recorder-stage">
            <button className="recorder-big" disabled={disabled} aria-label={tr("Aufnahme starten")} onClick={start}>
              <i />
            </button>
            <strong>{tr("Zum Starten klicken")}</strong>
            <p className="muted">
              {tr("Das Mikrofon geht erst nach deinem Klick an. Im Browser bis 15 Minuten, Längeres bitte hochladen.")}
            </p>
          </div>
          <div className="recorder-options">
            <label>
              <input
                type="checkbox"
                checked={autoStop}
                disabled={disabled}
                onChange={(e) => setAutoStop(e.target.checked)}
              />
              {tr("Nach 3 Sekunden Stille stoppen")}
            </label>
            {autoStop && (
              <label>
                {tr("Umgebung")}
                <select
                  value={threshold}
                  disabled={disabled}
                  onChange={(e) => setThreshold(Number(e.target.value))}
                >
                  <option value={0.01}>{tr("Leise")}</option>
                  <option value={0.02}>{tr("Normal")}</option>
                  <option value={0.05}>{tr("Laut")}</option>
                </select>
              </label>
            )}
          </div>
        </>
      )}
      {active && (
        <>
          <div className="recorder-stage">
            <button
              className="recorder-big on"
              disabled={pending}
              aria-label={tr("Aufnahme stoppen")}
              onClick={() => capture.current?.abort()}
            >
              <i />
            </button>
            <p role="status" className="recorder-time">
              <span className="sr-only">{tr(pending ? "Mikrofon wird vorbereitet …" : "Lumen nimmt auf")} · </span>
              {pending ? tr("Mikrofon wird vorbereitet …") : clock}
            </p>
            <meter
              aria-label={tr("Mikrofonpegel")}
              min={0}
              max={0.15}
              value={level}
              className="recorder-meter"
            />
            <p className="muted">{tr("Der Ton bleibt bis zum Speichern auf diesem Gerät.")}</p>
          </div>
          <div className="recorder-actions">
            <button
              onClick={() => {
                discard.current = true;
                capture.current?.abort();
              }}
            >
              {tr("Verwerfen")}
            </button>
            <button className="primary" onClick={() => capture.current?.abort()} disabled={pending}>
              {tr("Stoppen")}
            </button>
          </div>
        </>
      )}
      {blob && (
        <>
          <p className="muted">{tr("Noch liegt sie nur auf diesem Gerät.")}</p>
          {url && <audio controls src={url} className="media-player" aria-label={tr("Aufnahme vor dem Speichern anhören")} />}
          <label className="recorder-title">
            {tr("Titel")}
            <input
              aria-label={tr("Titel der Aufnahme")}
              value={title}
              maxLength={120}
              disabled={saving}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <p className="muted">
            {tr(
              canText
                ? "Auf Wunsch macht Lumen daraus Text. Das läuft auf deinem Server."
                : "Die Spracherkennung ist noch nicht eingerichtet. Den Text kannst du später machen lassen.",
            )}
          </p>
          <div className="recorder-actions">
            <button disabled={saving} onClick={() => setBlob(null)}>
              {tr("Verwerfen")}
            </button>
            <button
              className={canText ? "secondary" : "primary"}
              disabled={disabled || saving || !title.trim()}
              onClick={() => void keep(false)}
            >
              {tr("Nur speichern")}
            </button>
            {canText && (
              <button className="primary" disabled={disabled || saving || !title.trim()} onClick={() => void keep(true)}>
                {tr(saving ? "Wird gespeichert …" : "Speichern und zu Text machen")}
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
