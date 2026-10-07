import { useEffect, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";
type Group = { id: string; name: string; devices: string[] };
export function DeviceGroups({
  selected,
  onSelect,
  disabled,
}: {
  selected: string[];
  onSelect: (ids: string[]) => void;
  disabled: boolean;
}) {
  const [groups, setGroups] = useState<Group[]>([]);
  const [identity, setIdentity] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    api<Group[]>("/device-groups")
      .then((g) => {
        if (live) setGroups(g);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, []);
  async function save(remove = false) {
    setBusy(true);
    setError("");
    try {
      const id = identity || crypto.randomUUID();
      setIdentity(id); // Preserve the same identity after a lost response.
      await api(
        "/device-groups/" + id,
        remove ? undefined : { name, devices: selected },
        remove ? "DELETE" : "PUT",
      );
      setGroups(await api<Group[]>("/device-groups"));
      if (remove) {
        setIdentity("");
        setName("");
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <fieldset disabled={disabled || busy} className="device-group-editor">
      <legend>{tr("Gerätegruppen")}</legend>
      <div className="inline-actions">
        <label>
          {tr("Gruppe auswählen")}
          <select
            aria-label={tr("Gruppe auswählen")}
            value={identity}
            onChange={(e) => {
              setIdentity(e.target.value);
              const g = groups.find((g) => g.id === e.target.value);
              setName(g?.name ?? "");
              if (g) onSelect(g.devices);
            }}
          >
            <option value="">{tr("Neue Gruppe")}</option>
            {groups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          {tr("Gruppenname")}
          <input
            value={name}
            maxLength={90}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <button
          className="secondary"
          disabled={!name.trim() || !selected.length}
          onClick={() => save()}
        >
          {tr("Auswahl speichern")}
        </button>
        {identity && groups.some((g) => g.id === identity) && (
          <button className="secondary" onClick={() => save(true)}>
            {tr("Gruppe entfernen")}
          </button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
    </fieldset>
  );
}
