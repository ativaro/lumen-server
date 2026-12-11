export type ContentKind='inbox_tasks'|'tasks'|'conversations'|'sources'|'changes'|'text';
export type ContentBlock={kind:ContentKind;project_id?:string|null;scope?:'open'|'due'|'selected'|'new'|'all';ids?:string[];refs?:{kind:'note'|'file'|'url';id:string}[];text?:string};
export type ContentItem={id:string;kind?:string;title:string;state?:string;due?:string|null;eligible?:boolean;revision?:number};
export type ContentGroup={kind:ContentKind;project_id:string|null;items:ContentItem[]};
export type ContentPreview={groups:ContentGroup[];projects:Record<string,{title:string;revision:number}>;since:string|null;until:string;writes:false};
export const contentNames={inbox_tasks:'Persönliche Aufgaben',tasks:'Aufgaben',conversations:'Gespräche',sources:'Quellen',changes:'Änderungen',text:'Eigener Text'};
export function contentTitle(b:ContentBlock):string{
 return b.kind==='inbox_tasks'?(b.scope==='open'?'Offene persönliche Aufgaben':b.scope==='due'?'Anstehende und überfällige Aufgaben':'Ausgewählte persönliche Aufgaben'):b.kind==='tasks'?(b.scope==='open'?'Offene Aufgaben':b.scope==='due'?'Aufgaben mit naher Frist':'Ausgewählte Aufgaben'):b.kind==='conversations'?(b.scope==='new'?'Neue Gesprächsbeiträge':'Ganze Gespräche'):b.kind==='sources'?'Ausgewählte Quellen':b.kind==='changes'?'Änderungen seit dem letzten Lauf':'Eigener Text';
}
// `say` is the page's tr(); this file stays free of the page so that its checks run without one.
export function contentPhrase(b:ContentBlock,g?:ContentGroup,say:(text:string)=>string=text=>text):string{
 const names=g?[...new Set(g.items.map(x=>'„'+x.title+'“'))].join(', '):'';
 const chosen=names?' '+names:' '+say('deiner Auswahl');
 return b.kind==='inbox_tasks'?(b.scope==='due'?say('deine anstehenden und überfälligen Aufgaben'):b.scope==='open'?say('deine offenen persönlichen Aufgaben'):say('die persönlichen Aufgaben')+chosen):b.kind==='text'?say('deinen festen Text'):b.kind==='conversations'?(b.scope==='new'?say('die neuen Beiträge'):say('den ganzen Verlauf'))+(names?' in '+names:' '+say('ausgewählter Gespräche')):b.kind==='sources'?say('die Quellen')+chosen:b.kind==='tasks'?(b.scope==='due'?say('die offenen Aufgaben mit Frist in den nächsten sieben Tagen'):b.scope==='open'?say('die offenen Aufgaben'):say('die Aufgaben')+chosen):say('die Änderungen seit dem letzten erfolgreichen Durchlauf');
}
export function contentValid(b:ContentBlock):boolean{
 return b.kind==='text'?!!b.text?.trim():b.kind==='sources'?!!b.refs?.length:b.kind==='conversations'||['tasks','inbox_tasks'].includes(b.kind)&&b.scope==='selected'?!!b.ids?.length:true;
}
export function validateContents(value:unknown):asserts value is ContentBlock[]{
 if(!Array.isArray(value)||!value.length||value.length>6)throw Error('Ein bis sechs Inhaltsbausteine auswählen.');
 const uuid=(x:unknown)=>typeof x==='string'&&/^[a-f0-9]{32}$/i.test(x.replaceAll('-',''));
 for(const b of value){
  if(!b||typeof b!=='object'||Array.isArray(b)||!(b.kind in contentNames))throw Error('Unbekannter Inhaltsbaustein.');
  const keys=b.kind==='text'?['kind','text']:['kind','project_id','scope','ids','refs'];
  if(Object.keys(b).some(k=>!keys.includes(k)))throw Error('Unbekannte Inhaltsfelder.');
  if(b.kind==='text'){if(typeof b.text!=='string'||[...b.text].length>8000||b.text.includes('\0'))throw Error('Ungültiger Inhaltstext.');continue;}
  if(b.project_id!=null&&!uuid(b.project_id))throw Error('Ungültiges Quellprojekt.');
  if(b.kind==='inbox_tasks'&&b.project_id!=null)throw Error('Persönliche Inbox-Aufgaben haben kein Quellprojekt.');
  const scopes:Record<string,string[]>={inbox_tasks:['open','due','selected'],tasks:['open','due','selected'],conversations:['new','all'],sources:['selected'],changes:['new']};
  if(!scopes[b.kind].includes(b.scope))throw Error('Einen verfügbaren Inhaltsumfang wählen.');
  if(b.ids!==undefined&&(!Array.isArray(b.ids)||b.ids.length>20||b.ids.some((id:unknown)=>!uuid(id))||new Set(b.ids).size!==b.ids.length))throw Error('Ungültige Inhaltsauswahl.');
  if(b.refs!==undefined&&(!Array.isArray(b.refs)||b.refs.length>20||b.refs.some((r:any)=>!r||Object.keys(r).sort().join(',')!=='id,kind'||!['note','file','url'].includes(r.kind)||!uuid(r.id))||new Set(b.refs.map((r:any)=>r.kind+':'+r.id)).size!==b.refs.length))throw Error('Ungültige Inhaltsquelle.');
  if(b.kind!=='sources'&&b.refs?.length||['sources','changes'].includes(b.kind)&&b.ids?.length)throw Error('Inhaltsauswahl passt nicht zum Baustein.');
 }
}

export function dueWindow(timezone:string,now=new Date()):[string,string]{
 const today=now.toLocaleDateString('sv-SE',{timeZone:timezone});
 const end=new Date(today+'T12:00:00Z');end.setUTCDate(end.getUTCDate()+7);
 return [today,end.toISOString().slice(0,10)];
}
