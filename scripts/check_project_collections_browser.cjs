// Isolated browser fixtures; real RLS and persistence are covered by test_project_collections.py.
const {spawnSync}=require('node:child_process');
const {writeFileSync}=require('node:fs');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI, origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
const code=String.raw`async page => {
const assert=(ok,message)=>{if(!ok)throw Error(message)};
page.setDefaultTimeout(8000);
await page.unrouteAll({behavior:'wait'});
await page.addInitScript(()=>{ window.confirm=()=>true; });
const errors=[],writes=[],requests=[];page.on('pageerror',e=>errors.push(e.message));
const now=new Date().toISOString();
const blank={notes:'',archived:false,revision:1,role:'manager',created:now,updated:now};
let projects=[{...blank,id:'project-a',title:'Reise planen'},{...blank,id:'project-b',title:'Haus gestalten'}];
const links=new Map(projects.map(p=>[p.id,[]]));
let failSave=false, slow=false;
let revoked=false;
const conversation={id:'task-journal',conversation_id:'conversation-journal',title:'Berechtigtes Gespräch',prompt:'Eine frühere Frage',result:'Vertrauliche Testantwort',kind:'assistant',state:'completed',revision:1,can_write:true,attachments:[]};
const members=new Map();
await page.route('**/api/**',async route=>{
 const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();let value=[];
 requests.push(url);
 if(method!=='GET')writes.push({path,method,body:req.postDataJSON()});
 if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(path==='/api/me')value={user:{id:'fixture',name:'Fixture',email:'fixture@example.test',admin:true,csrf:'fixture'},can_create:true};
 if(path==='/api/conversations')value={items:revoked?[]:[conversation],next:null};
 if(path==='/api/conversations/conversation-journal'||path==='/api/tasks/task-journal'){
  if(revoked)return route.fulfill({status:404,json:{detail:'Nicht mehr freigegeben.'}});
  value=conversation;
 }
 if(path==='/api/project-collections/project-b/question-sources')value={project:projects.find(p=>p.id==='project-b'),items:[{id:'note-journal',kind:'note',title:'Anforderungen und offene Fragen',revision:1,eligible:true,reason:''}],next_offset:null};
 if(path==='/api/project-collections/project-b/questions')value={task:conversation,linked:true};
 if(path==='/api/health')value={worker:true};
 if(path==='/api/tasks/task-journal/sources')value={items:[],unavailable:0};
 if(path==='/api/provider')value={configured:false};
 if(path==='/api/security')value={totp:false};
 if(path==='/api/notifications')value={items:[],unread:0,next:null};
 const planning=path.match(/^\/api\/projects\/([^/]+)$/);
 if(planning){const p=projects.find(p=>p.id===planning[1]);value={project_id:p.id,role:p.role,project:{...p,kind:'project',parent_id:null,goal:'',attachments:[],depends:[],done:false},items:[],notes:[],files:[],tasks:[]};}
 const memberPath=path.match(/^\/api\/project-collections\/([^/]+)\/members$/);
 if(memberPath){
  const p=projects.find(p=>p.id===memberPath[1]);
  if(!members.has(p.id))members.set(p.id,[{id:'fixture',name:'Fixture',email:'fixture@example.test',role:'manager'}]);
  if(method==='PUT'){members.get(p.id).push({id:'reader',name:'Reader',...req.postDataJSON()});p.revision++;}
  value={owner_id:'fixture',revision:p.revision,items:members.get(p.id)};
 }
 if(path==='/api/project-collections'){
  if(method==='POST'){const p={...blank,...req.postDataJSON()};projects.push(p);links.set(p.id,[]);value=p;}
  else value={items:projects.filter(p=>p.title.toLowerCase().includes((url.searchParams.get('query')||'').toLowerCase())),next_offset:null};
 }
 if(path==='/api/project-collections/resources/search'){
  const query=url.searchParams.get('query');
  if(query==='alt')await new Promise(r=>setTimeout(r,500));
  value={items:[{id:query==='alt'?'old-file':'file-a',title:query==='alt'?'Veralteter Treffer':'Packliste.txt',kind:url.searchParams.get('kind')}],next_offset:null};
  if(url.searchParams.get('category')==='results')value={items:[
   {id:'result-ok',title:'Echte Recherche',kind:url.searchParams.get('kind'),task_kind:'research'},
   {id:'wrong-kind',title:'Unpassende Notiz',kind:'note',task_kind:'research'},
   {id:'wrong-subtype',title:'Gewöhnlicher Auftrag',kind:url.searchParams.get('kind'),task_kind:'manual'}],next_offset:null};
 }
 const match=path.match(/^\/api\/project-collections\/([^/]+)(\/links)?$/);
 if(match){
  const project=projects.find(p=>p.id===match[1]);
  if(!project)return route.fulfill({status:404,json:{detail:'Projekt nicht gefunden.'}});
  if(method==='PUT'){
   if(failSave){failSave=false;return route.fulfill({status:409,json:{detail:'Projekt inzwischen geändert. Bitte neu laden.'}})}
   Object.assign(project,req.postDataJSON(),{revision:project.revision+1});value=project;
  }else if(match[2]){
   const body=req.postDataJSON();
   if(method==='DELETE')links.set(project.id,links.get(project.id).filter(r=>r.resource_id!==body.resource_id));
   else links.get(project.id).push({kind:body.kind,resource_id:body.resource_id,available:true,resource:{id:body.resource_id,title:'Packliste.txt'}});
   project.revision++;value=project;
  }else{
   if(slow&&project.id==='project-a')await new Promise(r=>setTimeout(r,500));
   value={project,links:links.get(project.id),next_offset:null};
  }
 }
 await route.fulfill({json:value});
});
await page.goto('ORIGIN/?app=projects');
const projectNav=page.getByRole('navigation',{name:'Projekt auswählen',exact:true});
const content=page.getByRole('article',{name:'Projektinhalt',exact:true});
async function chooseProject(name) {
 const back=page.getByRole('button',{name:'Alle Projekte',exact:true});
 if(await back.isVisible())await back.click();
 await projectNav.getByRole('button',{name,exact:true}).click();
}
await projectNav.getByRole('button',{name:'Reise planen',exact:true}).waitFor();
assert(await content.count()===0,'Overview still has an empty detail panel');
await page.getByRole('searchbox',{name:'Projekte suchen',exact:true}).fill('Haus');
await projectNav.getByRole('button',{name:'Reise planen',exact:true}).waitFor({state:'hidden'});
await page.getByRole('searchbox',{name:'Projekte suchen',exact:true}).fill('');

await chooseProject('Reise planen');
await content.getByRole('heading',{name:'Reise planen',exact:true}).waitFor();
await content.getByRole('button',{name:'Inhalt zuordnen',exact:true}).click();
const dialog=page.getByRole('dialog',{name:'Inhalt zuordnen',exact:true});
await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
for(const [tab,kinds] of [['Quellen',['file','note']],['Gespräche',['conversation']],['Analysen & Recherchen',['project_task','task']],['Aufgaben',['task','project_task']],['Projektjournal',['file','note','conversation','task','project_task']]]){
 await content.getByRole('button',{name:tab,exact:true}).click();
 assert(await content.getByRole('button',{name:'Lumen Drive · Dateien',exact:true}).count()===(kinds.includes('file')?1:0),'Wrong Drive shortcut '+tab);
 assert(await content.getByRole('button',{name:'Lumen · Gespräche',exact:true}).count()===(kinds.includes('conversation')?1:0),'Wrong conversation shortcut '+tab);
 await content.getByRole('button',{name:'Inhalt zuordnen',exact:true}).click();
 assert(JSON.stringify(await dialog.locator('option').evaluateAll(nodes=>nodes.map(n=>n.value)))===JSON.stringify(kinds),'Wrong assignable kinds '+tab);
 if(tab==='Analysen & Recherchen'){
  await dialog.getByRole('button',{name:'Echte Recherche',exact:true}).waitFor();
  assert(await dialog.getByRole('button',{name:'Gewöhnlicher Auftrag',exact:true}).count()===0,'Untyped task offered as analysis');
  assert(await dialog.getByRole('button',{name:'Unpassende Notiz',exact:true}).count()===0,'Wrong resource kind offered as analysis');
  await dialog.getByRole('combobox').selectOption('task');
  await dialog.getByRole('button',{name:'Echte Recherche',exact:true}).waitFor();
 }
 await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
}
await content.getByRole('button',{name:'Inhalt zuordnen',exact:true}).click();
const oldSearch=page.waitForRequest(r=>new URL(r.url()).searchParams.get('query')==='alt');
await dialog.getByRole('searchbox').fill('alt');
await oldSearch;
await dialog.getByRole('searchbox').fill('neu');
await dialog.getByRole('button',{name:'Packliste.txt',exact:true}).click();
await content.getByRole('button',{name:'Packliste.txt Datei',exact:true}).waitFor();
assert(links.get('project-a').length===1,'Link not stored');
await content.getByRole('button',{name:'Zuordnung entfernen',exact:true}).click();
await content.getByText('Noch nichts zugeordnet.').first().waitFor();
assert(links.get('project-a').length===0,'Unlink failed');
await content.getByRole('button',{name:'Projektmitglieder',exact:true}).click();
const memberDialog=page.getByRole('dialog',{name:'Projektmitglieder',exact:true});
await memberDialog.getByRole('textbox',{name:'E-Mail',exact:true}).fill('reader@example.test');
await memberDialog.getByRole('button',{name:'Mitglied speichern',exact:true}).click();
await memberDialog.getByText('reader@example.test',{exact:false}).waitFor();
await memberDialog.getByRole('button',{name:'Schließen',exact:true}).click();
assert(members.get('project-a')[1].role==='reader','Wrong project member role');
await page.getByRole('button',{name:'Neues Projekt',exact:true}).click();
const editor=page.getByRole('dialog',{name:'Neues Projekt',exact:true});
await editor.getByRole('textbox',{name:'Name',exact:true}).fill('Sammlung ohne Arbeitsraum');
await editor.getByRole('textbox',{name:'Notizen',exact:true}).fill('Diese Notiz behalten.');
await editor.getByRole('button',{name:'Speichern',exact:true}).click();
await content.getByRole('heading',{name:'Sammlung ohne Arbeitsraum',exact:true}).waitFor();
assert(!writes.some(w=>w.path.includes('workspaces')),'Created a workspace');
await content.getByRole('button',{name:'Bearbeiten',exact:true}).click();
const edit=page.getByRole('dialog',{name:'Projekt bearbeiten',exact:true});
await edit.getByRole('textbox',{name:'Notizen',exact:true}).fill('Entwurf bleibt bei Konflikt.');
failSave=true;await edit.getByRole('button',{name:'Speichern',exact:true}).click();
await edit.getByRole('alert').waitFor();
assert(await edit.getByRole('textbox',{name:'Notizen',exact:true}).inputValue()==='Entwurf bleibt bei Konflikt.','Conflict discarded draft');
await edit.getByRole('button',{name:'Aktuelle Fassung laden',exact:true}).click();
await page.waitForFunction(()=>document.querySelector('dialog[open] textarea')?.value==='Diese Notiz behalten.');
await edit.getByRole('button',{name:'Abbrechen',exact:true}).click();
const beforeTrash=writes.length;
await content.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
await page.getByRole('dialog',{name:'Lumen Projekte · Papierkorb',exact:true}).getByRole('button',{name:'Abbrechen',exact:true}).click();
assert(writes.length===beforeTrash,'Cancelled trash changed project data');
await content.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
await page.getByRole('dialog',{name:'Lumen Projekte · Papierkorb',exact:true}).getByRole('button',{name:'In den Papierkorb',exact:true}).click();
await content.getByText('Im Papierkorb – Originalinhalte bleiben erhalten.').waitFor();
assert(await content.getByRole('button',{name:'Inhalt zuordnen',exact:true}).count()===0,'Archived project editable');
slow=true;
const oldDetail=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/project-collections/project-a');
await chooseProject('Reise planen');
await oldDetail;
await chooseProject('Haus gestalten');
await content.getByRole('heading',{name:'Haus gestalten',exact:true}).waitFor();
await page.waitForTimeout(600);
assert(await content.getByRole('heading',{name:'Haus gestalten',exact:true}).count()===1,'Late response replaced selection');
assert(await page.getByText('Veralteter Treffer',{exact:true}).count()===0,'Stale search result survived');
assert(writes.every(w=>w.path.startsWith('/api/project-collections')),'A link modified source data');
assert(new URL(page.url()).searchParams.get('project')==='project-b','Wrong project deep link');
assert(!new URL(page.url()).searchParams.has('workspace'),'Project link retains global workspace');
links.set('project-b',[
 {kind:'note',resource_id:'note-journal',created:'2026-10-13T09:15:00Z',available:true,resource:{id:'note-journal',title:'Anforderungen und offene Fragen'}},
 {kind:'project_task',resource_id:'analysis-journal',created:'2026-10-13T10:42:00Z',available:true,resource:{id:'analysis-journal',title:'Angebote im Vergleich',kind:'analysis',done:true}},
 {kind:'project_task',resource_id:'research-journal',created:'2026-10-13T11:00:00Z',available:true,resource:{id:'research-journal',title:'Erweiterbarkeit recherchieren',kind:'research',done:false}},
 {kind:'file',resource_id:'revoked-journal',created:'2026-10-13T08:00:00Z',available:false,resource:null},
]);
projects.find(p=>p.id==='project-b').notes='Die Anforderungen stehen. Als nächsten Schritt prüfen wir die offenen Fragen aus dem Vergleich.';
await page.reload();
await content.getByRole('heading',{name:'Haus gestalten',exact:true}).waitFor();

await page.getByText('Projekte werden geladen …',{exact:true}).waitFor({state:'hidden'});
await content.getByRole('button',{name:'Planung und Projektmaterial',exact:true}).click();
await page.getByRole('button',{name:'Neues Vorhaben',exact:true}).waitFor();
assert(!await page.getByLabel('Projekt',{exact:true}).count(),'Planning introduced a global project selector');
await page.getByRole('button',{name:'Zurück zum Projektjournal',exact:true}).click();
await content.getByRole('heading',{name:'Haus gestalten',exact:true}).waitFor();

await page.getByText('Projekte werden geladen …',{exact:true}).waitFor({state:'hidden'});
for(const width of [1440,768,390]){
 await page.setViewportSize({width,height:900});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow '+width);
}
await page.screenshot({path:'/tmp/lumen-project-collections-mobile.png',fullPage:true});
await page.setViewportSize({width:1440,height:1000});
await page.screenshot({path:'/tmp/lumen-project-collections-desktop.png',fullPage:true});
await content.getByRole('button',{name:'Analysen & Recherchen',exact:true}).click();
assert(await content.locator('.lpj-main').getByText('Angebote im Vergleich',{exact:true}).count()===1,'Analysis not grouped');
assert(await content.locator('.lpj-main').getByText('Anforderungen und offene Fragen',{exact:true}).count()===0,'Notes misclassified as analysis');
await content.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).fill('Welche Fragen sind offen?');
await content.getByRole('button',{name:'Zuordnung entfernen',exact:true}).first().click();
await content.getByRole('heading',{name:'Haus gestalten',exact:true}).waitFor();
assert(await content.getByRole('button',{name:'Analysen & Recherchen',exact:true}).getAttribute('aria-current')==='page','Refresh reset chosen journal tab');
assert(await content.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).inputValue()==='Welche Fragen sind offen?','Refresh lost question draft');
await content.getByRole('button',{name:'Projektjournal',exact:true}).click();
await content.getByRole('button',{name:'Quellen auswählen',exact:true}).click();
const questionDialog=page.getByRole('dialog',{name:'Frage mit Projektquellen',exact:true});
await questionDialog.getByRole('checkbox').check();
assert(!writes.some(w=>w.path.endsWith('/questions')||w.path==='/api/tasks'),'Selecting sources executed a task');
await questionDialog.getByRole('button',{name:'Mit Quellen fragen',exact:true}).click();
await questionDialog.waitFor({state:'hidden'});
const sent=writes.filter(w=>w.path.endsWith('/questions'));
assert(sent.length===1 && sent[0].body.sources[0].id==='note-journal' && sent[0].body.question==='Welche Fragen sind offen?','Question lost selected source or submitted twice');
await page.getByRole('region',{name:'Letzte Gespräche',exact:true}).getByRole('button',{name:'Berechtigtes Gespräch',exact:false}).click();
await page.locator('.conversation-transcript p').filter({hasText:/^Vertrauliche Testantwort$/}).waitFor();
await page.waitForResponse(response=>new URL(response.url()).pathname==='/api/tasks/task-journal').catch(()=>{throw Error('Selected task refresh absent: '+requests.slice(-20).map(url=>url.pathname+url.search).join(', '));});
assert(await page.locator('.conversation-transcript p').filter({hasText:/^Vertrauliche Testantwort$/}).count()===1,'Pagination discarded an authorized selection');
revoked=true;
await page.locator('.conversation-transcript p').filter({hasText:/^Vertrauliche Testantwort$/}).waitFor({state:'hidden'});
assert(!requests.some(url=>url.searchParams.has('workspace')),'Personal app request retains global scope');
assert(!errors.length,errors.join('\n'));
return 'PASS: collections, members, independent planning, conflict/draft/tab preservation, account navigation, pagination and task revocation, responsive 390/768/1440, explicit source question, no implicit task execution or global workspace requests, no runtime errors.';
}`.replaceAll('ORIGIN',origin);
const execution=spawnSync('/bin/bash',[cli,'--session',process.env.LUMEN_PROJECT_BROWSER_SESSION || 'lumen-collections-impl','run-code',code],{encoding:'utf8'});
const result=execution.stdout + execution.stderr;
writeFileSync(process.env.LUMEN_PROJECT_BROWSER_LOG || '/tmp/lumen-project-collections-browser.log',result);
if(result.includes('### Error')||!/### Result\s+"PASS:/.test(result))throw Error(result);
console.log(result.split('\n').find(line=>line.startsWith('"PASS:')));
