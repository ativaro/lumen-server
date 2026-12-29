import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr, useLanguage } from "./i18n";

type Choice = { languages: string[]; offered: { code: string; tag: string }[] };

/** The languages scans and photos are read in, a row of its own under "Sprache". English is always read with them. */
export function TextLanguages() {
  const language = useLanguage();
  const [choice, setChoice] = useState<Choice>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [next, setNext] = useState("");
  const select = useRef<HTMLSelectElement>(null);

  async function ask(languages?: string[]) {
    setBusy(true);
    try {
      setChoice(await api<Choice>("/me/text-languages", languages && { languages }, languages && "PUT"));
      setError("");
      setNext("");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void ask();
  }, []);
  // The pressed button goes away or is locked: the keyboard stays at the choice.
  function save(languages: string[]) {
    select.current?.focus();
    void ask(languages);
  }

  const names = new Intl.DisplayNames([language], { type: "language" });
  const name = (code: string) => {
    const tag = choice?.offered.find((row) => row.code === code)?.tag;
    return (tag && names.of(tag)) || code;
  };
  const others = (choice?.offered ?? [])
    .filter((row) => !choice?.languages.includes(row.code))
    .sort((a, b) => name(a.code).localeCompare(name(b.code), language));

  return (
    <div className="settings-row text-languages">
      <span>
        <strong>{tr("Sprachen in Scans und Fotos")}</strong>
        <small>{tr("Englisch liest Lumen immer dazu.")}</small>
        {error && <small role="alert">{tr(error)}</small>}
      </span>
      {choice?.languages && (
        <div>
          <ul>
            {choice.languages.map((code) => (
              <li key={code}>
                {name(code)}
                <button
                  type="button"
                  className="text-button"
                  disabled={busy}
                  aria-label={tr("{0} entfernen").replace("{0}", () => name(code))}
                  onClick={() => save(choice.languages.filter((other) => other !== code))}
                >
                  {tr("Entfernen")}
                </button>
              </li>
            ))}
          </ul>
          <div className="text-languages-add">
            <select
              ref={select}
              value={next}
              aria-label={tr("Sprache hinzufügen")}
              onChange={(event) => setNext(event.target.value)}
            >
              <option value="" disabled>
                {tr("Sprache hinzufügen")}
              </option>
              {others.map((row) => (
                <option key={row.code} value={row.code}>
                  {name(row.code)}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="secondary"
              disabled={busy || !next}
              onClick={() => save([...choice.languages, next])}
            >
              {tr("Hinzufügen")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
