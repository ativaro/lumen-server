import { useState } from "react";
import { FolderPlus } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

export function SaveToFiles({
  file,
  writable,
}: {
  file: string;
  writable: boolean;
}) {
  const [busy, setBusy] = useState(false),
    [saved, setSaved] = useState(false),
    [error, setError] = useState("");
  return (
    <span>
      <button
        className="secondary"
        disabled={!writable || busy || saved}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            const result = await api("/files/" + file + "/save", {});
            if (result.trashed)
              throw Error(
                tr("Deine gespeicherte Kopie liegt im Papierkorb von Drive."),
              );
            setSaved(true);
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <FolderPlus size={16} />
        {tr(
          saved
            ? "In Drive gespeichert"
            : busy
              ? "Wird gespeichert …"
              : "In Drive speichern",
        )}
      </button>
      {saved && (
        <span role="status" className="muted">
          {" "}
          {tr("Eigenständige Kopie gespeichert.")}
        </span>
      )}
      {error && (
        <span role="alert" className="error">
          {error}
        </span>
      )}
    </span>
  );
}
