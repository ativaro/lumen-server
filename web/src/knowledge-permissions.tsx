import { useEffect, useState } from "react";
import { Check, LockKeyhole, Shield, ShieldCheck } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import { Menu, menuBelow, type MenuTarget } from "./menu";

type Rule = { collection: string; allowed: boolean | null; edit_notes: boolean; revision: number };
/** The collection's Lumen access as a badge in the list heading; its menu edits the rule. */
export function KnowledgePermissions({documentId, collection, disabled, changed, action}: {
  documentId?: string; collection: string; disabled: boolean; changed: () => void;
  action: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const endpoint = "/knowledge-permissions" + (documentId ? "?document_id=" + encodeURIComponent(documentId) : "");
  const [rules, setRules] = useState<Rule[]>([]),
    [busy, setBusy] = useState(false), [ready, setReady] = useState(false),
    [menu, setMenu] = useState<MenuTarget | null>(null);
  useEffect(() => {
    let active = true;
    setReady(false);
    void action(async () => {
      const rows = await api<Rule[]>(endpoint);
      if (active) { setRules(rows); setReady(true); }
    });
    return () => { active = false; };
  }, [endpoint, collection]);
  const own = rules.find(r => r.collection === collection);
  const inherited = [...rules].filter(r => r.allowed !== null && collection.startsWith(r.collection + "/"))
    .sort((a,b) => b.collection.length-a.collection.length)[0];
  const allowed = own?.allowed ?? inherited?.allowed ?? false;
  const label = tr("Lumen-Zugriff auf die Sammlung") + ": " + tr(!ready ? "wird geladen" : allowed ? "Lesen erlaubt" : "gesperrt");
  async function save(next: boolean | null, edit_notes: boolean) {
    setBusy(true);
    await action(async () => {
      await api(endpoint, {collection, allowed: next, edit_notes, revision: own?.revision || 0}, "PUT");
      setRules(await api(endpoint)); changed();
    });
    setBusy(false);
  }
  const option = (value: boolean | null, text: string) => <button role="menuitemradio" aria-checked={(own?.allowed ?? null) === value}
    disabled={disabled || busy || !ready} onClick={() => void save(value, false)}><Check size={14}/>{tr(text)}</button>;
  return <>
    <button className="knowledge-icon" aria-haspopup="menu" aria-expanded={!!menu} aria-label={label} title={label}
      onClick={e => setMenu(menuBelow(collection, e.currentTarget))}>
      {!ready ? <Shield size={16}/> : allowed ? <ShieldCheck size={16}/> : <LockKeyhole size={16}/>}</button>
    {menu && <Menu target={menu} label={tr("Lumen-Zugriff auf die Sammlung")} close={() => setMenu(null)}>
      <div className="lf-menu-caption">{tr("Lumen-Zugriff auf die Sammlung")} · {collection}</div>
      {option(null, !ready ? "Regel übernehmen" : inherited?.allowed ? "Erben · Lesen erlaubt" : "Erben · Lesen gesperrt")}
      {option(true, "Lesen für diese Sammlung erlauben")}
      {option(false, "Lesen für diese Sammlung sperren")}
      {own?.allowed === true && <><hr/><button role="menuitemcheckbox" aria-checked={own.edit_notes} disabled={disabled || busy || !ready}
        onClick={() => void save(true, !own.edit_notes)}><Check size={14}/>{tr("Notizänderungen automatisch übernehmen")}</button></>}
      {own?.edit_notes && <p>{tr("Lumen darf bestehende freigegebene Notizen hier überarbeiten. Änderungen erscheinen im Auftrag und lassen sich rückgängig machen. Löschen bleibt ausgeschlossen.")}</p>}
      <p>{tr("Diese Regel gilt für vorhandene und neue Notizen in dieser Sammlung. Untersammlungen übernehmen sie, bis sie eine eigene Regel haben. Die Einstellung an einer einzelnen Notiz hat Vorrang.")}</p>
      <p>{tr("Diese Freigabe steuert den KI-Zugriff auf Lumen Server. Der Zugriff anderer Personen wird separat geregelt.")}</p>
    </Menu>}
  </>;
}
