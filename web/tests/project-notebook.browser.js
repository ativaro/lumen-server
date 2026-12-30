async page => {
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');page.removeAllListeners('dialog');page.setDefaultTimeout(8000);
 const projectId='10000000-0000-4000-8000-000000000001',noteId='20000000-0000-4000-8000-000000000001',lockedId='20000000-0000-4000-8000-000000000002';
 let project={id:projectId,title:'Projektwissen gemeinsam verstehen',notes:'Entscheidungsgrundlagen, Gespräche und nächste Schritte.',revision:1,archived:false,role:'manager',updated:'2026-11-17T10:00:00Z'};
 const source=(id,kind,title,link={kind,resource_id:id},extra={})=>({id,kind,title,revision:1,eligible:true,reason:'',link,...extra});
 const sources=[source(noteId,'note','Anforderungen und offene Fragen'),source(lockedId,'note','Private gesperrte Notiz',undefined,{eligible:false,reason:'Diese Notiz ist für Lumen gesperrt.'})];
 const linkId='20000000-0000-4000-8000-000000000009',folderId='40000000-0000-4000-8000-000000000001',folderFile='40000000-0000-4000-8000-000000000002',existingFile='40000000-0000-4000-8000-000000000003';
 const folderSource=source(folderFile,'file','Messreihe 2025.csv',{kind:'folder',resource_id:folderId});
 const writes=[],errors=[],reads=[];let tasks=[],links=[{kind:'url',resource_id:linkId,available:true,resource:{id:linkId,title:'example.test/zinsen',url:'https://example.test/zinsen',revision:1,readable:true}},{kind:'folder',resource_id:folderId,available:true,resource:{id:folderId,title:'Messreihen',revision:1}}],items=[],status={changed:0,unavailable:0,added:0,outdated:false,sources:[]};let failNote=true,revoked=false,uploads={},detached=[];
 page.on('pageerror',error=>errors.push(error.message));
 await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-theme','graphite');window.confirm=()=>true;window.EventSource=class{constructor(){window.lumenLive=this;setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};});
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();let data=[];
  if(method!=='GET')writes.push({path,method,body:method==='PUT'?null:req.postDataJSON()});else reads.push(path);
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'notebook@example.test',csrf:'fixture',admin:true},can_create:true};
  if(path==='/api/health')data={worker:true};
  if(path==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(path==='/api/provider')data={configured:true};
  if(path==='/api/conversations')data={items:tasks,next:null};
  if(path==='/api/notifications')data={items:[],unread:0,next:null};
  if(path==='/api/project-collections')data={items:[project],next_offset:null};
  if(path===`/api/project-collections/${projectId}`)data={project,links,next_offset:null};
  if(path.endsWith('/question-sources')&&revoked)return route.fulfill({status:403,json:{detail:'Projekt nicht mehr freigegeben.'}});
  if(path.endsWith('/question-sources'))data={project,items:sources,next_offset:null};
  if(path.endsWith('/source-preview')){assert(req.postDataJSON().id===noteId,'Preview read a locked source');data={title:sources[0].title,text:'Eine geprüfte Quelle mit konkretem Inhalt.',provenance:{id:noteId,kind:'note',revision:1}};}
  if(path==='/api/project-collections/resources/search')data={items:url.searchParams.get('kind')==='note'?[{id:'20000000-0000-4000-8000-000000000003',kind:'note',title:'Zusätzliche Projektquelle',revision:1}]:[],next_offset:null};
  const bump=()=>{assert(req.postDataJSON().revision===project.revision,'Stale project revision '+req.postDataJSON().revision);project={...project,revision:project.revision+1};data=project;};
  if(path===`/api/project-collections/${projectId}/conversations`)data={items:[...links.filter(r=>r.kind==='conversation').map(r=>({...r,source:true})),...detached.map(r=>({...r,source:false}))],next_offset:null};
  if(path===`/api/project-collections/${projectId}/links`&&method==='POST'&&req.postDataJSON().kind==='conversation'){const id=req.postDataJSON().resource_id,ref=detached.find(r=>r.resource_id===id);detached=detached.filter(r=>r!==ref);links.push(ref);sources.push(source(id,'conversation',ref.resource.title,{kind:'conversation',resource_id:id}));bump();}
  else if(path===`/api/project-collections/${projectId}/links`&&method==='DELETE'){const body=req.postDataJSON();if(body.kind==='conversation')detached.push(links.find(r=>r.resource_id===body.resource_id));sources.splice(sources.findIndex(s=>s.link.kind===body.kind&&s.link.resource_id===body.resource_id),1);links=links.filter(r=>r.resource_id!==body.resource_id);bump();}
  else if(path===`/api/project-collections/${projectId}/links`){const body=req.postDataJSON(),title=uploads[body.resource_id]||'Zusätzliche Projektquelle';sources.push(source(body.resource_id,body.kind,title));links.push({kind:body.kind,resource_id:body.resource_id,available:true,resource:{id:body.resource_id,title,revision:1}});bump();}
  if(path===`/api/project-collections/${projectId}/folder-exclusions`){const body=req.postDataJSON();assert(body.folder_id===folderId&&body.file_id===folderFile,'Folder file left out by the wrong assignment');if(method==='POST')sources.splice(sources.indexOf(folderSource),1);else sources.push(folderSource);bump();}
  if(path==='/api/files')data=url.searchParams.get('name')==='Bestand.txt'?[{id:existingFile,revision:4,folder_id:null}]:[];
  if(path.startsWith('/api/drive/uploads/')){
   const id=path.split('/')[4];
   if(method==='POST'&&!path.endsWith('/finish')){const body=req.postDataJSON();uploads[id]={name:body.name,size:body.size};data={id,offset:0,size:body.size};}
   else if(method==='PUT')data={id,offset:uploads[id].size,size:uploads[id].size};
   else{const fileId=crypto.randomUUID();uploads[fileId]=uploads[id].name;data={id:fileId,name:uploads[id].name,version:1};}
  }
  if(path.endsWith('/questions')){
   const body=req.postDataJSON();const id=crypto.randomUUID();const task={id,conversation_id:id,kind:'assistant',state:'completed',title:body.format?'Ausarbeitung: '+body.format:body.question,prompt:body.question,result:'## Belegtes Ergebnis\n\nDie Anforderungen sind festgehalten. [1](/?app=note&document='+noteId+')',revision:1,context_revision:1,generation:1,can_write:true,attachments:[],created:new Date().toISOString(),project_context:{id:projectId,title:project.title,revision:project.revision,purpose:body.purpose||'conversation',format:body.format||null,length:body.length||'standard'}};
   status={...status,sources:body.sources};tasks.push(task);links.push({kind:'conversation',resource_id:id,available:true,resource:{id,conversation_id:id,title:task.title,kind:body.purpose||'assistant',format:body.format,state:'completed',revision:1}});project={...project,revision:project.revision+1};data={task,linked:true};
  }
  if(path.startsWith('/api/tasks/')||path.startsWith('/api/conversations/')){
   const id=path.split('/')[3];const task=tasks.find(t=>t.id===id);if(path.endsWith('/history'))data=task?[task]:[];else if(path.endsWith('/sources'))data={items:[],unavailable:0};else if(task)data=task;
  }
  if(path.includes('/outputs/')){const id=path.split('/')[5];data={document:{format:'comparison',title:'Belegtes Ergebnis',summary:'Die Anforderungen sind festgehalten.',citations:[{kind:'note',id:noteId,revision:1,title:'Anforderungen und offene Fragen'}],content:{columns:['Quelle','Befund'],rows:[{cells:['Anforderungen','Festgehalten'],sources:[1]}]}},layout:null,artifact_id:id,content_url:'/api/fixture-content'};}
  if(path.endsWith('/file-updates'))data={files:[]};
  if(path.endsWith('/source-status'))data=status;
  if(path==='/api/documents'){
   if(failNote){failNote=false;return route.fulfill({status:503,json:{detail:'Vorübergehend nicht verfügbar.'}});}
   data={id:'30000000-0000-4000-8000-000000000001',...req.postDataJSON(),revision:1};
  }
  if(path===`/api/project-collections/${projectId}/tasks`){
   if(method==='POST'){const body=req.postDataJSON();const row={...body,project_id:projectId,revision:1,done:false,archived:false,due:null,action:null,code_entry_id:null,code_revision:null,last_action:null,reminder:null};items.push(row);data=row;}else data={items};
  }
  return route.fulfill({json:data});
 });
 await page.setViewportSize({width:1440,height:1000});
 await page.goto(origin+'/?app=projects&project='+projectId);
 const article=page.getByRole('article',{name:'Projektinhalt'});await article.getByRole('heading',{name:project.title,exact:true}).waitFor();
 const sidebar=article.getByRole('complementary',{name:/^Quellen/});
 const note=sidebar.getByRole('checkbox',{name:/Lumen darf lesen: Anforderungen/});
 await note.waitFor();
 let resume;
 const held=new Promise(resolve=>{resume=resolve;});
 await page.route('**/question-sources',async route=>{await held;await route.fallback();},{times:1});
 sources.push(folderSource);await page.evaluate(()=>dispatchEvent(new Event('lumen-project-files')));
 await sidebar.locator('.lpn-skeleton').waitFor();
 try{
  assert(await note.isEnabled(),'A visible source cannot be changed during refresh');
  await note.uncheck();
  assert(await sidebar.getByRole('checkbox',{name:/Private gesperrte Notiz/}).isDisabled(),'Refresh unlocked a private note');
 }finally{resume();}
 const fromFolder=sidebar.getByRole('checkbox',{name:'Lumen darf lesen: Messreihe 2025.csv',exact:true});await fromFolder.waitFor();await sidebar.getByText('Datei · Version 1 · aus Ordner „Messreihen“',{exact:true}).waitFor();
 assert(!await note.isChecked(),'The late refresh forgot the exclusion');
 await note.check();
 await sidebar.getByRole('button',{name:'Aus dem Projekt entfernen: Messreihe 2025.csv',exact:true}).click();await sidebar.getByRole('alertdialog').getByRole('button',{name:'Entfernen',exact:true}).click();await fromFolder.waitFor({state:'detached'});
 await sidebar.getByRole('button',{name:'Zurücknehmen',exact:true}).click();await fromFolder.waitFor();
 const excluded=writes.filter(w=>w.path.endsWith('/folder-exclusions'));assert(excluded.map(w=>w.method).join()==='POST,DELETE'&&!writes.some(w=>w.path.endsWith('/links')),'Folder file was not left out and taken back by its folder');
 sources.splice(sources.indexOf(folderSource),1);await page.evaluate(()=>dispatchEvent(new Event('lumen-project-files')));await fromFolder.waitFor({state:'detached'});writes.length=0;
 await sidebar.getByRole('button',{name:'Quelle hinzufügen',exact:true}).click();assert(await sidebar.locator('.lpn-add-kinds button').count()===5,'Not all five source kinds are offered');
 await sidebar.locator('.lpn-add-kinds').getByRole('button',{name:/^Notiz/}).click();await sidebar.locator('.lpn-add-found').getByRole('button',{name:/Zusätzliche Projektquelle/}).click();
 const added=sidebar.getByRole('checkbox',{name:/Zusätzliche Projektquelle/});await added.waitFor();await sidebar.getByText('Lumen liest 3 von 5 Quellen',{exact:true}).waitFor();
 await sidebar.getByRole('button',{name:'Aus dem Projekt entfernen: Zusätzliche Projektquelle',exact:true}).click();
 const question=sidebar.getByRole('alertdialog');await question.getByText('Die Notiz bleibt in Notes.').waitFor();assert(!writes.some(w=>w.method==='DELETE'),'Source was removed without confirmation');
 await question.getByRole('button',{name:'Entfernen',exact:true}).click();await added.waitFor({state:'detached'});
 await sidebar.getByRole('button',{name:'Zurücknehmen',exact:true}).click();await added.waitFor();
 const changes=writes.filter(w=>w.path.endsWith('/links'));assert(changes.map(w=>w.method).join()==='POST,DELETE,POST'&&changes.every(w=>w.body.kind==='note'&&w.body.resource_id===changes[0].body.resource_id)&&changes.map(w=>w.body.revision).join()==='3,4,5','Remove and undo did not unlink and relink the same source');
 await sidebar.getByRole('button',{name:'Quelle hinzufügen',exact:true}).click();await sidebar.locator('.lpn-add-kinds').getByRole('button',{name:/^Datei Vom Gerät oder aus Lumen Drive/}).click();
 await sidebar.locator('.lpn-upload input[type=file]').setInputFiles([{name:'Messprotokoll.txt',mimeType:'text/plain',buffer:Buffer.from('Messwert 37')},{name:'Bestand.txt',mimeType:'text/plain',buffer:Buffer.from('Neue Fassung')}]);
 await sidebar.getByRole('alertdialog').getByText('„Bestand.txt“ gibt es in Drive schon. Als neue Version speichern? Die bisherige Fassung bleibt erhalten.',{exact:true}).waitFor();
 await sidebar.getByRole('alertdialog').getByRole('button',{name:'Neue Version speichern',exact:true}).click();
 await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: Bestand.txt',exact:true}).waitFor();await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: Messprotokoll.txt',exact:true}).waitFor();
 const started=writes.filter(w=>/\/api\/drive\/uploads\/[^/]+$/.test(w.path)&&w.method==='POST').map(w=>w.body);
 assert(started.length===2&&started[0].name==='Messprotokoll.txt'&&started[0].folder===null&&started[0].replaces===null&&started[1].name==='Bestand.txt'&&started[1].replaces===existingFile&&started[1].revision===4,'Device upload did not use the Drive upload with a confirmed new version');
 const fileLinks=writes.filter(w=>w.path.endsWith('/links')&&w.body.kind==='file');assert(fileLinks.length===2&&fileLinks.map(w=>w.body.revision).join()==='6,7','Uploaded files were not linked one after another');
 assert(!writes.some(w=>w.path.startsWith('/api/documents')),'Removing a source touched the note itself');
 await sidebar.locator('.lpn-source-open',{hasText:'Anforderungen und offene Fragen'}).click();
 const preview=page.getByRole('dialog',{name:'Quelle ansehen'});await preview.getByText('Eine geprüfte Quelle mit konkretem Inhalt.').waitFor();await preview.getByRole('button',{name:'Fertig',exact:true}).click();
 assert(await sidebar.getByRole('checkbox',{name:/Private gesperrte Notiz/}).isDisabled(),'Locked source became selectable');
 await sidebar.getByRole('button',{name:'Keine',exact:true}).click();await sidebar.getByText('Lumen liest 0 von 7 Quellen',{exact:true}).waitFor();
 await article.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).fill('Was wissen wir ohne Quellen?');
 await article.getByRole('button',{name:'Senden',exact:true}).click();
 await article.getByRole('heading',{name:'Belegtes Ergebnis',exact:true}).waitFor();
 const first=writes.find(w=>w.path.endsWith('/questions')).body;assert(first.selected_sources===true&&first.sources.length===0&&!('web_links' in first),'Empty selection silently became all sources');
 await article.getByRole('button',{name:'In Notes speichern',exact:true}).click();await article.getByRole('alert').filter({hasText:'Vorübergehend'}).waitFor();
 await article.getByRole('button',{name:'In Notes speichern',exact:true}).click();await article.getByRole('button',{name:'In Notes gespeichert',exact:true}).waitFor();
 const notes=writes.filter(w=>w.path==='/api/documents');assert(notes.length===2&&notes[0].body.operation_id===notes[1].body.operation_id,'Note retry changed its idempotency key');assert(notes[0].body.ai_allowed===false,'Saving unexpectedly enabled AI access');
 status={changed:1,unavailable:0,added:1,outdated:true,sources:[]};await page.evaluate(()=>dispatchEvent(new Event('lumen-project-files')));await article.getByText('Quellenstand geändert',{exact:true}).waitFor();
 await article.getByRole('button',{name:'Gesprächsübersicht',exact:true}).click();
 await sidebar.getByRole('checkbox',{name:/Lumen darf lesen: Anforderungen/}).check();await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: example.test/zinsen',exact:true}).check();
 await article.getByRole('button',{name:'Ausarbeitungen',exact:true}).click();
 await article.getByRole('button',{name:/Vergleich Gemeinsamkeiten/}).click();
 assert((await article.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).getAttribute('placeholder')).includes('Widersprüche'),'Comparison does not explain its actual work');
 await article.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).fill('');
 await page.screenshot({path:'output/playwright/project-notebook/studio-graphit.png',fullPage:true,animations:'disabled'});
 await article.getByRole('button',{name:'Vergleich erstellen',exact:true}).click();await article.getByRole('heading',{name:'Belegtes Ergebnis',exact:true}).waitFor();
 await article.getByRole('button',{name:/Quelle 1: Anforderungen/}).first().click();await preview.getByText('Eine geprüfte Quelle mit konkretem Inhalt.').waitFor();assert(new URL(page.url()).searchParams.get('app')==='projects','Citation left the project');await preview.getByRole('button',{name:'Fertig',exact:true}).click();
 const output=writes.filter(w=>w.path.endsWith('/questions')).at(-1).body;assert(output.format==='comparison'&&output.purpose==='analysis'&&output.sources[0].id===noteId&&output.sources[0].revision===1&&output.web_links.join()===linkId,'Output lost format or exact source boundary');
 assert(output.question.includes('Vergleiche')&&output.question.includes('Widersprüche'),'Comparison submitted a generic summary prompt');
 await article.getByRole('button',{name:'Aufgabe erstellen',exact:true}).click();const taskDialog=page.getByRole('dialog',{name:'Aufgabe aus Ergebnis'});await taskDialog.getByRole('textbox',{name:'Aufgabe',exact:true}).fill('Offene Frage klären');await taskDialog.getByRole('button',{name:'Aufgabe erstellen',exact:true}).click();
 await article.getByRole('textbox',{name:'Titel',exact:true}).waitFor();assert(items.length===1&&items[0].notes.includes('app=conversations&task='),'Result task lost its provenance');
 await article.getByRole('navigation',{name:'Projektansichten',exact:true}).getByRole('button',{name:'Gespräch',exact:true}).click();const back=article.getByRole('button',{name:/^(Gesprächsübersicht|Alle Ausarbeitungen)$/,exact:true});if(await back.count())await back.click();
 await page.screenshot({path:'output/playwright/project-notebook/conversation-graphit.png',fullPage:true,animations:'disabled'});
 await article.getByRole('button',{name:'Ausarbeitungen',exact:true}).click();
 await article.getByRole('button',{name:/Bericht Erkenntnisse/}).click();
 await article.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).fill('');
 await article.getByRole('button',{name:'Bericht erstellen',exact:true}).click();
 await article.getByRole('heading',{name:'Belegtes Ergebnis',exact:true}).waitFor();
 const report=writes.filter(w=>w.path.endsWith('/questions')).at(-1).body;
 assert(report.format==='report'&&report.question!==output.question&&report.question.includes('zusammenhängenden Bericht'),'Report and comparison submit the same work');
 await article.getByRole('button',{name:'Alle Ausarbeitungen',exact:true}).click();
 // More than 20 sources: "Alle" and leaving one out needs no explicit selection.
 for(let i=0;i<21;i++)sources.push(source('50000000-0000-4000-8000-0000000000'+String(i).padStart(2,'0'),'note','Messnotiz '+String(i).padStart(2,'0')));
 await page.evaluate(()=>dispatchEvent(new Event('lumen-project-files')));await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: Messnotiz 20',exact:true}).waitFor();
 await sidebar.getByRole('button',{name:'Alle',exact:true}).click();const total=sources.filter(s=>s.eligible).length+1,all=sources.length+2;
 await sidebar.getByText(`Lumen liest ${total} von ${all} Quellen`,{exact:true}).waitFor();
 await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: Messnotiz 07',exact:true}).uncheck();await sidebar.getByText(`Lumen liest ${total-1} von ${all} Quellen`,{exact:true}).waitFor();
 assert(await sidebar.getByRole('alert').count()===0,'Leaving one of more than 20 sources out was refused');
 await article.getByRole('navigation',{name:'Projektansichten',exact:true}).getByRole('button',{name:'Gespräch',exact:true}).click();
 await article.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).fill('Was zeigen die Messnotizen?');await article.getByRole('button',{name:'Senden',exact:true}).click();
 await article.getByRole('heading',{name:'Belegtes Ergebnis',exact:true}).waitFor();
 const except=writes.filter(w=>w.path.endsWith('/questions')).at(-1).body;
 assert(except.selected_sources===false&&except.sources.length===0&&except.excluded.length===1&&except.excluded[0].kind==='note'&&except.excluded[0].id==='50000000-0000-4000-8000-000000000007','All except one did not send the one left out');
 await article.getByRole('button',{name:/^(Gesprächsübersicht|Alle Ausarbeitungen)$/,exact:true}).click();
 // A conversation removed as a source stays under "Bisherige Gespräche" and is added again there.
 const talk=links.find(r=>r.kind==='conversation'&&r.resource.title==='Was zeigen die Messnotizen?');
 // Its answer finishes: the live event alone brings the conversation into the source column.
 sources.push(source(talk.resource_id,'conversation',talk.resource.title,{kind:'conversation',resource_id:talk.resource_id}));await page.evaluate(()=>window.lumenLive.onmessage({data:JSON.stringify({kind:'task.completed',payload:{id:'turn'}})}));
 await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: '+talk.resource.title,exact:true}).waitFor();
 const listed=article.locator('.lpn-resource',{hasText:talk.resource.title});await listed.getByText('Ist Quelle',{exact:true}).waitFor();
 await sidebar.getByRole('button',{name:'Aus dem Projekt entfernen: '+talk.resource.title,exact:true}).click();
 await sidebar.getByRole('alertdialog').getByText('Das Gespräch bleibt erhalten. Gespräche aus diesem Projekt bleiben unter „Bisherige Gespräche“.',{exact:false}).waitFor();
 await sidebar.getByRole('alertdialog').getByRole('button',{name:'Entfernen',exact:true}).click();
 await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: '+talk.resource.title,exact:true}).waitFor({state:'detached'});
 await listed.getByRole('button',{name:'Als Quelle hinzufügen',exact:true}).click();await listed.getByText('Ist Quelle',{exact:true}).waitFor();
 await sidebar.getByRole('checkbox',{name:'Lumen darf lesen: '+talk.resource.title,exact:true}).waitFor();
 const relinked=writes.filter(w=>w.path.endsWith('/links')).slice(-2);assert(relinked.map(w=>w.method).join()==='DELETE,POST'&&relinked.every(w=>w.body.kind==='conversation'&&w.body.resource_id===talk.resource_id),'Conversation was not detached and added again as a source');
 const sizes=[];for(const width of [1056,736,390,320]){
  await page.setViewportSize({width,height:900});
  await article.getByRole('button',{name:'Ausarbeitungen',exact:true}).click();
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);assert(!overflow,'Horizontal overflow at '+width);sizes.push({width,overflow});
 }
 await page.reload();await article.getByRole('heading',{name:project.title,exact:true}).waitFor();await page.waitForFunction(()=>!document.querySelector('.lpn-skeleton'));
 assert(await sidebar.locator('.lpn-source-toggle').getAttribute('aria-expanded')==='false'&&await sidebar.locator('.lpn-source-body').isHidden(),'Mobile sources should start collapsed');
 await article.getByRole('button',{name:'Ausarbeitungen',exact:true}).click();
 await page.screenshot({path:'output/playwright/project-notebook/studio-mobile.png',fullPage:true,animations:'disabled'});
 await page.setViewportSize({width:1440,height:1000});
 for(const theme of ['graphite','atelier','glass','midnight']){
  await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
  await page.screenshot({path:'output/playwright/project-notebook/studio-'+theme+'.png',fullPage:true,animations:'disabled'});
 }
 assert(!reads.some(p=>p.includes('workspace')),'Unexpected product scope');
 revoked=true;await page.evaluate(()=>dispatchEvent(new Event('focus')));await article.getByText('Projekt konnte nicht geladen werden.',{exact:true}).waitFor();assert(await article.getByRole('heading',{name:project.title,exact:true}).count()===0,'Revoked project remained visible');
 assert(errors.length===0,'Page errors: '+errors.join('; '));
 return {passed:true,synthetic:true,backend:'mocked; real RLS and persistence checked by pytest',checks:['source assignment','device upload into Drive','new version only when confirmed','folder file left out and taken back','all except one of more than 20','conversation stays listed when removed as source','source preview','locked source','explicit empty selection','in-project answer','note retry','source change notice','output format and exact source revision','result task provenance','responsive overflow'],sizes,questions:writes.filter(w=>w.path.endsWith('/questions')).length,errors};
}
