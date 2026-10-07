import { tr } from "./i18n";
import { useEffect, useState } from "react";
import { Folder, File, ArrowUp, Download, Plus } from "lucide-react";
import { api, Space } from "./api";
export function Sources({
  space,
  onActive,
}: {
  space: Space;
  onActive: (active: boolean) => void;
}) {
  const [sources, setSources] = useState<any[]>([]),
    [options, setOptions] = useState<any[]>([]),
    [source, setSource] = useState(""),
    [path, setPath] = useState(""),
    [rows, setRows] = useState<any[]>([]),
    [selected, setSelected] = useState<any>(null),
    [error, setError] = useState(""),
    [truncated, setTruncated] = useState(false);
  const load = () =>
    api<any[]>("/sources?workspace=" + space.id).then(setSources);
  useEffect(() => {
    load().catch((e) => setError(e.message));
    api<any[]>("/source-options")
      .then(setOptions)
      .catch(() => {});
    return () => onActive(false);
  }, [space.id]);
  useEffect(() => {
    onActive(!!source);
    setSelected(null);
    setRows([]);
    if (!source) return;
    let active = true;
    api("/sources/" + source + "/browse?path=" + encodeURIComponent(path))
      .then((data) => {
        if (active) {
          setRows(data.entries);
          setTruncated(data.truncated);
          setError("");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [source, path]);
  const content = (entry: any) =>
    "/api/sources/" +
    source +
    "/content?path=" +
    encodeURIComponent(entry.path);
  return (
    <section className="source-browser">
      <div className="inline-actions">
        <label>
          {tr("Herkunft")}
          <select
            aria-label={tr("Dateiquelle")}
            value={source}
            onChange={(e) => {
              setPath("");
              setSource(e.target.value);
            }}
          >
            <option value="">{tr("Auf diesem Server")}</option>
            {sources.map((s) => (
              <option key={s.id} value={s.id}>
                {s.title}
              </option>
            ))}
          </select>
        </label>
        {options.length > 0 && space.role === "manager" && (
          <details>
            <summary>
              <Plus size={14} />
              {tr("Quelle verbinden")}
            </summary>
            {options.map((s) => (
              <button
                key={s.key}
                onClick={async () => {
                  try {
                    const added = await api("/sources", {
                      workspace_id: space.id,
                      root_key: s.key,
                    });
                    await load();
                    setPath("");
                    setSource(added.id);
                  } catch (e) {
                    setError((e as Error).message);
                  }
                }}
              >
                {s.title}
              </button>
            ))}
          </details>
        )}
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {source && (
        <section className="panel">
          <div className="section-title">
            <p>
              {sources.find((s) => s.id === source)?.title} / {path}
              {tr("· Nur lesen")}
            </p>
            {path && (
              <button
                onClick={() => setPath(path.split("/").slice(0, -1).join("/"))}
              >
                <ArrowUp size={16} />
                {tr("Übergeordnet")}
              </button>
            )}
          </div>
          <div className={selected ? "split" : ""}>
            <div>
              {rows.length === 0 && !error && (
                <p className="muted">{tr("Dieser Ordner ist leer.")}</p>
              )}
              {rows.map((entry) => (
                <button
                  className="list-row"
                  key={entry.path}
                  onClick={() =>
                    entry.directory ? setPath(entry.path) : setSelected(entry)
                  }
                >
                  {entry.directory ? <Folder /> : <File />}
                  <span>
                    <strong>{entry.name}</strong>
                    <small>
                      {entry.directory
                        ? tr("Ordner")
                        : entry.size.toLocaleString() + " Bytes"}
                    </small>
                  </span>
                </button>
              ))}
              {truncated && (
                <p className="muted">
                  {tr(
                    "Die ersten 1.000 Einträge. Öffne einen Unterordner für weitere Dateien.",
                  )}
                </p>
              )}
            </div>
            {selected && (
              <aside className="file-preview">
                <h3>{selected.name}</h3>
                {/\.(png|jpe?g|webp|gif)$/i.test(selected.name) && (
                  <img
                    src={content(selected) + "&preview=true"}
                    alt={selected.name}
                  />
                )}
                <p>
                  {selected.size.toLocaleString()} Bytes ·{" "}
                  {sources.find((s) => s.id === source)?.title}
                </p>
                <a className="secondary" href={content(selected)}>
                  <Download size={16} />
                  {tr("Herunterladen")}
                </a>
              </aside>
            )}
          </div>
        </section>
      )}
    </section>
  );
}
