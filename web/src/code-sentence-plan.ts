export type Node={id:string;kind:string;title:string;config:string};
export type SentencePlan={version:2|3;nodes:Node[]};
export type Project={id:string;title:string};
export type Condition={all:Condition[]}|{any:Condition[]}|{not:Condition}|{field:string;op:string;value:string|number|boolean};
export type TreeNode=Node&{steps?:TreeNode[];end?:Node;cases?:{when:Condition;steps:TreeNode[]}[];otherwise?:TreeNode[]};

export const names:Record<string,string>={manual:'Manuell starten',read_file:'Datei lesen',if_pdf:'Wenn PDF / Sonst',ai:'KI befragen',condition:'Bedingung prüfen',choose:'Einen Weg wählen',ai_check:'Mit KI prüfen',for_each:'Textzeilen durchlaufen',end_each:'Wiederholung beenden',delay:'Warten',filter_text:'Text filtern',project_note:'Projekt ergänzen',approval:'Auf Bestätigung warten',save_file:'Datei speichern',save_note:'Notiz speichern',create_task:'Aufgabe erstellen',notify:'Mich informieren'};
export const fields:Record<string,[string,'text'|'number'|'boolean']>={item:['Aktuelle Textzeile','text'],item_index:['Elementnummer','number'],text:['Text','text'],filename:['Dateiname','text'],extension:['Dateityp','text'],size:['Dateigröße in Bytes','number'],sender:['Absender','text'],subject:['Betreff','text'],has_attachment:['Anhang vorhanden','boolean'],project_id:['Projektkennung','text'],project_status:['Projektstatus','text'],weekday:['Wochentag (0 = Montag)','number'],hour:['Stunde','number'],result:['Ergebnistext','text'],matched:['KI-Prüfung trifft zu','boolean'],success:['Vorheriger Schritt erfolgreich','boolean']};
export const operators:Record<string,string[]>={text:['contains','equals','starts_with','ends_with','exists'],number:['equals','greater','less','at_least','at_most','exists'],boolean:['equals','exists']};
export const defaultCondition=():Condition=>({field:'text',op:'contains',value:''});
export function makeNode(kind:string):TreeNode{
 const n:TreeNode={id:crypto.randomUUID().replaceAll('-',''),kind,title:names[kind],config:''};
 if(kind==='manual')n.config=JSON.stringify({kind:'text',text:''});
 if(kind==='condition')n.config=JSON.stringify(defaultCondition());
 if(kind==='delay')n.config='0';
 if(kind==='choose'){n.cases=[{when:defaultCondition(),steps:[]}];n.otherwise=[];}
 if(kind==='for_each'){n.steps=[];n.end={id:crypto.randomUUID().replaceAll('-',''),kind:'end_each',title:names.end_each,config:n.id};}
 return n;
}
export const newSentence=():SentencePlan=>({version:3,nodes:[makeNode('manual')]});
export function config(n:Node):Record<string,any>{const v=JSON.parse(n.config);if(!v||Array.isArray(v)||typeof v!=='object')throw Error('Ungültige Bausteineinstellung.');return v;}

