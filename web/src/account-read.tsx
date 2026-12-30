import {useEffect, useState} from "react";
import {api} from "./api";
import {liveRefresh} from "./live-refresh";
import {counted, locale, tr} from "./i18n";

type Store = "mail" | "calendar" | "contacts";
export type ReadCheck = {
  state: "checking" | "ok" | "failed";
  count?: number;
  latest?: string;
  more?: boolean;
  later?: boolean;
  reason?: string;
  since?: string;
};

function when(value: string) {
  const date = new Date(value);
  const day = date.toDateString() === new Date().toDateString() ? tr("heute") : date.toLocaleDateString(locale());
  return day+" "+date.toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit"});
}

function result(store: Store, check?: ReadCheck | null, ended?:boolean) {
  const since = check?.since && tr("Seit {0}.").replace("{0}",when(check.since));
  if (ended) return <>{tr("Neue Anmeldung nötig")}. {since}</>;
  if (!check) return tr("Noch nicht geprüft");
  if (check.state === "checking") return tr("Lumen sieht gerade nach …");
  if (check.state === "failed") {
    // Only words marked as the service's are put into its mouth; Lumen's own reasons are translated.
    const theirs = check.reason?.match(/^Der Dienst hat abgelehnt: ([\s\S]*)/)?.[1];
    const problem = tr(store==="mail" ? "Der Abruf der Mails ist fehlgeschlagen."
      : store==="calendar" ? "Der Kalenderabruf ist fehlgeschlagen."
      : "Der Abruf der Kontakte ist fehlgeschlagen.");
    return <>{problem} {check.reason && <>{tr(theirs ? "Der Dienst meldet" : "Grund:")} <q><bdi>{theirs ?? tr(check.reason)}</bdi></q> </>}
      {since} {tr(check.later ? "Versuch es später noch einmal." : "Prüfe beim Anbieter Zugang und Rechte.")}</>;
  }
  if (check.state !== "ok") return tr("Noch nicht geprüft");
  const count = check.count;
  // A page of contacts is no number of contacts.
  if (store==="contacts" || count == null) return tr("Verbunden. Abruf gelungen.");
  if (store==="calendar") return counted(count,"Verbunden. Einen Kalender gefunden.","Verbunden. {0} Kalender gefunden.");
  const found = check.more
    ? counted(count,"Verbunden. Mindestens eine Mail gefunden.","Verbunden. Mindestens {0} Mails gefunden.")
    : counted(count,"Verbunden. Eine Mail gefunden.","Verbunden. {0} Mails gefunden.");
  return check.latest ? found+" "+tr("Neueste Mail von {0}.").replace("{0}",when(check.latest)) : found;
}

/** The server owns the read. Leaving this view stops only the status requests. */
export function AccountRead({store,id,name,initial,ended}:{store:Store;id:string;name:string;initial?:ReadCheck|null;ended?:boolean}) {
  const [check,setCheck] = useState(initial);
  const [error,setError] = useState("");
  const [retry,setRetry] = useState(0);
  const [sending,setSending] = useState(false);
  const path = "/inbox/read-checks/"+store+"/"+id;
  useEffect(()=>{
    if(ended)return;
    const controller = new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function update() {
      try {
        const next = await api<ReadCheck|null>(path,undefined,undefined,controller.signal);
        if (controller.signal.aborted) return;
        setCheck(next);
        if (next?.state==="checking") timer=setTimeout(update,1000);
      } catch(cause) {
        if(!controller.signal.aborted)setError((cause as Error).message);
      }
    }
    setError("");
    if (!retry) setCheck(initial);
    if (initial?.state==="checking" || store==="contacts" || retry) void update();
    return ()=>{controller.abort();clearTimeout(timer);};
  },[path,store,initial,retry,ended]);
  useEffect(()=>liveRefresh(()=>{
    if(!document.hidden)setRetry(previous=>previous+1);
  },300000,kind=>kind==="inbox.changed"||kind==="calendar.changed"),[]);

  async function again() {
    setError("");
    setSending(true);
    setCheck({state:"checking"});
    try {
      await api(path,{});
      setRetry(previous=>previous+1);
    } catch(cause){setError((cause as Error).message);}
    finally {setSending(false);}
  }
  return <div className="li-account-read">
    <p role="status">{ended?result(store,initial,true):error||result(store,check)}</p>
    {!ended&&<button disabled={sending} className="text-button" type="button" aria-label={tr("Noch einmal prüfen")+": "+name} onClick={()=>void again()}>{tr("Noch einmal prüfen")}</button>}
  </div>;
}
