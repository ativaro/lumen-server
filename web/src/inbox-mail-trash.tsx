// The trash folder at the mail provider (rust/src/purge/mail.rs): ask what is there, then delete exactly that, one
// signed portion after the other. The page stays usable meanwhile; whatever is not sent stays where it is.
import {useRef, useState} from "react";
import {api} from "./api";
import {locale, tr} from "./i18n";
import {PurgeDialog} from "./purge";
import {forgetOfflineMails} from "./inbox-offline-store";

type Portion = {uids:number[]; confirmation:string};
type Shown = {total:number; names:string[]; folder:string; validity:number; portions:Portion[]};
type Done = {deleted:number; left:number; unknown?:boolean; marked?:boolean; kept?:boolean; forgotten?:string[]};

export function useMailPurge(account:{id:string; address:string}|undefined, user:string|undefined, finished:(gone:string[], refused?:string)=>void) {
  // The page may have moved on to another folder while portions run: what is shown then is its latest render.
  const latest = useRef(finished);
  latest.current = finished;
  const [shown, setShown] = useState<Shown|null>(null);
  const [status, setStatus] = useState("");
  const [running, setRunning] = useState(false);
  async function ask(ids?:string[]) {
    setStatus("");
    setShown(await api<Shown>("/trash/mail", {account:account?.id, ...(ids ? {ids} : {})}));
  }
  async function confirm() {
    if (!shown) return;
    const {folder, validity, portions, total} = shown;
    setShown(null); setRunning(true);
    const count = (n:number) => n.toLocaleString(locale()), gone:string[] = [];
    let deleted = 0, refused:string|undefined;
    for (const portion of portions) {
      setStatus(tr("Wird endgültig gelöscht: {0} von {1}").replace("{0}", count(deleted)).replace("{1}", count(total)));
      try {
        const done = await api<Done>("/trash/mail", {account:account?.id, folder, validity, ...portion});
        deleted += done.deleted;
        gone.push(...done.forgotten || []);
        if (done.unknown) refused = unknown();
        else if (done.kept) refused = tr("Beim Mailanbieter gelöscht. Lumens eigene Reste entfernt Lumen in Kürze selbst.");
        else if (done.left) refused = tr(done.marked ? "Der Mailserver hat nicht alle Mails gelöscht. Die übrigen können zum Löschen markiert sein." : "Der Mailserver hat nicht alle Mails gelöscht.");
      } catch (e) {
        // Without an answer from Lumen itself nobody knows whether the portion was carried out.
        const status = (e as {status?:number}).status;
        refused = !status || status === 500 || status === 504 ? unknown() : (e as Error).message;
      }
      if (refused) break;
    }
    await forgetOfflineMails(user, gone).catch(()=>{});
    setRunning(false);
    setStatus(counted(deleted));
    latest.current(gone, refused);
  }
  const unknown = () => tr("Die Verbindung brach ab. Ob die übrigen Mails gelöscht sind, ist unbekannt; sie können zum Löschen markiert sein. Bitte das Postfach neu laden.");
  const counted = (n:number) => n === 1 ? tr("1 Mail endgültig gelöscht.") : tr("{0} Mails endgültig gelöscht.").replace("{0}", n.toLocaleString(locale()));
  const dialog = shown && <PurgeDialog busy={false} total={shown.total}
    rows={shown.names.map((name, index) => ({key:String(index), name:name || tr("Ohne Betreff")}))}
    warning={tr("Beim Mailanbieter gibt es kein Zurück. Ältere Serversicherungen enthalten Angaben zu den Mails, bis sie ablaufen. Was du daraus gemacht hast, bleibt. Gespräche behalten ihren Text.")}
    about={<p>{tr("Die Mails werden bei {0} gelöscht, auch für andere Mailprogramme.").replace("{0}", () => account?.address || "")}</p>}
    cancel={()=>setShown(null)} confirm={()=>void confirm()}/>;
  return {ask, dialog, status, running};
}
