import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, CircleCheck, LockKeyhole, Search, ShieldCheck, UserPlus } from "lucide-react";
import { api } from "./api";
import { locale, tr } from "./i18n";
import "./people.css";

type Action = "role" | "disable" | "enable";
type Person = {
  id: string; name: string; email: string; admin: boolean; active: boolean;
  version: number; actions: (Action | "password")[];
};
type Props = { userId: string; invite: () => void };
type Change = { person: Person; action: Action };
type Entry = {
  id: number; created: string; actor_id: string; target_id: string | null;
  kind: Action | "invite" | "password_link"; old_admin: boolean; new_admin: boolean;
};
const pageSize = 8;
const roleName = (admin: boolean) => tr(admin ? "Verwalter" : "Mitglied");

async function accounts(signal: AbortSignal) {
  const people: Person[] = [];
  const ids = new Set<string>();
  let path = "/people";
  for (;;) {
    const rows = await api<Person[]>(path, undefined, "GET", signal);
    if (!Array.isArray(rows)) throw new Error();
    for (const row of rows) {
      if (ids.has(row.id)) throw new Error();
      ids.add(row.id);
      people.push(row);
    }
    if (rows.length < 200) return people;
    path = "/people?after=" + encodeURIComponent(rows[rows.length - 1].id);
  }
}

