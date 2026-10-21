import { useEffect, useRef, useState } from "react";
import { Mic, Square, Trash2, Upload } from "lucide-react";
import { recordAudio } from "./audio";
import { tr } from "./i18n";

export function Recorder({
  disabled,
  onDirty,
  save,
}: {
  disabled: boolean;
  onDirty: (dirty: boolean) => void;
  save: (blob: Blob, name: string) => Promise<void>;
}) {
  const [active, setActive] = useState(false),
    [pending, setPending] = useState(false);
  const [blob, setBlob] = useState<Blob | null>(null),
    [url, setUrl] = useState("");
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
      );
      if (mounted.current && !discard.current) {
        if (value.blob.size <= 44)
          setError(tr("Es wurde kein Audio aufgenommen."));
        else {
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
  return (
    <section className="panel recorder">
      <div className="panel-heading">
        <h2>{tr("Direkt aufnehmen")}</h2>
        <Mic size={20} />
      </div>
      <p className="muted">
        {tr(
          "Bis zu 15 Minuten. Die Aufnahme bleibt zunächst in diesem Browser. Erst Speichern überträgt sie in dein persönliches Lumen Drive.",
        )}
      </p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {!active && !blob && (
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
          <button className="primary" disabled={disabled} onClick={start}>
            <Mic size={17} />
            {tr("Aufnahme starten")}
          </button>
        </div>
      )}
      {active && (
        <>
          <p role="status">
            {tr(pending ? "Mikrofon wird vorbereitet …" : "Lumen hört zu …")} ·{" "}
            {Math.floor(seconds / 60)}:
            {String(Math.floor(seconds % 60)).padStart(2, "0")}
          </p>
          <meter
            aria-label={tr("Mikrofonpegel")}
            min={0}
            max={0.15}
            value={level}
            className="recorder-meter"
          />
          <div className="inline-actions">
            <button onClick={() => capture.current?.abort()} disabled={pending}>
              <Square size={16} />
              {tr("Aufnahme beenden")}
            </button>
            <button
              onClick={() => {
                discard.current = true;
                capture.current?.abort();
              }}
            >
              <Trash2 size={16} />
              {tr("Verwerfen")}
            </button>
          </div>
        </>
      )}
      {blob && (
        <>
          <audio
            controls
            src={url}
            className="media-player"
            aria-label={tr("Aufnahme vor dem Speichern anhören")}
          />
          <div className="inline-actions">
            <button
              className="primary"
              disabled={disabled || saving}
              onClick={async () => {
                if (saving) return;
                setSaving(true);
                setError("");
                try {
                  await save(
                    blob,
                    "Meeting " +
                      new Date().toISOString().replace(/[:.]/g, "-") +
                      ".wav",
                  );
                  setBlob(null);
                } catch (e) {
                  setError((e as Error).message);
                } finally {
                  setSaving(false);
                }
              }}
            >
              <Upload size={17} />
              {tr(saving ? "Wird gespeichert …" : "Aufnahme speichern")}
            </button>
            <button disabled={saving} onClick={() => setBlob(null)}>
              <Trash2 size={16} />
              {tr("Verwerfen")}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