// Keep ownership, depth and canonical order aligned with server/code_block_v3.py.
export function tree(plan:SentencePlan):TreeNode[]{
 if(plan.version===2)return structuredClone(plan.nodes);
 const nodes=new Map<string,TreeNode>(plan.nodes.map(n=>[n.id,structuredClone(n)])),owned=new Set<string>(),ends=new Set<string>();
 for(const n of nodes.values()){
  const own=(id:string)=>{if(typeof id!=='string'||!nodes.has(id)||owned.has(id))throw Error('Ein Baustein gehört zu mehreren oder unbekannten Wegen.');owned.add(id);};
  if(n.kind==='for_each'){const c=config(n);if(!Array.isArray(c.nodes)||typeof c.end!=='string')throw Error('Ungültige Wiederholung.');[...c.nodes,c.end].forEach(own);ends.add(c.end);}
  if(n.kind==='choose'){const c=config(n);if(!Array.isArray(c.cases)||c.cases.length<1||c.cases.length>12||!Array.isArray(c.otherwise)||c.cases.some((v:any)=>!Array.isArray(v.nodes)))throw Error('Ungültiger Weg.');[...c.cases.flatMap((v:any)=>v.nodes),...c.otherwise].forEach(own);}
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
  if(version===3&&n.kind==='choose')row.config=JSON.stringify({cases:n.cases!.map(c=>({when:c.when,nodes:c.steps.map(s=>s.id)})),otherwise:n.otherwise!.map(s=>s.id)});
  if(version===3&&n.kind==='for_each')row.config=JSON.stringify({nodes:n.steps!.map(s=>s.id),end:n.end!.id});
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
 const sourceFields:Record<string,string[]>={text:['text'],file:['text','filename','extension','size'],message:['text','sender','subject','has_attachment'],calendar:['text','subject'],project:['text','project_id','project_status']};
 for(const [i,n] of plan.nodes.slice(0,index).entries()){
  if(n.kind==='manual'){let kind='text';try{kind=config(n).kind;}catch{};(sourceFields[kind]||[]).forEach(f=>result.add(f));}
  if(n.kind==='read_file')sourceFields.file.forEach(f=>result.add(f));
  if(['ai','ai_check'].includes(n.kind)){result.add('text');result.add('result');}
  if(n.kind==='ai_check')result.add('matched');
  if(n.kind==='for_each'){const end=plan.nodes.findIndex(s=>s.id===config(n).end);if(i<index&&index<end){result.add('item');result.add('item_index');}}
 }
 return [...result];
}
function conditionError(c:Condition,keys:string[],depth=0):boolean{
 if(depth>4||!c||typeof c!=='object')return true;
 if('all' in c||'any' in c){const rows='all' in c?c.all:c.any;return !Array.isArray(rows)||!rows.length||rows.length>8||rows.some(v=>conditionError(v,keys,depth+1));}
 if('not' in c)return conditionError(c.not,keys,depth+1);
 if(!keys.includes(c.field)||!fields[c.field]||!operators[fields[c.field][1]].includes(c.op))return true;
 const kind=c.op==='exists'?'boolean':fields[c.field][1];return typeof c.value!==kind||kind==='number'&&!Number.isFinite(c.value)||typeof c.value==='string'&&(c.value.length>2000||c.value.includes('\0'));
}
export function sentenceError(plan:SentencePlan):string{
 if(plan.nodes.length<2||!plan.nodes.some(n=>['read_file','ai','ai_check','filter_text','project_note','save_file','save_note','create_task','notify'].includes(n.kind)))return 'Bitte eine Aktion ergänzen.';
 if(plan.nodes.length>(plan.version===2?14:60)||JSON.stringify(plan).length>30000)return 'Ablauf ist zu groß.';
 const ids=new Set<string>();
 for(const [i,n] of plan.nodes.entries()){
  if(!/^[0-9a-f]{32}$/.test(n.id)||ids.has(n.id)||!n.title.trim()||n.title.length>160||!names[n.kind]||n.config.length>(plan.version===2?4096:12000)||n.config.includes('\0'))return 'Ungültiger Baustein.';ids.add(n.id);
  if((i===0)!==(n.kind==='manual'))return 'Der erste und einzige Start ist manuell.';
  try{
   if(plan.version===3&&n.kind==='manual'){const c=config(n);if(!['text','file','message','calendar','project'].includes(c.kind))return 'Eine verfügbare Eingabequelle wählen.';if(c.kind==='file'&&!c.ref)return 'Quelle auswählen';if(c.kind==='project'&&(!c.project_id||!Number.isInteger(c.revision)))return 'Projekt auswählen';}
   if(n.kind==='read_file'&&(!n.config||!config(n).id))return 'Quelle auswählen';
   if(n.kind==='create_task'&&(!n.config||!config(n).project_id||!config(n).parent_id))return 'Projekt und Vorhaben auswählen.';
   if(n.kind==='project_note'&&(!n.config||!config(n).project_id||!Number.isInteger(config(n).revision)))return 'Projekt auswählen';
   if(['ai','ai_check','filter_text','save_file'].includes(n.kind)&&!n.config.trim())return 'Bitte die Aktion vollständig ausfüllen.';
   if(n.kind==='delay'&&(!/^\d+$/.test(n.config)||Number(n.config)>3600))return 'Wartezeit: null bis 3.600 Sekunden.';
   if(n.kind==='condition'&&conditionError(config(n) as Condition,available(plan,i)))return 'Bitte die Bedingung prüfen.';
   if(n.kind==='choose'&&config(n).cases.some((c:any)=>conditionError(c.when,available(plan,i))))return 'Bitte die Bedingung prüfen.';
  }catch{return 'Ungültige Bausteineinstellung.';}
 }
 try{const canonical=flatten(tree(plan),plan.version);if(canonical.nodes.some((n,i)=>Object.keys(n).some(key=>n[key as keyof Node]!==plan.nodes[i][key as keyof Node])))return 'Die Reihenfolge der Wege passt nicht zum Ablauf.';}catch(e){return (e as Error).message;}
 return '';
}
