import {liveRefresh} from "./live-refresh";
import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import type {InboxMessage} from './inbox-mail';
export type InboxSyncState={revision:number;folders_total:number;folders_done:number;complete:boolean;limited:boolean;error:string;stale?:boolean;validity?:string;checked_at?:string|null;messages?:InboxMessage[];gone?:string[]};
/** What Lumen keeps of one folder, from its own database: no mailbox is contacted. */
export const folderState=(account:string,folder:string,visible:string[],signal:AbortSignal)=>api<InboxSyncState>('/inbox/accounts/'+account+'/sync?'+new URLSearchParams({folder,visible:visible.slice(0,200).join(',')}),undefined,undefined,signal);
/** `live`: the list beside it was just read; without that this line never says the mail is current. */
export function InboxSync({account,folder,visible,canCreate,apply,failed,generation,live}:{account:string;folder:string;visible:string[];canCreate:boolean;apply:(value:InboxSyncState)=>void;failed:(error:unknown)=>void;generation:number;live:boolean}){
 const [state,setState]=useState<InboxSyncState|null>(null),[error,setError]=useState('');
 const current=useRef({apply,failed,visible,canCreate});current.current={apply,failed,visible,canCreate};
 const asked=useRef(false),revision=useRef('');
 useEffect(()=>{const c=new AbortController();let pending=false;revision.current='';asked.current=false;setState(null);setError('');
  async function update(){if(pending||document.hidden)return;pending=true;try{
   const value=await folderState(account,folder,current.current.visible,c.signal);
   if(c.signal.aborted)return;setState(value);setError('');
   if(value.stale&&!asked.current&&current.current.canCreate){asked.current=true;await api('/inbox/accounts/'+account+'/sync',{});}else if(!value.stale)asked.current=false;
   const signature=JSON.stringify([value.revision,value.stale,value.messages?.map(row=>[row.reference_id,row.reference_revision]),value.gone]);
   if(signature!==revision.current){revision.current=signature;current.current.apply(value);}
  }catch(e){if(!c.signal.aborted){if([401,403,404].includes((e as {status:number}).status)){revision.current='';setError(tr('Abgleich pausiert'));current.current.failed(e);}else setError((e as Error).message);}}finally{pending=false;}}
  void update();const stopLive=liveRefresh(()=>void update(),5000,kind=>/^(inbox|calendar)\./.test(kind)||kind==="reset");document.addEventListener('visibilitychange',update);
  return()=>{c.abort();stopLive();document.removeEventListener('visibilitychange',update);};
 },[account,folder,generation]);
 const title=tr(error||state?.error)||(state?.limited?tr('Ein Teil der Ordner konnte noch nicht erfasst werden.'):state?.complete?(live?tr('Aktuell'):''):state?.folders_total?`${state.folders_done}/${state.folders_total} ${tr('Ordner abgeglichen')}`:tr('Noch nicht abgeglichen'));
 return <div className="li-sync"><span role="status" data-current={live&&!error&&!state?.error&&!state?.limited&&!!state?.complete} title={live&&!error&&state?.complete?tr('Nachrichtenübersicht aktuell'):undefined} className={error||state?.error?'error':'muted'}>{title}</span></div>;
}
