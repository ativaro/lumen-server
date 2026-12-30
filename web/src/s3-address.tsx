import { useState } from "react";
import { tr } from "./i18n";

type Props = {
  label: string;
  hint?: string;
  backup?: boolean;
  value?: string;
  disabled?: boolean;
  onChange?: (address: string) => void;
};

export function S3Address({ label, hint, backup, value, disabled, onChange }: Props) {
  const [typed, setTyped] = useState("");
  const address = value ?? typed;
  return <label>{label}
    <input name="endpoint" type="url" required autoComplete="off" spellCheck={false}
      placeholder="https://…" disabled={disabled} maxLength={backup ? undefined : 500}
      value={address} onChange={e => (onChange ?? setTyped)(e.target.value)} />
    {hint && <small>{hint}</small>}
    {/^http:\/\//i.test(address) && <small role="status">
      {backup ? tr("Die Sicherung ist verschlüsselt, die HTTP-Verbindung zum Speicher ist ungeschützt.")
        : tr("Die HTTP-Verbindung zum Speicher ist ungeschützt.")}
    </small>}
  </label>;
}
