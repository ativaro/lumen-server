import {ArrowLeft,Code2,Monitor} from 'lucide-react';
import {tr} from './i18n';
import type {Entry} from './code-library';
import {ResultReview,useApplicationResults} from './code-result-review';

export function PublishedCodeApp({entry,back,openCode}:{entry:Entry;back:()=>void;openCode:(id:string)=>void}){
 const base='/code-library/'+entry.id;
 const applicationOffers=useApplicationResults(entry.id);
 return <section className="cs-private-app"><header className="cs-heading"><div><p className="eyebrow">{tr('Meine Apps')}</p><h1>{entry.title}</h1><p className="cs-meta">{tr('Deine vollständige Anwendung mit eigenen Dateien und gespeicherten Eingaben.')}</p></div><div className="cs-actions"><button onClick={back}><ArrowLeft size={16}/>{tr('Zur Sammlung')}</button><button onClick={()=>openCode(entry.definition.code_entry)}><Code2 size={16}/>{tr('Mit OpenCode bearbeiten')}</button></div></header><div className="cs-pane"><p>{tr('Die Anwendung öffnet sich im eigenen Browserbereich von Lumen Desktop.')}</p><button className="primary" disabled={!window.lumenCodeHost} onClick={()=>window.lumenCodeHost?.openPreview(entry.id)}><Monitor size={17}/>{tr('App öffnen')}</button>{applicationOffers.map(offer=><ResultReview key={offer.id} base={base+'/runtime'} title={offer.title} text={offer.body} initialKind={offer.kind}/>)}</div></section>;
}
