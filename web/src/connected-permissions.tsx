import { useEffect, useState } from "react";
import { ShieldCheck, ArrowRight } from "lucide-react";
import { api, type Space } from "./api";
import { tr } from "./i18n";
import { KnowledgePermissions } from "./knowledge-permissions";

export function ConnectedPermissions({space, navigate}: {space: Space; navigate: (page: string) => void}) {
  const [collections, setCollections] = useState<{name: string}[]>([]),
    [selected, setSelected] = useState(""), [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setSelected(""); setError(""); setCollections([]);
    api<{name: string}[]>("/note-collections?workspace="+space.id).then(rows => {
      if (active) setCollections(rows.filter(row => row.name));
    }).catch(e => {if (active) setError(e.message);});
    return () => {active=false;};
  }, [space.id]);
  return <section className="panel form-panel" aria-label={tr("Lumen Freigaben")}>
    <h2><ShieldCheck size={20}/> {tr("Lumen Freigaben")}</h2>
    <p>{tr("Du legst den Rahmen fest. Lumen prüft die aktuellen Rechte vor der Ausführung. Synchronisierung und KI-Nutzung bleiben getrennt.")}</p>
    <label>{tr("Wissenssammlung")}
      <select value={selected} onChange={e => setSelected(e.target.value)}>
        <option value="">{tr("Sammlung auswählen …")}</option>
        {collections.map(row => <option key={row.name}>{row.name}</option>)}
      </select>
    </label>
    {selected && <KnowledgePermissions key={space.id+selected} workspace={space.id} collection={selected}
      disabled={space.role !== "manager"} changed={() => {}} />}
    {error && <p className="error" role="alert">{error}</p>}
    <div className="inline-actions">
      <button onClick={() => navigate("devices")}>{tr("Geräte und Abgleich")} <ArrowRight size={16}/></button>
      <button onClick={() => navigate("routines")}>{tr("Automationen verwalten")} <ArrowRight size={16}/></button>
      <button onClick={() => navigate("tasks")}>{tr("Aufträge und Änderungen")} <ArrowRight size={16}/></button>
    </div>
    {space.private && <small>{tr("Dienstzugänge findest du unter Persönlich → Dienstzugänge. Tokens bleiben im geschützten Dienstzugriff und werden nicht an das Modell übergeben.")}</small>}
  </section>;
}
