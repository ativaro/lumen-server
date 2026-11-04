import { tr } from "./i18n";
export const deviceRights: Record<string, string> = {
  projects: "Projekte synchronisieren",
  drive: "Lumen Drive synchronisieren",
  drive_sharing: "Eigene Drive-Freigaben verwalten",
  notes: "Notizen synchronisieren",
  code: "Lumen Code",
  translate: "Lumen Compose",
  media: "Lumen Audio Studio",
  vault_sync: "Verschlüsselten Tresor abgleichen",
  approvals: "Serveränderungen am Desktop freigeben",
  device_control: "Eigene Servergeräte verwalten",
  manage: "Lumen-Dienste und Updates verwalten",
  wake: "Geräte im lokalen Netzwerk aufwecken",
  services: "Freigegebene Dienstzugänge",
  inbox: "Mailkonten lesen und Entwürfe vorschlagen",
  household: "Haushaltseinträge lesen und bearbeiten",
  backup: "Verschlüsselte Sicherungen",
  tasks: "Serveraufträge",
  artifacts: "Ergebnisdateien",
  memory: "Bestätigtes Gedächtnis",
  preferences_sync: "Persönliche Einstellungen synchronisieren",
  memory_sync: "Persönliches Gedächtnis synchronisieren",
  notifications: "Benachrichtigungen",
  desktop: "Übergaben an diesen Desktop",
  browser: "Getrennte Browsersitzungen auf diesem Desktop",
  system_read: "Systemabfragen ohne weitere Rückfragen",
};

export function DeviceRights({
  selected,
  onChange,
  disabled = false,
}: {
  selected: string[];
  onChange: (rights: string[]) => void;
  disabled?: boolean;
}) {
  return (
    <fieldset className="device-rights" disabled={disabled}>
      <legend>{tr("Freigegebene Fähigkeiten")}</legend>
      {Object.entries(deviceRights).map(([key, label]) => (
        <label key={key}>
          <input
            type="checkbox"
            checked={selected.includes(key)}
            onChange={(e) =>
              onChange(
                e.target.checked
                  ? [...selected, key]
                  : selected.filter((x) => x !== key),
              )
            }
          />
          {tr(label)}
        </label>
      ))}
    </fieldset>
  );
}
