import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr,locale} from './i18n';
import {InboxOAuth} from './inbox-oauth';
import type {InboxAccount} from './inbox-accounts';
type State={connected:boolean;revision:number;pending:boolean;scanned:number;synced:string|null};
export function InboxContactSources({accounts,canCreate,changed,expanded=false}:{accounts:InboxAccount[];canCreate:boolean;changed:()=>void;expanded?:boolean}){
 const google=accounts.filter(account=>account.auth_provider==='google');
 const [identity,setIdentity]=useState(google[0]?.id||''),[state,setState]=useState<State|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[connecting,setConnecting]=useState(false),[disconnecting,setDisconnecting]=useState(false);
 const current=useRef({changed});current.current={changed};
 const request=useRef<AbortController|null>(null);
 useEffect(()=>()=>request.current?.abort(),[]);
 useEffect(()=>{if(!google.some(row=>row.id===identity)){setIdentity(google[0]?.id||'');setConnecting(false);}},[accounts,identity]);
 const account=google.find(row=>row.id===identity),endpoint='/inbox/accounts/'+identity+'/contacts';
 useEffect(()=>{if(!account){setState(null);return;}const c=new AbortController();request.current?.abort();request.current=c;setState(null);setError('');void api<State>(endpoint,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setState(value);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[identity]);
 async function scan(initial=state){if(!initial||busy||!canCreate)return;const c=new AbortController();request.current?.abort();request.current=c;setBusy(true);setError('');try{let value=initial;do{value=await api<State>(endpoint+'/sync',{revision:value.revision},undefined,c.signal);if(c.signal.aborted)return;setState(value);}while(value.pending);current.current.changed();}catch(e){if(!c.signal.aborted){setError((e as Error).message);if((e as {status:number}).status===409){const fresh=await api<State>(endpoint).catch(()=>null);if(fresh)setState(fresh);}}}finally{if(!c.signal.aborted)setBusy(false);}}
 return <details open={expanded||undefined} className="li-form-section"><summary>{tr('Anbieter-Kontakte')}</summary><p className="muted">{tr('Optional verbinden. Anbieter-Kontakte bleiben getrennt von deinen eigenen Kontakten und werden nur gelesen.')}</p>
 {!google.length?<p>{tr('Google-Kontakte lassen sich nach einer Google-Postfachverbindung einrichten.')}</p>:<>
 {google.length>1&&<label>{tr('Google-Konto')}<select disabled={busy} value={identity} onChange={e=>{setIdentity(e.target.value);setConnecting(false);setDisconnecting(false);}}>{google.map(row=><option value={row.id} key={row.id}>{row.title} · {row.address}</option>)}</select></label>}
 {error&&<p role="alert" className="error">{error}</p>}
 {state?.connected?<div className="li-inline"><span role="status">{state.pending?state.scanned+' '+tr('Kontakte vorbereitet'):state.synced?tr('Kontakte abgeglichen')+' · '+new Date(state.synced).toLocaleString(locale()):tr('Noch nicht abgeglichen')}</span><button disabled={!canCreate||busy} onClick={()=>void scan()}>{tr(busy?'Kontakte werden abgeglichen …':state.pending?'Abgleich fortsetzen':'Kontakte abgleichen')}</button>{busy?<button onClick={()=>{request.current?.abort();setBusy(false);}}>{tr('Abgleich pausieren')}</button>:<><button disabled={!canCreate} onClick={()=>setConnecting(v=>!v)}>{tr('Lesefreigabe erneuern')}</button><button disabled={!canCreate} onClick={()=>setDisconnecting(v=>!v)}>{tr('Kontaktverbindung trennen')}</button></>}</div>:<button disabled={!canCreate||!state} onClick={()=>setConnecting(v=>!v)}>{tr('Google-Kontakte verbinden')}</button>}
 {disconnecting&&<div className="li-notice"><p>{tr('Die Kontaktverbindung und ihr abgeleiteter Cache werden entfernt. Eigene Kontakte und die Mailverbindung bleiben erhalten. Eine Google-Freigabe kannst du zusätzlich im Google-Konto widerrufen.')}</p><button disabled={busy||!state} onClick={async()=>{setBusy(true);try{await api(endpoint+'?revision='+state!.revision,undefined,'DELETE');setState(await api<State>(endpoint));setDisconnecting(false);current.current.changed();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}}>{tr('Trennen bestätigen')}</button></div>}
 {connecting&&account&&<InboxOAuth contacts account={account} admin={false} provider="google" onConnected={async()=>{const value=await api<State>(endpoint);setState(value);setConnecting(false);void scan(value);}}/>}
 </>}
 </details>;
}
