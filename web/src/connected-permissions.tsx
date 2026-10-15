import { ShieldCheck, ArrowRight } from "lucide-react";
import { tr } from "./i18n";

export function ConnectedPermissions({ navigate }: { navigate: (page: string) => void }) {
  return <section className="panel form-panel" aria-label={tr("Lumen Freigaben")}>
    <h2><ShieldCheck size={20}/> {tr("Lumen Freigaben")}</h2>
    <p>{tr("Du legst den Rahmen fest. Lumen prüft die aktuellen Rechte vor der Ausführung. Synchronisierung und KI-Nutzung bleiben getrennt.")}</p>
    <p>{tr("Öffne die jeweilige Notiz in Lumen Notes, um ihre Freigabe und die Freigabe ihrer Sammlung zu verwalten.")}</p>
    <div className="inline-actions">
      <button onClick={() => navigate("note")}>{tr("Freigaben in Notes verwalten")} <ArrowRight size={16}/></button>
      <button onClick={() => navigate("devices")}>{tr("Geräte und Abgleich")} <ArrowRight size={16}/></button>
      <button onClick={() => navigate("routines")}>{tr("Automationen verwalten")} <ArrowRight size={16}/></button>
      <button onClick={() => navigate("tasks")}>{tr("Aufträge und Änderungen")} <ArrowRight size={16}/></button>
    </div>
    <small>{tr("Dienstzugänge findest du unter Persönlich → Dienstzugänge. Tokens bleiben im geschützten Dienstzugriff und werden nicht an das Modell übergeben.")}</small>
  </section>;
}
