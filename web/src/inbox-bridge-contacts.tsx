import { useEffect, useRef, useState } from "react";
import { Plus, RefreshCw } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { InboxAccount } from "./inbox-accounts";

type Fields = { name: string; email: string; phone: string; note: string };
type Card = { id: string; revision?: string; fields: Fields };
type Props = { accounts: InboxAccount[]; canCreate: boolean; onDirty: (v: boolean) => void };
const empty = (): Card => ({ id: crypto.randomUUID(), fields: { name: "", email: "", phone: "", note: "" } });
const text = (v: Card) => Object.values(v.fields).filter(Boolean).join("\n");

export function BridgeContacts({ accounts, canCreate, onDirty }: Props) {
  const [selected, setSelected] = useState("");
  const [list, setList] = useState<Card[]>([]),
    [draft, setDraft] = useState<Card>(),
    [conflict, setConflict] = useState<Card | null>();
  const [busy, setBusy] = useState(false),
    [query, setQuery] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [confirming, setConfirming] = useState(false),
    [uncertain, setUncertain] = useState(false);
  const current = useRef<AbortController | null>(null);
  const account = accounts.find((a) => a.id === selected) || accounts[0];
  const path = "/inbox/accounts/" + account?.id + "/address-book";
  const editing = !!draft;
  useEffect(() => {
    onDirty(editing || busy);
    return () => onDirty(false);
  }, [editing, busy, onDirty]);
  useEffect(() => {
    setList([]);
    setDraft(undefined);
    setConfirming(false);
    setConflict(undefined);
    setQuery("");
    setNotice("");
    setUncertain(false);
    if (account) void refresh();
    return () => {
      current.current?.abort();
      current.current = null;
    };
  }, [account?.id]);
  useEffect(() => {
    function focus() {
      if (!editing && !busy && account) void refresh();
    }
    window.addEventListener("focus", focus);
    return () => window.removeEventListener("focus", focus);
  }, [editing, busy, account?.id]);
  async function refresh(change?: { id: string; previous?: string; value?: Fields; delete?: boolean }) {
    if (current.current || !account) return;
    const c = new AbortController();
    current.current = c;
    setBusy(true);
    setError("");
    setNotice("");
    async function read() {
      const rows = await api<Card[]>(path, {}, undefined, c.signal);
      if (c.signal.aborted) return;
      setList(rows);
      setUncertain(false);
      if (draft) {
        const after = rows.find((v) => v.id === draft.id);
        if (draft.revision) setConflict(after || null);
        else setUncertain(true);
      }
    }
    try {
      if (!change) {
        await read();
        return;
      }
      const rows = await api<Card[]>(path, { change }, undefined, c.signal);
      if (!c.signal.aborted) {
        setList(rows);
        edit();
        setNotice(tr("Änderung im Adressbuch bestätigt."));
      }
    } catch (e) {
      if (c.signal.aborted) return;
      setError((e as Error).message);
      if (change) {
        setUncertain(true);
        setConfirming(false);
        if ((e as { status?: number }).status === 409) {
          try {
            await read();
          } catch {
            /* Keep the unsaved draft until the next explicit read. */
          }
        }
      }
    } finally {
      if (!c.signal.aborted) {
        current.current = null;
        setBusy(false);
      }
    }
  }
  function edit(card?: Card) {
    setDraft(card);
    setConfirming(false);
    setUncertain(false);
    setError("");
    setNotice("");
    setConflict(undefined);
  }
  if (!account) return <p>{tr("Persönliche Verbindung fehlt")}</p>;
  const rows = list.filter((v) => text(v).toLocaleLowerCase().includes(query.toLocaleLowerCase()));
  return (
    <section className="li-dav">
      <div className="li-pagehead">
        <div>
          <h3>
            Proton · {account.address}
            <small>{tr("Experimentell")}</small>
          </h3>
          <p>{tr("Änderungen gelten in Lumen und Proton. Beim Öffnen werden die Kontakte neu abgerufen.")}</p>
        </div>
        <div className="inline-actions">
          <button disabled={busy || (!!draft && !uncertain)} onClick={() => void refresh()}>
            <RefreshCw size={16} />
            {tr("Abgleichen")}
          </button>
          {!draft && (
            <button disabled={busy || !canCreate || !!error} onClick={() => edit(empty())}>
              <Plus size={16} />
              {tr("Kontakt hinzufügen")}
            </button>
          )}
        </div>
      </div>
      {accounts.length > 1 && (
        <label>
          {tr("Konto")}
          <select disabled={busy || editing} value={account.id} onChange={(e) => setSelected(e.target.value)}>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.address}
              </option>
            ))}
          </select>
        </label>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {busy ? <p role="status">{tr("Abgleich läuft …")}</p> : notice && <p role="status">{notice}</p>}
      {draft ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy && canCreate && !uncertain && !confirming && conflict === undefined)
              void refresh({ id: draft.id, previous: draft.revision, value: draft.fields });
          }}
        >
          {conflict !== undefined ? (
            <>
              <h3>{tr("Zwei Stände vergleichen")}</h3>
              <div className="compare">
                <div>
                  <strong>{tr("Dein Entwurf")}</strong>
                  <pre>{text(draft)}</pre>
                  {conflict && (
                    <button type="button" onClick={() => edit({ ...conflict, fields: draft.fields })}>
                      {tr("Mit meinem Entwurf weiterarbeiten")}
                    </button>
                  )}
                </div>
                <div>
                  <strong>Proton</strong>
                  <pre>{conflict ? text(conflict) : tr("Kontakt gelöscht")}</pre>
                  <button type="button" onClick={() => edit()}>
                    {tr("Proton-Stand behalten")}
                  </button>
                </div>
              </div>
            </>
          ) : (
            <fieldset disabled={busy || !canCreate || uncertain || confirming}>
              {(["name", "email", "phone", "note"] as const).map((k) => {
                const props = {
                  value: draft.fields[k],
                  onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
                    setDraft({ ...draft, fields: { ...draft.fields, [k]: e.target.value } }),
                };
                return (
                  <label key={k}>
                    {tr({ name: "Name", email: "E-Mail-Adresse", phone: "Telefon", note: "Notiz" }[k])}
                    {k === "note" ? (
                      <textarea rows={5} maxLength={12000} {...props} />
                    ) : (
                      <input
                        required={k === "name"}
                        type={k === "email" ? "email" : "text"}
                        maxLength={k === "name" ? 200 : k === "phone" ? 100 : 254}
                        {...props}
                      />
                    )}
                  </label>
                );
              })}
              <div className="inline-actions">
                <button className="primary">{tr("In Proton speichern")}</button>
                {draft.revision && (
                  <button type="button" onClick={() => setConfirming(true)}>
                    {tr("Löschen")}
                  </button>
                )}
              </div>
            </fieldset>
          )}
          {uncertain && (
            <p role="alert">{tr("Ergebnis unklar. Bitte vor einer weiteren Änderung in Proton prüfen.")}</p>
          )}
          {confirming && (
            <div className="li-notice">
              <p>
                {draft.fields.name} · {tr("Kontakt auch in Proton löschen?")}
              </p>
              <button disabled={busy} type="button" onClick={() => setConfirming(false)}>
                {tr("Behalten")}
              </button>
              <button
                disabled={busy}
                type="button"
                onClick={() => void refresh({ id: draft.id, previous: draft.revision, delete: true })}
              >
                {tr("In Proton löschen")}
              </button>
            </div>
          )}
          <button type="button" disabled={busy} onClick={() => edit()}>
            {tr("Abbrechen")}
          </button>
        </form>
      ) : (
        <>
          <label>
            {tr("Kontakte suchen")}
            <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
          {!rows.length && !busy && !error && <p>{tr("Keine Kontakte gefunden.")}</p>}
          {rows.map((card) => (
            <button className="li-row" key={card.id} disabled={busy || !!error} onClick={() => edit(card)}>
              <strong>{card.fields.name}</strong>
              <span>{card.fields.email || card.fields.phone}</span>
            </button>
          ))}
        </>
      )}
    </section>
  );
}