export function People({ userId, invite }: Props) {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [failure, setFailure] = useState("");
  const [notice, setNotice] = useState("");
  const [history, setHistory] = useState(false);
  const [change, setChange] = useState<Change | null>(null);
  const [linkFor, setLinkFor] = useState<Person | null>(null);
  const [busy, setBusy] = useState(false);
  const [revision, setRevision] = useState(0);
  const search = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    accounts(controller.signal).then(rows => {
      if (!controller.signal.aborted) setPeople(rows);
    }, () => {
      if (controller.signal.aborted) return;
      setFailure(tr("Personen konnten nicht geladen werden."));
    });
    return () => controller.abort();
  }, [revision]);

  function reload() {
    setFailure("");
    setPeople(null);
    setRevision(value => value + 1);
  }

  async function confirm({ person, action }: Change) {
    if (busy) return;
    setBusy(true);
    const body = action === "role" ? {role: person.admin ? "member" : "admin", version: person.version}
      : {version: person.version};
    try {
      await api("/people/" + person.id + "/" + action, body);
      setNotice(person.name + " · " + (action === "role" ? roleName(!person.admin)
        : tr(action === "enable" ? "Konto entsperrt" : "Konto gesperrt")));
      reload();
    } catch (error) {
      const code = (error as { status?: number }).status;
      setFailure(code === 409 ? tr("Das Konto hat sich geändert. Bitte lade die Liste neu.")
        : tr("Die Änderung konnte nicht bestätigt werden. Bitte prüfe den aktuellen Stand."));
    } finally {
      setChange(null);
      setBusy(false);
    }
  }

  const [query, setQuery] = useState("");
  const [role, setRole] = useState("");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(0);
  const first = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (people && notice) search.current?.focus();
  }, [people, notice]);
  if (failure) return <div className="people" role="alert">
    <p>{failure}</p>
    <button className="secondary" onClick={reload}>{tr("Neu laden")}</button>
  </div>;
  if (!people) return <p className="people" role="status">{tr("Personen werden geladen …")}</p>;
  const admins = people.filter(person => person.admin && person.active).length;
  const total = people.length === 1 ? tr("1 Konto") : tr("{0} Konten").replace("{0}", String(people.length));
  const activeAdmins = admins === 1
    ? tr("davon 1 aktiver Verwalter")
    : tr("davon {0} aktive Verwalter").replace("{0}", String(admins));
  const term = query.trim().toLocaleLowerCase();
  const matches = people.filter(person =>
    (!role || role === (person.admin ? "admin" : "member")) &&
    (!status || status === (person.active ? "active" : "blocked")) &&
    (person.name.toLocaleLowerCase().includes(term) || person.email.toLocaleLowerCase().includes(term))
  );
  const current = Math.min(page, Math.max(0, Math.ceil(matches.length / pageSize) - 1));
  const start = current * pageSize;
  const visible = matches.slice(start, start + pageSize);

  function reset() {
    setQuery(""); setRole(""); setStatus(""); setPage(0);
    search.current?.focus();
  }
  function step(delta: number) {
    setPage(current + delta);
    requestAnimationFrame(() => {
      first.current?.focus({preventScroll: true});
      search.current?.scrollIntoView({block: "nearest"});
    });
  }

  return <section className="people" aria-label={tr("Personen und Rollen")}>
    <div className="people-summary">
      <strong>{total} · {activeAdmins}</strong>
      <button className="primary" onClick={invite}><UserPlus size={18} />{tr("Person einladen")}</button>
    </div>
    <div className="people-tabs">
      <button aria-pressed={!history} onClick={() => setHistory(false)}>{tr("Personen")}</button>
      <button aria-pressed={history} onClick={() => { setHistory(true); setNotice(""); }}>{tr("Änderungsprotokoll")}</button>
    </div>
    {history ? <History people={people}/> : <>
    {notice && <p role="status">{notice}</p>}
    {!admins && <p>{tr("Kein aktiver Verwalter in dieser Liste.")}</p>}
    {!people.length ? <p role="status">{tr("Keine Konten vorhanden.")}</p> : <>
      <div className="people-filters">
        <label><Search size={18} />
          <input ref={search} type="search" autoComplete="off" aria-label={tr("Name oder E-Mail suchen")}
            placeholder={tr("Name oder E-Mail suchen")} value={query}
            onChange={event => { setQuery(event.target.value); setPage(0); }} />
        </label>
        <select aria-label={tr("Nach Rolle filtern")} value={role} onChange={event => { setRole(event.target.value); setPage(0); }}>
          <option value="">{tr("Alle Rollen")}</option>
          <option value="admin">{tr("Verwalter")}</option>
          <option value="member">{tr("Mitglied")}</option>
        </select>
        <select aria-label={tr("Nach Status filtern")} value={status} onChange={event => { setStatus(event.target.value); setPage(0); }}>
          <option value="">{tr("Alle Status")}</option>
          <option value="active">{tr("Aktiv")}</option>
          <option value="blocked">{tr("Gesperrt")}</option>
        </select>
      </div>
      {!matches.length ? <div className="people-empty">
        <p role="status">{tr("Keine Person gefunden")}</p>
        <button className="secondary" onClick={reset}>{tr("Suche und Filter zurücksetzen")}</button>
      </div> : <>
        <div className="people-row people-columns" aria-hidden="true">
          <span>{tr("Person")}</span><span>{tr("Serverrolle")}</span><span>{tr("Status")}</span><span>{tr("Aktionen")}</span>
        </div>
        <ul>
          {visible.map((person, index) => <li key={person.id} className="people-row" tabIndex={-1} ref={index === 0 ? first : null}>
            <div className="people-identity">
              <span aria-hidden="true">{person.name.trim().split(/\s+/).slice(0, 2).map(part => Array.from(part)[0]).join("")}</span>
              <div><strong>{person.name}</strong><small>{person.email}</small></div>
            </div>
            <span className="people-role">
              <span className="sr-only">{tr("Serverrolle")} </span>
              {person.admin && <ShieldCheck size={16} />}
              {tr(person.admin ? "Verwalter" : "Mitglied")}
            </span>
            <span className="people-status" data-active={person.active}>
              {person.active ? <CircleCheck size={16} /> : <LockKeyhole size={16} />}
              {tr(person.active ? "Aktiv" : "Gesperrt")}
            </span>
            <div className="people-actions">
              {person.id === userId ? tr("Dein Konto")
                : person.active && person.admin && admins <= 1 ? tr("Letzter aktiver Verwalter")
                : person.actions.map(action => {
                  const title = tr(action === "role" ? "Rolle ändern" : action === "password" ? "Link für neues Passwort"
                    : action === "enable" ? "Entsperren" : "Sperren");
                  return <button key={action} className={action === "role" ? "secondary" : ""}
                    aria-label={title + " · " + person.name + " · " + person.email}
                    onClick={event => {
                      event.currentTarget.focus();
                      if (action === "password") setLinkFor(person);
                      else setChange({person, action});
                    }}>{title}</button>;
                })}
            </div>
          </li>)}
        </ul>
        <div className="people-pager">
          <span role="status">{start + 1}–{start + visible.length} {tr("von")} {matches.length}</span>
          {matches.length > pageSize && <>
            <button className="secondary" disabled={!current} onClick={() => step(-1)}><ChevronLeft size={16} />{tr("Zurück")}</button>
            <button className="secondary" disabled={start + pageSize >= matches.length} onClick={() => step(1)}>{tr("Weiter")}<ChevronRight size={16} /></button>
          </>}
        </div>
      </>}
    </>}
    </>}
    {change && <Confirmation change={change} busy={busy} cancel={() => setChange(null)} confirm={confirm}/>}
    {linkFor && <PasswordLink person={linkFor} close={() => setLinkFor(null)}/>}
  </section>;
}

