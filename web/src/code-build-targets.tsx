import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {codeTargetChecks} from './code-execution-setup';

type Target={id:string;title:string;owner:string;hostname:string;port:number;user:string;root:string;public_key:string;fingerprint:string;enabled:boolean;revision:number;browser?:{title:string;command:string[]}|null};
type Probe={ready:boolean;checks:Record<string,boolean>;tools:string[];free_bytes:number};
type Catalogue={items:Target[];owners:{id:string;name:string;email:string}[]};
const empty={title:'',owner:'',hostname:'',port:22,user:'',root:'',host_key:''};

export function CodeBuildTargets({owner,dirty}:{owner:string;dirty:(value:boolean)=>void}){
 const [catalogue,setCatalogue]=useState<Catalogue>({items:[],owners:[]}),[draft,setDraft]=useState({...empty,owner}),[selected,setSelected]=useState(''),[probe,setProbe]=useState<Probe|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState(''),[browserCommand,setBrowserCommand]=useState('');
 const pending=useRef(false),current=catalogue.items.find(row=>row.id===selected);
 async function load(){setCatalogue(await api<Catalogue>('/code-build-targets'));}
 useEffect(()=>{setBrowserCommand(current?.browser?.command[0]||'');},[current?.id,current?.revision]);
 useEffect(()=>{void load().catch(e=>setError(e.message));},[]);
 useEffect(()=>{dirty(!!(draft.title||draft.hostname||draft.user||draft.root||draft.host_key)||(browserCommand!==(current?.browser?.command[0]||'')));return()=>dirty(false);},[draft,dirty,browserCommand,current?.id,current?.revision]);
 async function action(work:()=>Promise<void>){if(pending.current)return;pending.current=true;setBusy(true);setError('');setNotice('');try{await work();}catch(e){setError((e as Error).message);}finally{setBusy(false);pending.current=false;}}
 function field(name:keyof typeof empty,label:string){return <label>{tr(label)}<input required disabled={busy} value={draft[name]} maxLength={name==='root'?1024:name==='title'?100:name==='user'?64:253} type={name==='port'?'number':'text'} min={name==='port'?1:undefined} max={name==='port'?65535:undefined} onChange={e=>setDraft({...draft,[name]:name==='port'?Number(e.target.value):e.target.value})}/></label>;}
 return <section className="panel form-panel">
  <h2>{tr('Buildrechner für Lumen Code')}</h2><p>{tr('Ein eigenes, unprivilegiertes SSH-Konto pro Lumen-Nutzer. Nur hier freigegebene Rechner können Builds und Tests ausführen.')}</p>
  {error&&<p className="error" role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
  <details open={!catalogue.items.length}><summary>{tr('Buildrechner hinzufügen')}</summary><form onSubmit={e=>{e.preventDefault();void action(async()=>{const row=await api<Target>('/code-build-targets',draft);setSelected(row.id);setProbe(null);setDraft({...empty,owner});await load();});}}>
   {field('title','Name')}<label>{tr('Lumen-Konto')}<select disabled={busy} required value={draft.owner} onChange={e=>setDraft({...draft,owner:e.target.value})}>{catalogue.owners.map(user=><option key={user.id} value={user.id}>{user.name} · {user.email}</option>)}</select></label>
   {field('hostname','Hostname oder IP-Adresse')}{field('port','SSH-Port')}{field('user','SSH-Benutzer')}{field('root','Privater Buildordner')}
   <label>{tr('Geprüfter SSH-Hostschlüssel')}<textarea required disabled={busy} maxLength={8192} rows={3} value={draft.host_key} onChange={e=>setDraft({...draft,host_key:e.target.value})} placeholder="ssh-ed25519 AAAA…"/></label>
   <p className="muted">{tr('Lies den öffentlichen Hostschlüssel direkt auf dem Buildrechner, etwa aus /etc/ssh/ssh_host_ed25519_key.pub. Prüfe ihn unabhängig. Keine privaten Schlüssel oder Passwörter einfügen.')}</p>
   <button className="primary" disabled={busy}>{tr('Geschützten Zugang vorbereiten')}</button>
  </form></details>
  {!!catalogue.items.length&&<label>{tr('Buildrechner auswählen')}<select disabled={busy} value={selected} onChange={e=>{setSelected(e.target.value);setProbe(null);setNotice('');}}><option value="">{tr('Bitte wählen')}</option>{catalogue.items.map(row=><option key={row.id} value={row.id}>{row.title} · {tr(row.enabled?'Freigegeben':'Noch nicht freigegeben')}</option>)}</select></label>}
  {current&&<section><h3>{current.title}</h3><p>{current.user}@{current.hostname}:{current.port} · {current.root}</p><p>{tr('Hostschlüssel')}: <code>{current.fingerprint}</code></p>
   <h3>{tr('1 · Öffentlichen Zugangsschlüssel hinterlegen')}</h3><p>{tr('Füge diesen öffentlichen Schlüssel beim angegebenen SSH-Konto in ~/.ssh/authorized_keys ein. Der private Schlüssel verlässt den geschützten Code-Dienst nicht.')}</p><textarea readOnly rows={3} aria-label={tr('Öffentlicher SSH-Zugangsschlüssel')} value={current.public_key}/><button disabled={busy} onClick={()=>void action(async()=>{await navigator.clipboard.writeText(current.public_key);setNotice(tr('Öffentlicher Schlüssel kopiert.'));})}>{tr('Öffentlichen Schlüssel kopieren')}</button>
   <h3>{tr('2 · Verbindung und Rechte prüfen')}</h3><button disabled={busy} onClick={()=>void action(async()=>{const result=await api<{report:Probe}>('/code-build-targets/'+current.id+'/check',{revision:current.revision});setProbe(result.report);})}>{tr('Verbindung prüfen')}</button>
   {probe&&<div role="status"><p>{tr(probe.ready?'Der Buildrechner ist bereit.':'Einrichtung noch unvollständig.')}</p>{Object.entries(probe.checks).map(([name,ok])=><p key={name}>{tr(codeTargetChecks[name]||name)}: {tr(ok?'Erfüllt':'Fehlt')}</p>)}<p>{probe.tools.join(', ')} · {(probe.free_bytes/1024**3).toFixed(1)} GiB</p></div>}
   <h3>{tr('3 · Für dieses Lumen-Konto freigeben')}</h3><p>{tr('Die Freigabe gilt nur für das ausgewählte Lumen-Konto. Das Ziel muss anschließend im jeweiligen Code-Projekt gewählt werden.')}</p>
   {!current.enabled?<button className="primary" disabled={busy||!probe?.ready} onClick={()=>void action(async()=>{await api('/code-build-targets/'+current.id+'/activate',{revision:current.revision});await load();setNotice(tr('Buildrechner freigegeben.'));})}>{tr('Geprüften Buildrechner freigeben')}</button>:<p role="status">{tr('Freigegeben')}</p>}
   <h3>{tr('Browsersteuerung · optional')}</h3><p>{tr('Ein eigener Browser für dieses Lumen-Konto. Installiere den dokumentierten Playwright-MCP-Starter auf dem SSH-Rechner. Er nutzt getrennte, kurzlebige Profile. Der SSH-Benutzer bestimmt die erreichbaren Dateien und Netzwerkziele.')}</p><label>{tr('Absoluter Pfad zum Browser-Starter')}<input value={browserCommand} onChange={e=>setBrowserCommand(e.target.value)} placeholder="/home/lumen/bin/lumen-browser"/></label><div className="actions"><button disabled={busy||!current.enabled||!browserCommand.startsWith('/')} onClick={()=>void action(async()=>{await api('/code-build-targets/'+current.id+'/browser',{revision:current.revision,program:{title:'Playwright Browser',command:[browserCommand]}});await load();setNotice(tr('Browser für dieses Konto freigegeben.'));})}>{tr('Browser freigeben')}</button>{current.browser&&<button disabled={busy} onClick={()=>void action(async()=>{await api('/code-build-targets/'+current.id+'/browser',{revision:current.revision,program:null});await load();setNotice(tr('Browserfreigabe widerrufen.'));})}>{tr('Browserfreigabe widerrufen')}</button>}</div>
   <button disabled={busy} onClick={()=>{if(window.confirm(tr('Zugang in Lumen widerrufen und laufende Befehle beenden? Entferne danach den öffentlichen Schlüssel auch vom Buildrechner.')))void action(async()=>{await api('/code-build-targets/'+current.id,{revision:current.revision},'DELETE');setSelected('');setProbe(null);await load();setNotice(tr('Zugang in Lumen widerrufen.'));});}}>{tr('Zugang widerrufen')}</button>
  </section>}
 </section>;
}
