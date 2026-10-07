import { useEffect, useState } from "react";
import { Users, Trash2 } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
export type SharedVault = {
  id: string;
  title: string;
  epoch: number;
  role: "owner" | "reader" | "editor";
};
type Member = { user_id: string; name: string; role: string };
export function VaultSharing({
  vault,
  busy,
  run,
  revoke,
}: {
  vault: SharedVault;
  busy: boolean;
  run: (f: () => Promise<void>) => Promise<void>;
  revoke: (id: string, password: string) => Promise<void>;
}) {
  const [members, setMembers] = useState<Member[]>([]),
    [removing, setRemoving] = useState<Member | null>(null);
  const load = async () =>
    setMembers(await api(`/vault/shared/${vault.id}/members`));
  useEffect(() => {
    void run(load);
  }, [vault.id]);
  return (
    <section className="vault-sharing">
      <h3>
        <Users size={20} />
        {tr("Freigaben")}
      </h3>
      <p>
        {tr(
          "Nur diese Lumen-Konten erhalten Zugriff. Die gemeinsame Tresorpassphrase teilst du ihnen über einen getrennten sicheren Weg mit.",
        )}
      </p>
      {members.map((m) => (
        <div className="list-row" key={m.user_id}>
          <span>
            <strong>{m.name}</strong>
            <small>
              {tr(m.role === "editor" ? "Lesen und bearbeiten" : "Nur lesen")}
            </small>
          </span>
          {vault.role === "owner" && (
            <button
              disabled={busy}
              aria-label={tr("Zugriff entziehen") + ": " + m.name}
              onClick={() => setRemoving(m)}
            >
              <Trash2 size={18} />
            </button>
          )}
        </div>
      ))}
      {!members.length && <p>{tr("Noch keine weiteren Mitglieder.")}</p>}
      {vault.role === "owner" && (
        <form
          className="vault-inline"
          onSubmit={(e) => {
            e.preventDefault();
            const form = e.currentTarget,
              data = new FormData(form);
            void run(async () => {
              await api(`/vault/shared/${vault.id}/members`, {
                email: data.get("email"),
                role: data.get("role"),
              });
              form.reset();
              await load();
            });
          }}
        >
          <label>
            {tr("E-Mail des Lumen-Kontos")}
            <input name="email" type="email" required disabled={busy} />
          </label>
          <label>
            {tr("Rechte")}
            <select name="role" disabled={busy}>
              <option value="reader">{tr("Nur lesen")}</option>
              <option value="editor">{tr("Lesen und bearbeiten")}</option>
            </select>
          </label>
          <button disabled={busy} className="primary">
            {tr("Freigeben")}
          </button>
        </form>
      )}
      {removing && (
        <form
          className="panel vault-revoke"
          onSubmit={(e) => {
            e.preventDefault();
            const form = e.currentTarget,
              data = new FormData(form);
            const password = String(data.get("password"));
            if (password !== data.get("confirmation")) {
              form
                .querySelector<HTMLInputElement>("[name=confirmation]")!
                .setCustomValidity(
                  tr("Die Passphrasen stimmen nicht überein."),
                );
              form.reportValidity();
              return;
            }
            void run(async () => {
              await revoke(removing.user_id, password);
              form.reset();
              setRemoving(null);
              await load();
            });
          }}
        >
          <h3>
            {tr("Zugriff entziehen")}: {removing.name}
          </h3>
          <p>
            {tr(
              "Neue Tresorstände werden mit einer neuen Passphrase geschützt. Bereits bekannte Passwörter oder heruntergeladene Kopien können nicht zurückgerufen werden.",
            )}
          </p>
          <label>
            {tr("Neue gemeinsame Passphrase")}
            <input
              name="password"
              type="password"
              autoComplete="off"
              minLength={16}
              maxLength={512}
              required
              disabled={busy}
            />
          </label>
          <label>
            {tr("Passphrase wiederholen")}
            <input
              name="confirmation"
              type="password"
              autoComplete="off"
              minLength={16}
              maxLength={512}
              required
              disabled={busy}
              onChange={(e) => e.target.setCustomValidity("")}
            />
          </label>
          <div className="vault-inline">
            <button disabled={busy} className="primary">
              {tr("Neu verschlüsseln und Zugriff entziehen")}
            </button>
            <button type="button" onClick={() => setRemoving(null)}>
              {tr("Abbrechen")}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
