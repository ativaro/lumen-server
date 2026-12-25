import {validateContents} from './code-content.ts';
export type Node={id:string;kind:string;title:string;config:string};
export type SentencePlan={version:2|3;nodes:Node[]};
export type Project={id:string;title:string;revision?:number};
export type Condition={all:Condition[]}|{any:Condition[]}|{not:Condition}|{field:string;op:string;value:string|number|boolean};
export type TreeNode=Node&{steps?:TreeNode[];end?:Node;cases?:{when:Condition;steps:TreeNode[]}[];otherwise?:TreeNode[]};
export const legacyPdfError='Wenn PDF braucht zuerst Datei lesen und danach Mich informieren für den Sonst-Pfad.';

export const names:Record<string,string>={manual:'Manuell starten',read_file:'Datei lesen',if_pdf:'Wenn PDF / Sonst',ai:'KI befragen',condition:'Bedingung prüfen',choose:'Einen Weg wählen',ai_check:'Mit KI prüfen',for_each:'Textzeilen durchlaufen',end_each:'Wiederholung beenden',delay:'Warten',filter_text:'Text filtern',project_note:'Projekt ergänzen',approval:'Auf Erlaubnis warten',save_file:'Datei speichern',save_note:'Notiz speichern',create_task:'Aufgabe erstellen',notify:'Mich informieren',mail_action:'Mail bearbeiten',agent:'Mit Lumen erledigen',tool:'Werkzeug ausführen'};
export const fields:Record<string,[string,'text'|'number'|'boolean']>={item:['Aktuelle Textzeile','text'],item_index:['Elementnummer','number'],text:['Text','text'],filename:['Dateiname','text'],extension:['Dateityp','text'],size:['Dateigröße in Bytes','number'],sender:['Absender','text'],recipient:['Empfänger','text'],attachment_names:['Anhangname','text'],subject:['Betreff','text'],has_attachment:['Anhang vorhanden','boolean'],project_id:['Projektkennung','text'],project_status:['Projektstatus','text'],weekday:['Wochentag (0 = Montag)','number'],hour:['Stunde','number'],result:['Ergebnistext','text'],matched:['KI-Prüfung trifft zu','boolean'],success:['Vorheriger Schritt erfolgreich','boolean']};
export const operators:Record<string,string[]>={text:['contains','equals','starts_with','ends_with','exists'],number:['equals','greater','less','at_least','at_most','exists'],boolean:['equals','exists']};
export const defaultCondition=():Condition=>({field:'text',op:'contains',value:''});
export function makeNode(kind:string):TreeNode{
 const n:TreeNode={id:crypto.randomUUID().replaceAll('-',''),kind,title:names[kind],config:''};
 if(kind==='mail_action')n.config=JSON.stringify({action:'important'});
 if(kind==='manual')n.config=JSON.stringify({kind:'text',text:''});
 if(kind==='condition')n.config=JSON.stringify(defaultCondition());
 if(kind==='delay')n.config='0';
 if(kind==='choose'){n.cases=[{when:defaultCondition(),steps:[]}];n.otherwise=[];}
 if(kind==='for_each'){n.steps=[];n.end={id:crypto.randomUUID().replaceAll('-',''),kind:'end_each',title:names.end_each,config:n.id};}
 return n;
}
export const newSentence=():SentencePlan=>({version:3,nodes:[makeNode('manual')]});
export function sourceWithKind(value:Record<string,any>,kind:string):Record<string,any>{
 const next:Record<string,any>=value.kind===kind?{...value}:kind==='file'?{kind,ref:null}:kind==='project'?{kind,project_id:'',revision:0}:{kind,text:''};
 if(value.trigger?.kind==='clock'||value.trigger?.kind===kind||value.trigger?.kind==='folder'&&kind==='file')next.trigger=structuredClone(value.trigger);
 else delete next.trigger;
 return next;
}
export function sourceWithTrigger(value:Record<string,any>,trigger:Record<string,any>|null):Record<string,any>{
 const next=trigger?.kind==='folder'||trigger?.kind==='note'?{kind:'file',ref:null}:trigger?.kind==='service'?{kind:'text',text:''}:trigger&&['file','project','message','calendar'].includes(trigger.kind)?sourceWithKind(value,trigger.kind):value.blocks?{kind:'text',text:''}:{...value};
 if(value.blocks)next.blocks=structuredClone(value.blocks);
 if(trigger)next.trigger=structuredClone(trigger);else delete next.trigger;
 return next;
}
export function toolNode(value:{id:string;kind:string;archived:boolean;title:string;revision:number;definition:Record<string,string>}):TreeNode{
 const prompt=value.definition.prompt;
 if(value.kind!=='tool'||value.archived||!Number.isInteger(value.revision)||value.revision<1||!prompt?.trim()||prompt.length>20000)throw Error('Diese Werkzeuganleitung kann nicht als KI-Schritt übernommen werden.');
 return {...makeNode('tool'),title:value.title+' · Version '+value.revision,config:JSON.stringify({id:value.id,revision:value.revision})};
}
export function newRoutine():SentencePlan{
 const start=makeNode('manual'),action=makeNode('ai'),today=new Date();
 const date=[today.getFullYear(),String(today.getMonth()+1).padStart(2,'0'),String(today.getDate()).padStart(2,'0')].join('-');
 start.config=JSON.stringify({kind:'text',text:'',trigger:{kind:'clock',timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,clock:{kind:'weekly',time:'08:30',date,days:[0,1,2,3,4],month_day:1,minutes:60}}});
 action.config='Fasse den eingegebenen Text zusammen.';
 return {version:3,nodes:[start,action,makeNode('notify')]};
}
export function routineError(plan:SentencePlan):string{
 if(plan.version!==3||plan.nodes.some(n=>['choose','condition','for_each'].includes(n.kind)))return 'Eine Routine verwendet feste Schritte. Für Bedingungen und Verzweigungen Automation wählen.';
 return sentenceError(plan);
}
export function config(n:Node):Record<string,any>{try{const v=JSON.parse(n.config);if(v&&!Array.isArray(v)&&typeof v==='object')return v;}catch{}throw Error('Ungültige Bausteineinstellung.');}
const exact=(v:Record<string,any>,keys:string[])=>Object.keys(v).sort().join(',')===[...keys].sort().join(',');
const uuid=(v:unknown)=>typeof v==='string'&&/^[a-f0-9]{32}$/i.test(v.replace(/^urn:uuid:/,'').replace(/^\{(.*)\}$/,'$1').replaceAll('-',''));
const objectValue=(v:any)=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const validDate=(v:any)=>typeof v==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(v)&&Number(v.slice(0,4))>0&&Number.isFinite(Date.parse(v+'T00:00:00Z'))&&new Date(v+'T00:00:00Z').toISOString().slice(0,10)===v;
function reference(v:any){if(!objectValue(v)||!['id','kind','revision'].every(k=>k in v)||Object.keys(v).some(k=>!['id','kind','revision','mode'].includes(k))||!uuid(v.id)||!['note','file','conversation'].includes(v.kind)||!Number.isInteger(v.revision)||v.revision<1||'mode' in v&&!['reference','copy'].includes(v.mode))throw Error('Ungültige Quellenreferenz.');}
function projectReference(v:any){if(!objectValue(v)||Object.keys(v).some(k=>!['project_id','revision'].includes(k))||'project_id' in v&&(typeof v.project_id!=='string'||v.project_id!==''&&!uuid(v.project_id))||'revision' in v&&(!Number.isInteger(v.revision)||v.revision<0))throw Error('Ungültige Projektreferenz.');}
function source(v:any){
 const allowed:Record<string,string[]>={text:['text'],file:['ref'],message:['text','sender','recipient','subject','attachment_names','has_attachment'],calendar:['text','subject'],project:['project_id','revision']};
 if(!objectValue(v)||!allowed[v.kind]||Object.keys(v).some(k=>!['kind','trigger','blocks',...allowed[v.kind]].includes(k)))throw Error('Eine verfügbare Eingabequelle wählen.');
 if('blocks' in v)validateContents(v.blocks);
 for(const k of allowed[v.kind])if(k in v){if(k==='ref'){if(v.ref!==null)reference(v.ref);}else if(k==='has_attachment'){if(typeof v[k]!=='boolean')throw Error('Ungültige Eingabe.');}else if(!['project_id','revision'].includes(k)&&(typeof v[k]!=='string'||[...v[k]].length>8000||v[k].includes('\0')))throw Error('Ungültige Eingabe.');}
 if(v.kind==='project')projectReference(Object.fromEntries(['project_id','revision'].filter(k=>k in v).map(k=>[k,v[k]])));
 if('trigger' in v){const t=v.trigger;if(!objectValue(t))throw Error('Ungültige Auslöserfelder.');
  if(t.kind==='clock'){
   if(!('clock' in t)||Object.keys(t).some(k=>!['kind','clock','timezone'].includes(k)))throw Error('Ungültige Auslöserfelder.');
   const c=t.clock;if(!objectValue(c)||!exact(c,['kind','time','date','days','month_day','minutes'])||!['once','daily','weekly','monthly','interval'].includes(c.kind)||typeof c.time!=='string'||!/^([01]\d|2[0-3]):[0-5]\d$/.test(c.time)||!validDate(c.date)||!Array.isArray(c.days)||c.days.length>7||c.days.some((d:any)=>!Number.isInteger(d)||d<0||d>6)||c.kind==='weekly'&&!c.days.length||!Number.isInteger(c.month_day)||c.month_day<1||c.month_day>31||!Number.isInteger(c.minutes)||c.minutes<1||c.minutes>525600)throw Error('Ungültiger Zeitplan.');
   if('timezone' in t){if(typeof t.timezone!=='string'||!t.timezone||t.timezone.length>80||/[\x00-\x1f\x7f-\x9f]/.test(t.timezone)||/^[+-]/.test(t.timezone))throw Error('Ungültige Zeitzone.');try{new Intl.DateTimeFormat('en',{timeZone:t.timezone});}catch{throw Error('Ungültige Zeitzone.');}}
  }else if(t.kind==='message'){
   if(v.kind!=='message'||Object.keys(t).some(k=>!['kind','account_id','mailbox','sender','sample'].includes(k))||t.account_id&&!uuid(t.account_id)||['mailbox','sender'].some(k=>k in t&&(typeof t[k]!=='string'||t[k].length>2000||/[\x00-\x1f]/.test(t[k])))||t.sample&&(!exact(t.sample,['uid','validity'])||!Number.isInteger(t.sample.uid)||t.sample.uid<1||!/^[0-9]+$/.test(t.sample.validity)))throw Error('Eine gültige Mailquelle auswählen.');
  }else if(t.kind==='calendar'){
   if(v.kind!=='calendar'||Object.keys(t).some(k=>!['kind','calendar_id','account_id','calendar','timezone','event','minutes','sample'].includes(k))||t.calendar_id&&!uuid(t.calendar_id)||t.account_id&&!uuid(t.account_id)||t.calendar_id&&(t.account_id||t.calendar)||!['upcoming','created','changed'].includes(t.event||'upcoming')||!Number.isInteger(t.minutes??30)||(t.minutes??30)<0||(t.minutes??30)>10080||t.sample&&(!exact(t.sample,['uid','start'])||typeof t.sample.uid!=='string'||typeof t.sample.start!=='string'))throw Error('Eine gültige Kalenderquelle auswählen.');
   if(t.timezone){try{new Intl.DateTimeFormat('en',{timeZone:t.timezone});}catch{throw Error('Ungültige Zeitzone.');}}
  }else if(t.kind==='note'){
   if(v.kind!=='file'||v.ref&&v.ref.kind!=='note'||Object.keys(t).some(k=>!['kind','event','project_id'].includes(k))||!['changed','created'].includes(t.event??'changed')||t.project_id!=null&&!uuid(t.project_id))throw Error('Eine gültige Notiz auswählen.');
  }else if(t.kind==='service'){
   if(v.kind!=='text'||Object.keys(t).some(k=>!['kind','event','service_id','revision','sample_id'].includes(k))||!uuid(t.service_id)||!uuid(t.sample_id)||!Number.isInteger(t.revision)||t.revision<1||typeof t.event!=='string'||t.event.length>2000||/[\x00-\x1f]/.test(t.event))throw Error('Ein gültiges Dienstereignis auswählen.');
  }else if(t.kind==='folder'){
   if(Object.keys(t).some(k=>!['kind','folder_id','revision','event','recursive'].includes(k))||!['any','created','changed'].includes(t.event??'any')||t.recursive!==undefined&&typeof t.recursive!=='boolean'||v.kind!=='file'||typeof t.folder_id!=='string'||!Number.isInteger(t.revision)||t.revision<0||(t.folder_id?!uuid(t.folder_id)||t.revision<1:t.revision!==0)||v.ref&&v.ref.kind!=='file')throw Error('Einen Drive-Ordner mit seiner Fassung auswählen.');
  }else if(t.kind==='project'){
   if(v.kind!=='project'||Object.keys(t).some(k=>!['kind','event'].includes(k))||!['any','task_status','task_created','material'].includes(t.event??'any'))throw Error('Eine gültige Projektänderung auswählen.');
  }else if(t.kind!=='file'||!exact(t,['kind'])||v.kind!==t.kind||t.kind==='file'&&v.ref&&v.ref.kind!=='file')throw Error('Auslöser und Eingabequelle passen nicht zusammen.');
 }
}
const jsonBytes=(v:unknown)=>new TextEncoder().encode(JSON.stringify(v)).length;
// v2 retains the existing server's ASCII escapes and separator spaces.
function legacyJSON(v:unknown):string{
 if(typeof v==='string')return JSON.stringify(v).replace(/[\x7f-\uffff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
 if(Array.isArray(v))return '['+v.map(legacyJSON).join(', ')+']';
 if(v&&typeof v==='object')return '{'+Object.entries(v).map(([k,value])=>legacyJSON(k)+': '+legacyJSON(value)).join(', ')+'}';
 return JSON.stringify(v)!;
}
function same(a:any,b:any):boolean{if(a===b)return true;if(!a||!b||typeof a!=='object'||typeof b!=='object'||Array.isArray(a)!==Array.isArray(b))return false;return Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>Object.hasOwn(b,k)&&same(a[k],b[k]));}
function controlConfig(previous:string,next:Record<string,any>){try{if(same(JSON.parse(previous),next))return previous;}catch{}return JSON.stringify(next);}

// Keep ownership, depth and canonical order aligned with server/code_block_v3.py.
export function tree(plan:SentencePlan):TreeNode[]{
 if(plan.version===2)return structuredClone(plan.nodes);
 const nodes=new Map<string,TreeNode>(plan.nodes.map(n=>[n.id,structuredClone(n)])),owned=new Set<string>(),ends=new Set<string>();
 for(const n of nodes.values()){
  const own=(id:string)=>{if(typeof id!=='string'||!nodes.has(id)||owned.has(id))throw Error('Ein Baustein gehört zu mehreren oder unbekannten Wegen.');owned.add(id);};
  if(n.kind==='for_each'){const c=config(n);if(!exact(c,['nodes','end'])||!Array.isArray(c.nodes)||typeof c.end!=='string')throw Error('Ungültige Wiederholung.');[...c.nodes,c.end].forEach(own);ends.add(c.end);}
  if(n.kind==='choose'){const c=config(n);if(!exact(c,['cases','otherwise'])||!Array.isArray(c.cases)||c.cases.length<1||c.cases.length>12||!Array.isArray(c.otherwise)||c.cases.some((v:any)=>!v||!exact(v,['when','nodes'])||!Array.isArray(v.nodes)))throw Error('Ungültiger Weg.');[...c.cases.flatMap((v:any)=>v.nodes),...c.otherwise].forEach(own);}
 }
 if([...nodes.values()].some(n=>n.kind==='end_each'&&!ends.has(n.id)))throw Error('Ungültiger Schleifenabschluss.');
 const visited=new Set<string>();
 function expand(n:TreeNode,depth=0):TreeNode{
  if(visited.has(n.id)||depth>3)throw Error('Zyklische oder zu tiefe Verzweigung.');visited.add(n.id);
  if(n.kind==='for_each'){const c=config(n),end=nodes.get(c.end)!;if(end.kind!=='end_each'||end.config!==n.id||visited.has(end.id))throw Error('Ungültiger Schleifenabschluss.');n.steps=c.nodes.map((id:string)=>expand(nodes.get(id)!,depth+1));n.end=end;visited.add(end.id);}
  if(n.kind==='choose'){const c=config(n);n.cases=c.cases.map((v:any)=>({when:v.when,steps:v.nodes.map((id:string)=>expand(nodes.get(id)!,depth+1))}));n.otherwise=c.otherwise.map((id:string)=>expand(nodes.get(id)!,depth+1));}
  return n;
 }
 const result=[...nodes.values()].filter(n=>!owned.has(n.id)).map(n=>expand(n));
 if(visited.size!==nodes.size)throw Error('Nicht erreichbarer oder zyklischer Weg.');
 return result;
}
export function flatten(items:TreeNode[],version:2|3=3):SentencePlan{
 const nodes:Node[]=[];
 function append(n:TreeNode){
  const row:Node={id:n.id,kind:n.kind,title:n.title,config:n.config};
  if(version===3&&n.kind==='choose')row.config=controlConfig(n.config,{cases:n.cases!.map(c=>({when:c.when,nodes:c.steps.map(s=>s.id)})),otherwise:n.otherwise!.map(s=>s.id)});
  if(version===3&&n.kind==='for_each')row.config=controlConfig(n.config,{nodes:n.steps!.map(s=>s.id),end:n.end!.id});
  nodes.push(row);
  if(n.kind==='for_each'){n.steps!.forEach(append);nodes.push(structuredClone(n.end!));}
  if(n.kind==='choose'){n.cases!.forEach(c=>c.steps.forEach(append));n.otherwise!.forEach(append);}
 }
 items.forEach(append);return {version,nodes};
}
export function patchTree(items:TreeNode[],id:string,patch:(n:TreeNode)=>TreeNode|null):TreeNode[]{
 return items.flatMap(n=>{
  if(n.id===id){const next=patch(n);return next?[next]:[];}
  return [{...n,...(n.steps?{steps:patchTree(n.steps,id,patch)}:{}),...(n.cases?{cases:n.cases.map(c=>({...c,steps:patchTree(c.steps,id,patch)})),otherwise:patchTree(n.otherwise!,id,patch)}:{})}];
 });
}
export function available(plan:SentencePlan,index:number):string[]{
 const result=new Set(['weekday','hour','success']);
 const sourceFields:Record<string,string[]>={text:['text'],file:['text','filename','extension','size'],message:['text','sender','recipient','subject','attachment_names','has_attachment'],calendar:['text','subject'],project:['text','project_id','project_status']};
 for(const [i,n] of plan.nodes.slice(0,index).entries()){
  if(n.kind==='manual'){let kind='text';try{kind=config(n).kind;}catch{};(sourceFields[kind]||[]).forEach(f=>result.add(f));}
  if(n.kind==='read_file')sourceFields.file.forEach(f=>result.add(f));
  if(['ai','ai_check','agent','tool'].includes(n.kind)){result.add('text');result.add('result');}
  if(n.kind==='ai_check')result.add('matched');
  if(n.kind==='for_each'){const end=plan.nodes.findIndex(s=>s.id===config(n).end);if(i<index&&index<end){result.add('item');result.add('item_index');}}
 }
 return [...result];
}
function conditionError(c:Condition,keys:string[],depth=0):boolean{
 if(depth>4||!c||typeof c!=='object'||jsonBytes(c)>12000)return true;
 if('all' in c||'any' in c){const rows='all' in c?c.all:c.any;return !exact(c,['all' in c?'all':'any'])||!Array.isArray(rows)||!rows.length||rows.length>8||rows.some(v=>conditionError(v,keys,depth+1));}
 if('not' in c)return !exact(c,['not'])||conditionError(c.not,keys,depth+1);
 if(!exact(c,['field','op','value']))return true;
 if(!keys.includes(c.field)||!fields[c.field]||!operators[fields[c.field][1]].includes(c.op))return true;
 const kind=c.op==='exists'?'boolean':fields[c.field][1];return typeof c.value!==(kind==='text'?'string':kind)||kind==='number'&&!Number.isFinite(c.value)||typeof c.value==='string'&&([...c.value].length>2000||c.value.includes('\0'));
}
export function sentenceError(plan:SentencePlan):string{
 if(!plan.nodes.length)return 'Bitte eine Aktion ergänzen.';
 if(plan.nodes.length>(plan.version===2?14:60)||(plan.version===2?legacyJSON(plan).length:jsonBytes(plan))>30000)return 'Ablauf ist zu groß.';
 const ids=new Set<string>();
 for(const [i,n] of plan.nodes.entries()){
  if(!/^[0-9a-f]{32}$/.test(n.id)||ids.has(n.id)||!n.title.trim()||[...n.title].length>160||!names[n.kind]||[...n.config].length>(plan.version===2?4096:12000)||n.title.includes('\0')||n.config.includes('\0')||plan.version===2&&!['manual','read_file','if_pdf','ai','approval','save_file','save_note','create_task','notify'].includes(n.kind))return 'Ungültiger Baustein.';ids.add(n.id);
  if((i===0)!==(n.kind==='manual'))return 'Der erste und einzige Start ist manuell.';
  try{
   if(plan.version===3&&n.kind==='manual')source(config(n));
   if(n.kind==='tool'&&n.config){const c=config(n);if(!exact(c,['id','revision'])||!uuid(c.id)||!Number.isInteger(c.revision)||c.revision<1)return 'Werkzeugfassung auswählen.';}
   if(n.kind==='mail_action'){const c=config(n);if(config(plan.nodes[0]).trigger?.kind!=='message')return 'Mailaktionen brauchen eine eingehende Mail.';const keys:Record<string,string[]>={move:['folder'],label:['label'],important:[],read:[],unread:[],snooze:['minutes'],reply:[],attachments:[],project:['project_id','revision']};if(!keys[c.action]||!exact(c,['action',...keys[c.action]])||c.action==='move'&&!c.folder||c.action==='label'&&!c.label?.trim()||c.action==='snooze'&&(!Number.isInteger(c.minutes)||c.minutes<1||c.minutes>43200)||c.action==='project'&&(!uuid(c.project_id)||!Number.isInteger(c.revision)||c.revision<1))return 'Mailaktion vollständig einrichten.';}
   if(n.kind==='read_file'&&n.config)reference(config(n));
   if(n.kind==='create_task'&&n.config){const c=config(n);if(!exact(c,['project_id','parent_id'])||Object.values(c).some(v=>typeof v!=='string'||v!==''&&!uuid(v)))return 'Projekt und Vorhaben auswählen.';}
   if(n.kind==='project_note'&&n.config)projectReference(config(n));
   if(n.kind==='save_file'&&n.config&&(!n.config.trim()||[...n.config].length>200||['.','..'].includes(n.config.trim())||/[\x00-\x1f/\\]/.test(n.config)))return 'Ungültiger Dateiname.';
   if(n.kind==='delay'&&(!/^\d+$/.test(n.config)||Number(n.config)>3600))return 'Wartezeit: null bis 3.600 Sekunden.';
   if(n.kind==='condition'&&conditionError(config(n) as Condition,available(plan,i)))return 'Bitte die Bedingung prüfen.';
   if(n.kind==='choose'&&config(n).cases.some((c:any)=>conditionError(c.when,available(plan,i))))return 'Bitte die Bedingung prüfen.';
  }catch(e){return (e as Error).message;}
 }
 if(plan.version===2&&plan.nodes.some((n,i)=>n.kind==='if_pdf'&&(!plan.nodes.slice(0,i).some(n=>n.kind==='read_file')||!plan.nodes.slice(i+1).some(n=>n.kind==='notify'))))return legacyPdfError;
 try{const canonical=flatten(tree(plan),plan.version);if(canonical.nodes.some((n,i)=>Object.keys(n).some(key=>n[key as keyof Node]!==plan.nodes[i][key as keyof Node])))return 'Die Reihenfolge der Wege passt nicht zum Ablauf.';}catch(e){return (e as Error).message;}
 return plan.nodes.length<2?'Bitte eine Aktion ergänzen.':'';
}
