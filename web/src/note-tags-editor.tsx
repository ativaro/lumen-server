import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

export function NoteTagsEditor({ value, readOnly, onChange }: {value: string; readOnly: boolean; onChange: (body: string) => void}) {
  const [tags, setTags] = useState<string[]>([]), [tag, setTag] = useState("");
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const current = useRef(value); current.current = value;
  const writable = useRef(!readOnly); writable.current = !readOnly;
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api<{tags: string[]}>("/note-drafts/tags", {body: value, action: "list"}, "POST", controller.signal)
        .then(result => { if (!controller.signal.aborted) { setTags(result.tags); setError(""); } })
        .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    }, 400);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [value]);
  async function change(action: "add" | "remove", selected: string) {
    if (readOnly || busy) return;
    const source = value; setBusy(true); setError("");
    try {
      const result = await api<{body: string; tags: string[]}>("/note-drafts/tags", {body: source, action, tag: selected});
      if (!mounted.current) return;
      if (current.current !== source || !writable.current) throw new Error(tr("Der Notiztext wurde inzwischen geändert. Bitte erneut versuchen."));
      onChange(result.body); setTags(result.tags); if (action === "add") setTag("");
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  return <div className="note-tags-editor" aria-label={tr("Tags")}>
    <div className="inline-actions">{tags.map(value => <span className="note-tag" key={value}>#{value}
      {!readOnly && <button type="button" disabled={busy} aria-label={tr("Tag entfernen") + ": " + value} onClick={() => void change("remove", value)}>×</button>}</span>)}
      {!readOnly && <form className="inline-actions" onSubmit={e => { e.preventDefault(); void change("add", tag); }}>
        <input aria-label={tr("Tag hinzufügen")} placeholder={tr("Tag hinzufügen")} value={tag} maxLength={200} disabled={busy} onChange={e => setTag(e.target.value)}/>
        <button type="submit" disabled={busy || !tag.trim()}>{tr("Hinzufügen")}</button>
      </form>}
    </div>
    {error && <p role="alert">{error}</p>}
  </div>;
}
