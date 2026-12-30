import { useEffect, useState } from "react";
import guide from "../../docs/storage.md?url";
import { api } from "./api";
import { tr } from "./i18n";
import type { Storage, Target } from "./storage";

export function missingFolder(target: Target) {
  return target.kind === "filesystem" && !target.held && target.capacity.state === "unavailable";
}

// The restore link leads here after sign-in. Use the same mount and marker checks as the storage page.
export function StorageFolders({ targets }: { targets?: Target[] }) {
  const [storage, setStorage] = useState<Storage>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (targets) return;
    const controller = new AbortController();
    api<Storage>("/storage", undefined, "GET", controller.signal)
      .then(setStorage).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [targets]);
  if (error) return <p role="alert">{error}</p>;
  const folders = (targets ?? storage?.targets ?? []).filter(missingFolder);
  if (!folders.length) return null;
  return <div className="storage-folders storage-offline" role="status">
    <strong>{tr("Diese Ordner sind auf diesem Server nicht erreichbar")}</strong>
    <ul>{folders.map(folder => <li key={folder.id}>{folder.name}</li>)}</ul>
    <p>{tr("Bis die Ordner wieder eingebunden und freigegeben sind, kannst du die Dateien darin nicht öffnen.")}</p>
    <p>{tr("Wie das geht, steht in der Anleitung im Abschnitt „Disk, SMB or NFS“.")} <a href={guide} download="storage.md">{tr("Anleitung auf Englisch herunterladen")}</a></p>
  </div>;
}
