import { useEffect, useState } from "react";
import { ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

type Rule = { collection: string; allowed: boolean | null; edit_notes: boolean; revision: number };
export function KnowledgePermissions({workspace, collection, disabled, changed}: {
  workspace: string; collection: string; disabled: boolean; changed: () => void;
}) {
  const [rules, setRules] = useState<Rule[]>([]), [error, setError] = useState(""),
    [busy, setBusy] = useState(false), [ready, setReady] = useState(false);
  useEffect(() => {
    let active = true;
    setReady(false); setError("");
    api<Rule[]>("/knowledge-permissions?workspace=" + workspace).then(rows => {
      if (active) { setRules(rows); setReady(true); }
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [workspace, collection]);
  const own = rules.find(r => r.collection === collection);
  const inherited = [...rules].filter(r => r.allowed !== null && collection.startsWith(r.collection + "/"))
    .sort((a,b) => b.collection.length-a.collection.length)[0];
  return <details className="knowledge-consent">
    <summary><ShieldCheck size={16}/>{tr("Sammlungsfreigabe")} · {collection}</summary>
    <p>{tr("Lumen darf freigegebene Notizen als KI-Kontext verwenden. Dies gilt für bestehende und neue Notizen einschließlich Untersammlungen. Einzelne Notizen können ausgeschlossen werden.")}</p>
    <label>{tr("Auf Lumen Server")}
      <select aria-label={tr("Sammlungsfreigabe")} disabled={disabled || busy || !ready}
        value={own?.allowed == null ? "inherit" : String(own.allowed)} onChange={async e => {
          const allowed = e.target.value === "inherit" ? null : e.target.value === "true";
          setBusy(true); setError("");
          try {
            await api("/knowledge-permissions?workspace=" + workspace,
              {collection, allowed, edit_notes: false, revision: own?.revision || 0}, "PUT");
            setRules(await api("/knowledge-permissions?workspace=" + workspace)); changed();
          } catch (e) { setError((e as Error).message); }
          finally { setBusy(false); }
        }}>
        <option value="inherit">{tr(inherited?.allowed ? "Von übergeordneter Sammlung: freigegeben" : "Keine eigene Freigabe")}</option>
        <option value="true">{tr("Für Lumen freigeben")}</option>
        <option value="false">{tr("Für Lumen sperren")}</option>
      </select>
    </label>
    {own?.allowed === true && <label className="knowledge-consent-toggle"><input type="checkbox" checked={own.edit_notes} disabled={disabled || busy || !ready}
      onChange={async e => {
        setBusy(true); setError("");
        try {
          await api("/knowledge-permissions?workspace="+workspace,
            {collection,allowed:true,edit_notes:e.target.checked,revision:own.revision},"PUT");
          setRules(await api("/knowledge-permissions?workspace="+workspace)); changed();
        } catch(e) {setError((e as Error).message);}
        finally {setBusy(false);}
      }}/>{tr("Notizänderungen automatisch übernehmen")}</label>}
    {own?.edit_notes && <small>{tr("Lumen darf bestehende freigegebene Notizen hier überarbeiten. Änderungen erscheinen im Auftrag und lassen sich rückgängig machen. Löschen bleibt ausgeschlossen.")}</small>}
    <small>{tr("Einzelfreigaben bleiben erhalten. Der Notizabgleich erteilt keine KI-Freigabe auf anderen Geräten.")}</small>
    {error && <p role="alert" className="error">{error}</p>}
  </details>;
}
