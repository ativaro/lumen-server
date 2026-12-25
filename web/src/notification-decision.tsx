import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr,locale} from './i18n';
import type {Notice} from './notifications';
type Review={revision:number;call:{id:string;title:string;origin:string;state:string;method:string;path:string;body:unknown;expires:string;can_approve:boolean;unlocked:boolean;current:boolean}};
export function NotificationDecision({notice,close,changed}:{notice:Notice;close:()=>void;changed:(row:Notice)=>void}) {
  const dialog=useRef<HTMLDialogElement>(null),pending=useRef(false);
  const [review,setReview]=useState<Review|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
  async function load(){setBusy(true);setError('');try{setReview(await api<Review>('/notifications/'+notice.id+'/decision'));}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  useEffect(()=>{dialog.current?.showModal();void load();return()=>dialog.current?.close();},[notice.id]);
  async function decide(choice:'approve'|'decline'|'acknowledge') {
    if(!review||pending.current)return;pending.current=true;setBusy(true);setError('');
    try{const result=await api<{state:string;notification:Notice}>('/notifications/'+notice.id+'/decision',{revision:review.revision,choice});changed(result.notification);
      if(['completed','declined'].includes(result.state))close();else{await load();setError(tr('Das Ergebnis ist unklar. Bitte im Dienst prüfen; die Aktion wird nicht wiederholt.'));}}
    catch(e){await load();setError((e as Error).message);}finally{pending.current=false;setBusy(false);}
  }
  return <dialog ref={dialog} className="notification-decision" aria-labelledby="notification-review-title" onCancel={e=>{if(busy)e.preventDefault();else close();}}>
    <span className="eyebrow">{tr('Mitteilungen')}</span><h2 id="notification-review-title">{tr('Konkrete Anfrage prüfen')}</h2>
    {review&&<><h3>{review.call.title}</h3><p className="muted">{review.call.origin}</p>
      {review.call.current?<><p className="notification-request"><strong>{review.call.method}</strong> {review.call.path}</p><pre>{JSON.stringify(review.call.body,null,2)}</pre></>:<p>{tr('Der Dienst wurde geändert. Diese Anfrage kann nicht mehr ausgeführt werden.')}</p>}
      <p className="muted">{tr('Gültig bis')} {new Date(review.call.expires).toLocaleString(locale())}</p>
      {!review.call.unlocked&&<p>{tr('Der Dienstzugang ist gesperrt. Du kannst ihn in den Einstellungen entsperren oder die Anfrage ablehnen.')}</p>}
      {!review.call.can_approve&&<p>{tr('Diese Anfrage ist bereits übernommen, abgelaufen oder nicht mehr ausführbar.')}</p>}
    </>}
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="notification-actions"><button disabled={busy} onClick={close}>{tr('Zurück')}</button>
      {review?.call.state==='pending'&&<button disabled={busy} onClick={()=>void decide('decline')}>{tr('Ablehnen')}</button>}
      {review?.call.can_approve&&<button className="primary" disabled={busy} onClick={()=>void decide('approve')}>{tr('Genau diese Anfrage ausführen')}</button>}
      {review&&['completed','declined'].includes(review.call.state)&&<button className="primary" disabled={busy} onClick={()=>void decide('acknowledge')}>{tr('Gesehen & erledigt')}</button>}
      {error&&<button disabled={busy} onClick={()=>void load()}>{tr('Erneut prüfen')}</button>}
    </div>{busy&&<p role="status">{tr('Wird geprüft …')}</p>}
  </dialog>;
}