/** One sentence before, and the link once: the server keeps only its hash. */
function PasswordLink({ person, close }: { person: Person; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [failure, setFailure] = useState("");
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);
  async function make() {
    setBusy(true);
    setFailure("");
    try {
      setLink((await api<{ link: string }>("/people/" + person.id + "/password-link", {})).link);
    } catch (error) {
      setFailure(tr((error as Error).message));
    } finally {
      setBusy(false);
    }
  }
  return <dialog className="people-confirm" ref={dialog} aria-labelledby="people-link-title"
    onCancel={event => { event.preventDefault(); if (!busy) close(); }}>
    <h2 id="people-link-title">{tr("Link für neues Passwort")}</h2>
    <p><strong>{person.name}</strong><br/>{person.email}</p>
    <div>
      <strong>{tr("Wer den Link hat, kommt in dieses Konto. Gib ihn nur der Person selbst.")}</strong>
      {link ? <>
        <code>{link}</code>
        <p>{tr("Er gilt eine Stunde und nur einmal und wird nur jetzt angezeigt. Die Person öffnet ihn und gibt ihre E-Mail-Adresse und ein neues Passwort ein.")}</p>
      </> : <p>{tr("Mit dem neuen Passwort wird das Konto überall abgemeldet, verbundene Geräte werden getrennt, zweiter Faktor und alte Codes verfallen; der Tresor behält seine eigene Passphrase.")}</p>}
    </div>
    {!link && <small>{tr("Die Person bekommt eine Mitteilung und sieht, wer den Link erstellt hat.")}</small>}
    {failure && <p role="alert">{failure}</p>}
    <footer>
      {link ? <>
        {navigator.clipboard && <button className="secondary" onClick={() => void navigator.clipboard.writeText(link).then(() => setCopied(true))}>
          {tr(copied ? "Link kopiert" : "Link kopieren")}</button>}
        {/* It stands where „Link erstellen“ stood: the second click of a double click must not take the link away. */}
        <button className="primary" autoFocus onClick={event => { if (event.detail < 2) close(); }}>{tr("Fertig")}</button>
      </> : <>
        <button className="secondary" disabled={busy} onClick={close}>{tr("Abbrechen")}</button>
        <button className="primary" disabled={busy} onClick={() => void make()}>{tr("Link erstellen")}</button>
      </>}
    </footer>
  </dialog>;
}

