import { useEffect, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type Rule = { collection: string; allowed: boolean | null; edit_notes: boolean; revision: number };
export function KnowledgePermissions({documentId, collection, disabled, changed}: {
  documentId?: string; collection: string; disabled: boolean; changed: () => void;
}) {
  const endpoint = "/knowledge-permissions" + (documentId ? "?document_id=" + encodeURIComponent(documentId) : "");
  const [rules, setRules] = useState<Rule[]>([]), [error, setError] = useState(""),
    [busy, setBusy] = useState(false), [ready, setReady] = useState(false);
  useEffect(() => {
    let active = true;
    setReady(false); setError("");
    api<Rule[]>(endpoint).then(rows => {
      if (active) { setRules(rows); setReady(true); }
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [endpoint, collection]);
  const own = rules.find(r => r.collection === collection);
  const inherited = [...rules].filter(r => r.allowed !== null && collection.startsWith(r.collection + "/"))
    .sort((a,b) => b.collection.length-a.collection.length)[0];
  return <details className="knowledge-consent">
    <summary><ShieldCheck size={16}/>{tr("Lumen-Zugriff auf die Sammlung")} · {collection}</summary>
    <p>{tr("Diese Regel gilt für vorhandene und neue Notizen in dieser Sammlung. Untersammlungen übernehmen sie, bis sie eine eigene Regel haben. Die Einstellung an einer einzelnen Notiz hat Vorrang.")}</p>
    <label>{tr("Notizen als KI-Kontext verwenden")}
      <select aria-label={tr("Lumen-Zugriff auf die Sammlung")} disabled={disabled || busy || !ready}
        value={own?.allowed == null ? "inherit" : String(own.allowed)} onChange={async e => {
          const allowed = e.target.value === "inherit" ? null : e.target.value === "true";
          setBusy(true); setError("");
          try {
            await api(endpoint,
              {collection, allowed, edit_notes: false, revision: own?.revision || 0}, "PUT");
            setRules(await api(endpoint)); changed();
          } catch (e) { setError((e as Error).message); }
          finally { setBusy(false); }
        }}>
        <option value="inherit">{tr(!ready ? "Regel übernehmen" : inherited?.allowed ? "Erben · Lesen erlaubt" : "Erben · Lesen gesperrt")}</option>
        <option value="true">{tr("Lesen für diese Sammlung erlauben")}</option>
        <option value="false">{tr("Lesen für diese Sammlung sperren")}</option>
      </select>
    </label>
    {own?.allowed === true && <label className="knowledge-consent-toggle"><input type="checkbox" checked={own.edit_notes} disabled={disabled || busy || !ready}
      onChange={async e => {
        setBusy(true); setError("");
        try {
          await api(endpoint,
            {collection,allowed:true,edit_notes:e.target.checked,revision:own.revision},"PUT");
          setRules(await api(endpoint)); changed();
        } catch(e) {setError((e as Error).message);}
        finally {setBusy(false);}
      }}/>{tr("Notizänderungen automatisch übernehmen")}</label>}
    {own?.edit_notes && <small>{tr("Lumen darf bestehende freigegebene Notizen hier überarbeiten. Änderungen erscheinen im Auftrag und lassen sich rückgängig machen. Löschen bleibt ausgeschlossen.")}</small>}
    <small>{tr("Diese Freigabe steuert den KI-Zugriff auf Lumen Server. Der Zugriff anderer Personen wird separat geregelt.")}</small>
    {error && <p role="alert" className="error">{error}</p>}
  </details>;
}
