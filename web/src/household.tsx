import { useEffect, useRef, useState } from "react";
import {
  Archive,
  CalendarClock,
  FileText,
  House,
  Plus,
  Save,
} from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { calendarDateTime } from "./calendar-month";
import { InChat } from "./chat-links";
import { Empty, PageTitle } from "./ui";

type FileRef = { id: string; name: string; version: number };
type Entry = {
  id: string;
  can_write: boolean;
  kind: string;
  title: string;
  provider: string;
  reference: string;
  starts: string | null;
  due: string | null;
  remind_days: number;
  notes: string;
  file_ids: string[];
  archived: boolean;
  revision: number;
  linked_files?: FileRef[];
};
const kinds: Record<string, string> = {
  contract: "Vertrag",
  device: "Gerät",
  event: "Ereignis",
};

export function Household({
  canCreate,
  canReadFiles,
  onDirty,
  jump,
}: {
  canCreate: boolean;
  canReadFiles: boolean;
  onDirty: (dirty: boolean) => void;
  jump?: string;
}) {
  const [rows, setRows] = useState<Entry[]>([]),
    [files, setFiles] = useState<FileRef[]>([]);
  const [entry, setEntry] = useState<Entry | null>(null),
    [dirty, setDirty] = useState(false);
  const [archived, setArchived] = useState(false),
    [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [more, setMore] = useState(false);
  useEffect(() => {
    onDirty(dirty);
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      onDirty(false);
      window.removeEventListener("beforeunload", warn);
    };
  }, [dirty, onDirty]);
  async function load(offset = 0) {
    const records = await api<Entry[]>(
      `/household?archived=${archived}&offset=${offset}`,
    );
    setRows((old) =>
      offset
        ? [...old, ...records.filter((r) => !old.some((p) => p.id === r.id))]
        : records,
    );
    setMore(records.length === 500);
  }
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void run(async () => {
      await load();
    });
  }, [archived]);
  // A card in Chat & Meet leads to its entry. found among the loaded ones (500 a page), no read of its own.
  const jumped = useRef("");
  useEffect(() => {
    const found = rows.find((row) => row.id === jump);
    if (found && jumped.current !== jump) {
      jumped.current = found.id;
      choose(found);
    }
  }, [jump, rows]);
  useEffect(() => {
    const controller = new AbortController();
    setFiles([]);
    if (canReadFiles) {
      void api<FileRef[]>("/files", undefined, undefined, controller.signal)
        .then((records) => {
          if (!controller.signal.aborted) setFiles(records);
        })
        .catch((e) => {
          if (!controller.signal.aborted) setError((e as Error).message);
        });
    }
    return () => controller.abort();
  }, [canReadFiles, archived]);
  function choose(value: Entry | null) {
    if (dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    setEntry(value);
    setDirty(false);
    setError("");
  }
  function edit(patch: Partial<Entry>) {
    setEntry((old) => old && { ...old, ...patch });
    setDirty(true);
  }
  async function save(value: Entry) {
    const result = await api<Entry>("/household/" + value.id, value, "PUT");
    setEntry({ ...result, linked_files: value.linked_files });
    setDirty(false);
    await load();
  }
  const linked = [
    ...(canReadFiles ? files : []),
    ...(entry?.linked_files || []).filter(
      (f) => !canReadFiles || !files.some((v) => v.id === f.id),
    ),
  ];
  return (
    <>
      <PageTitle
        eyebrow={tr("LUMEN HAUSHALT")}
        title={tr("Alles Wichtige für dein Zuhause.")}
      />
      <div className="inbox-toolbar">
        <div className="inline-actions">
          <button
            className="primary"
            disabled={busy || !canCreate}
            onClick={() =>
              choose({
                id: crypto.randomUUID(),
                can_write: true,

                kind: "contract",
                title: "",
                provider: "",
                reference: "",
                starts: null,
                due: null,
                remind_days: 30,
                notes: "",
                file_ids: [],
                archived: false,
                revision: 0,
              })
            }
          >
            <Plus size={17} />
            {tr("Neuer Eintrag")}
          </button>
        </div>
        <label className="household-archive">
          <input
            type="checkbox"
            checked={archived}
            disabled={busy || dirty}
            onChange={(e) => {
              setArchived(e.target.checked);
              setEntry(null);
            }}
          />
          {tr("Archiv anzeigen")}
        </label>
      </div>
      <p className="muted">
        {tr(
          "Belege und Fristen bleiben in deinem persönlichen Haushalt. An ein Datum unter „Frist / Termin“ erinnert dich Lumen einmal, so viele Tage vorher, wie bei „Vorlauf in Tagen“ steht. Ist dieser Tag schon vorbei, erinnert dich Lumen am Datum selbst.",
        )}
      </p>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {busy && <p role="status">{tr("Wird geladen …")}</p>}
      <div className="household-columns">
        <section className="panel household-list">
          <label className="sr-only" htmlFor="household-filter">
            {tr("Haushalt durchsuchen")}
          </label>
          <input
            id="household-filter"
            type="search"
            placeholder={tr("Titel, Anbieter oder Referenz …")}
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          {!rows.length && (
            <Empty
              icon={House}
              title={tr("Noch keine Einträge.")}
              text={tr(
                "Verträge, Geräte und wichtige Ereignisse an einem Ort.",
              )}
            />
          )}
          {rows
            .filter((r) =>
              [r.title, r.provider, r.reference]
                .join(" ")
                .toLocaleLowerCase()
                .includes(filter.toLocaleLowerCase()),
            )
            .map((r) => (
              <button
                className={
                  "inbox-message " + (entry?.id === r.id ? "active" : "")
                }
                key={r.id}
                disabled={busy}
                onClick={() => choose(r)}
              >
                <strong>{r.title}</strong>
                <small>
                  {tr(kinds[r.kind])}
                  {r.provider ? " · " + r.provider : ""}
                </small>
                {r.due && (
                  <span className="household-due">
                    <CalendarClock size={15} />
                    {calendarDateTime(r.due)}
                  </span>
                )}
              </button>
            ))}
          {more && (
            <button
              disabled={busy}
              onClick={() => run(() => load(rows.length))}
            >
              {tr("Mehr laden")}
            </button>
          )}
        </section>
        <section className="panel household-detail">
          {entry ? (
            <>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(() => save(entry));
              }}
            >
              <fieldset
                className="calendar-fields"
                disabled={busy || !entry.can_write}
              >
                <div className="household-field-pair">
                  <label>
                    {tr("Art")}
                    <select
                      value={entry.kind}
                      onChange={(e) => edit({ kind: e.target.value })}
                    >
                      {Object.entries(kinds).map(([key, value]) => (
                        <option key={key} value={key}>
                          {tr(value)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    {tr("Titel")}
                    <input
                      required
                      maxLength={160}
                      value={entry.title}
                      onChange={(e) => edit({ title: e.target.value })}
                    />
                  </label>
                </div>
                <div className="household-field-pair">
                  <label>
                    {tr("Anbieter / Hersteller")}
                    <input
                      maxLength={160}
                      value={entry.provider}
                      onChange={(e) => edit({ provider: e.target.value })}
                    />
                  </label>
                  <label>
                    {tr("Vertrags- / Seriennummer")}
                    <input
                      maxLength={160}
                      value={entry.reference}
                      onChange={(e) => edit({ reference: e.target.value })}
                    />
                  </label>
                </div>
                <div className="household-field-pair">
                  <label>
                    {tr("Beginn / Kaufdatum")}
                    <input
                      type="date"
                      value={entry.starts || ""}
                      onChange={(e) => edit({ starts: e.target.value || null })}
                    />
                  </label>
                  <label>
                    {tr("Frist / Termin")}
                    <input
                      type="date"
                      value={entry.due || ""}
                      onChange={(e) => edit({ due: e.target.value || null })}
                    />
                  </label>
                </div>
                <label>
                  {tr("Vorlauf in Tagen")}
                  <input
                    type="number"
                    required
                    min={0}
                    max={365}
                    value={entry.remind_days}
                    onChange={(e) =>
                      edit({ remind_days: Number(e.target.value) })
                    }
                  />
                </label>
                <label>
                  {tr("Notizen")}
                  <textarea
                    aria-label={tr("Notizen")}
                    rows={5}
                    maxLength={8000}
                    value={entry.notes}
                    onChange={(e) => edit({ notes: e.target.value })}
                  />
                </label>
                {canReadFiles && <label>
                  {tr("Belege aus Drive auswählen")}
                  <select
                    multiple
                    size={4}
                    value={entry.file_ids}
                    onChange={(e) =>
                      edit({
                        file_ids: Array.from(
                          e.target.selectedOptions,
                          (o) => o.value,
                        ),
                      })
                    }
                  >
                    {linked.map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.name} · v{f.version}
                      </option>
                    ))}
                  </select>
                </label>}
                {canReadFiles && <small className="muted">
                  {tr(
                    "Maximal 20 Belege. Die ausgewählten Dateiversionen bleiben unverändert verknüpft.",
                  )}
                </small>}
                <div className="inline-actions">
                  <button
                    className="primary"
                    disabled={
                      !dirty ||
                      !entry.title.trim() ||
                      entry.file_ids.length > 20
                    }
                  >
                    <Save size={17} />
                    {tr("Speichern")}
                  </button>
                  {entry.revision > 0 && (
                    <button
                      type="button"
                      disabled={dirty}
                      onClick={() =>
                        run(() => save({ ...entry, archived: !entry.archived }))
                      }
                    >
                      <Archive size={17} />
                      {tr(entry.archived ? "Aus Archiv holen" : "Archivieren")}
                    </button>
                  )}
                </div>
              </fieldset>
              <div className="household-links">
                {entry.file_ids.map((id) => (
                  <a
                    key={id}
                    href={"/api/files/" + id + "/content"}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <FileText size={16} />
                    {linked.find((f) => f.id === id)?.name ||
                      tr("Dateiversion")}
                  </a>
                ))}
              </div>
            </form>
            {entry.revision > 0 && !entry.archived && (
              <InChat closed key={entry.id} kind="household" id={entry.id} title={entry.title} />
            )}
            </>
          ) : (
            <Empty
              icon={House}
              title={tr("Dein Haushalt, übersichtlich.")}
              text={tr("Wähle einen Eintrag oder lege den ersten an.")}
            />
          )}
        </section>
      </div>
    </>
  );
}