function Confirmation({ change, busy, cancel, confirm }: {
  change: Change; busy: boolean; cancel: () => void; confirm: (change: Change) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const { person, action } = change;
  const lock = action === "disable", unlock = action === "enable";
  const title = tr(lock ? "Person sperren?" : unlock ? "Person entsperren?" : "Rolle ändern?");
  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    return () => node.close();
  }, []);
  return <dialog className="people-confirm" ref={dialog} aria-labelledby="people-confirm-title"
    onCancel={event => { event.preventDefault(); if (!busy) cancel(); }}>
    <h2 id="people-confirm-title">{title}</h2>
    <p><strong>{person.name}</strong><br/>{person.email}</p>
    <div>
      <strong>{lock ? tr("Aktiv") : unlock ? tr("Gesperrt") : roleName(person.admin)} → {lock ? tr("Gesperrt") : unlock ? tr("Aktiv") : roleName(!person.admin)}</strong>
      <p>{lock ? tr("Die Sitzungen enden sofort. Die Person kann sich nicht mehr anmelden. Daten und Freigaben bleiben erhalten. Du kannst sie später wieder entsperren.")
        : unlock ? tr("Die Person kann sich wieder anmelden, mit derselben Rolle wie vorher. Frühere Sitzungen und verbundene Geräte kommen nicht zurück. Ihre Routinen und Automationen laufen wieder. Ihre Gastlinks gelten wieder, soweit sie nicht verfallen sind, und wer ihren Infrastruktur-Bestand mitbetreut, sieht ihn wieder. Geplante Mails, die im Browser bestätigt wurden, werden gesendet, auch wenn ihr Termin vorbei ist. Am iPhone oder in Lumen Desktop bestätigte muss die Person neu bestätigen.")
        : person.admin ? tr("Die Person verliert sofort den Zugriff auf die Verwaltung.")
        : tr("Diese Person kann sofort andere Konten sperren, Rollen vergeben und den Server verwalten.")}</p>
    </div>
    <small>{tr("Projektrollen und private Inhalte bleiben unverändert.")}</small>
    <footer>
      <button className="secondary" disabled={busy} onClick={cancel}>{tr("Abbrechen")}</button>
      <button className="primary" disabled={busy} onClick={() => confirm(change)}>{tr(lock ? "Person sperren" : unlock ? "Person entsperren" : "Rolle ändern")}</button>
    </footer>
  </dialog>;
}

function History({ people }: { people: Person[] }) {
  const [pages, setPages] = useState<number[]>([]);
  const [data, setData] = useState<{items: Entry[]; next: number | null} | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (failed) return;
    const controller = new AbortController();
    const before = pages.at(-1);
    api("/people/history" + (before ? "?before=" + before : ""), undefined, "GET", controller.signal)
      .then(result => {
        if (!controller.signal.aborted) setData(result);
      }, () => {
        if (controller.signal.aborted) return;
        setFailed(true);
      });
    return () => controller.abort();
  }, [pages, failed]);
  if (failed) return <div role="alert">
    <p>{tr("Das Änderungsprotokoll konnte nicht geladen werden.")}</p>
    <button className="secondary" onClick={() => setFailed(false)}>{tr("Neu laden")}</button>
  </div>;
  if (!data) return <p role="status">{tr("Änderungen werden geladen …")}</p>;
  if (!data.items.length) return <p role="status">{tr("Noch keine Änderungen.")}</p>;
  const byId = new Map(people.map(person => [person.id, person]));
  const format = new Intl.DateTimeFormat(locale(), {dateStyle:"medium", timeStyle:"short"});
  return <>
    <p>{tr("Neueste Änderungen zuerst · Ortszeit")}</p>
    <ol className="people-history">
      {data.items.map(entry => {
        const actor = byId.get(entry.actor_id);
        const target = entry.target_id && byId.get(entry.target_id);
        return <li key={entry.id}>
          <div>{target ? <>{target.name}<small>{target.email}</small></> : entry.target_id || tr("Einladung")}</div>
          <div><strong>{entry.kind === "role" ? roleName(entry.old_admin) + " → " + roleName(entry.new_admin)
            : tr(entry.kind === "invite" ? "Einladung erstellt" : entry.kind === "password_link" ? "Link für ein neues Passwort erstellt" : entry.kind === "enable" ? "Konto entsperrt" : "Konto gesperrt")}</strong>
            <small>{tr(entry.kind === "password_link" ? "Erstellt von" : "Geändert von")} {actor ? actor.name + " · " + actor.email : entry.actor_id}</small>
          </div>
          <time dateTime={entry.created}>{format.format(new Date(entry.created))}</time>
        </li>;
      })}
    </ol>
    {(pages.length > 0 || data.next) && <div className="people-pager">
      <span role="status">{tr("Seite")} {pages.length + 1}</span>
      <button className="secondary" disabled={!pages.length} onClick={() => { setData(null); setPages(pages.slice(0, -1)); }}>{tr("Zurück")}</button>
      <button className="secondary" disabled={!data.next} onClick={() => { setData(null); setPages([...pages, data.next!]); }}>{tr("Weiter")}</button>
    </div>}
  </>;
}
