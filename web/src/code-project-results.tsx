import {tr} from './i18n';
import {PublishApp} from './code-project-publish';
import {ResultReview,type ApplicationOffer} from './code-result-review';

export type ResultOffer={kind:'note'|'task'|'app';title:string;path:string;result_id:string};

export function ProjectResults({base,path,text,sha,ready,offers,applicationOffers,open,openApp,title:appTitle}:{base:string;path:string;text:string;sha:string|null;ready:boolean;offers:ResultOffer[];applicationOffers:ApplicationOffer[];open:(path:string)=>void;openApp:(identity:string)=>void;title:string}){
 return <><h2>{tr('Ergebnisse in Lumen verwenden')}</h2><p className="cs-note">{tr('Prüfe den vollständigen Inhalt. Erst mit deinem Klick wird daraus eine neue Notiz oder Aufgabe.')}</p>
 {applicationOffers.map(offer=><ResultReview key={offer.id} base={base} text={offer.body} title={offer.title} initialKind={offer.kind}/>)}
 {offers.length>0&&<div className="cs-job-list">{offers.map(offer=><button key={offer.result_id} onClick={()=>{if(offer.kind==='app'){document.querySelector<HTMLDetailsElement>('.cs-publish')?.setAttribute('open','');return;}open(offer.path);}}><span>{offer.title}</span><small>{offer.path}</small></button>)}</div>}
 {path&&ready&&sha?<ResultReview base={base} text={text} title={path.split('/').pop()||''} source={{path,sha}}/>:<p className="cs-note">{tr('Öffne unter Dateien eine Textdatei und speichere deine Änderungen, um ihren Inhalt hier zu prüfen.')}</p>}
 <PublishApp base={base} title={appTitle} open={openApp}/></>;
}
