async page => {
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');page.removeAllListeners('dialog');page.setDefaultTimeout(8000);
 const projectId='10000000-0000-4000-8000-000000000001',noteId='20000000-0000-4000-8000-000000000001',lockedId='20000000-0000-4000-8000-000000000002';
 let project={id:projectId,title:'Projektwissen gemeinsam verstehen',notes:'Entscheidungsgrundlagen, Gespräche und nächste Schritte.',revision:1,archived:false,role:'manager',updated:'2026-11-17T10:00:00Z'};
 const sources=[{id:noteId,kind:'note',title:'Anforderungen und offene Fragen',revision:1,eligible:true,reason:''},{id:lockedId,kind:'note',title:'Private gesperrte Notiz',revision:1,eligible:false,reason:'Diese Notiz ist für Lumen gesperrt.'}];
 const linkId='20000000-0000-4000-8000-000000000009';
 const writes=[],errors=[],reads=[];let tasks=[],links=[{kind:'url',resource_id:linkId,available:true,resource:{id:linkId,title:'example.test/zinsen',url:'https://example.test/zinsen',revision:1,readable:true}}],items=[],status={changed:0,unavailable:0,added:0,outdated:false,sources:[]};let failNote=true,revoked=false;
 page.on('pageerror',error=>errors.push(error.message));
 await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-theme','graphite');window.confirm=()=>true;});
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();let data=[];
  if(method!=='GET')writes.push({path,method,body:req.postDataJSON()});else reads.push(path);
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'notebook@example.test',csrf:'fixture',admin:true},can_create:true};
  if(path==='/api/health')data={worker:true};
  if(path==='/api/provider')data={configured:true};
  if(path==='/api/conversations')data={items:tasks,next:null};
  if(path==='/api/notifications')data={items:[],unread:0,next:null};
  if(path==='/api/project-collections')data={items:[project],next_offset:null};
  if(path===`/api/project-collections/${projectId}`)data={project,links,next_offset:null};
  if(path.endsWith('/question-sources')&&revoked)return route.fulfill({status:403,json:{detail:'Projekt nicht mehr freigegeben.'}});
  if(path.endsWith('/question-sources'))data={project,items:sources,next_offset:null};
  if(path.endsWith('/source-preview')){assert(req.postDataJSON().id===noteId,'Preview read a locked source');data={title:sources[0].title,text:'Eine geprüfte Quelle mit konkretem Inhalt.',provenance:{id:noteId,kind:'note',revision:1}};}
  if(path==='/api/project-collections/resources/search')data={items:url.searchParams.get('kind')==='note'?[{id:'20000000-0000-4000-8000-000000000003',kind:'note',title:'Zusätzliche Projektquelle',revision:1}]:[],next_offset:null};
  if(path===`/api/project-collections/${projectId}/links`&&method==='DELETE'){const body=req.postDataJSON();sources.splice(sources.findIndex(s=>s.id===body.resource_id),1);links=links.filter(r=>r.resource_id!==body.resource_id);project={...project,revision:project.revision+1};data=project;}
  else if(path===`/api/project-collections/${projectId}/links`){const body=req.postDataJSON();sources.push({id:body.resource_id,kind:body.kind,title:'Zusätzliche Projektquelle',revision:1,eligible:true,reason:''});links.push({kind:body.kind,resource_id:body.resource_id,available:true,resource:{id:body.resource_id,title:'Zusätzliche Projektquelle',revision:1}});project={...project,revision:project.revision+1};data=project;}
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
 await sidebar.getByRole('button',{name:'Quelle hinzufügen',exact:true}).click();assert(await sidebar.locator('.lpn-add-kinds button').count()===5,'Not all five source kinds are offered');
 await sidebar.locator('.lpn-add-kinds').getByRole('button',{name:/^Notiz/}).click();await sidebar.locator('.lpn-add-found').getByRole('button',{name:/Zusätzliche Projektquelle/}).click();
 const added=sidebar.getByRole('checkbox',{name:/Zusätzliche Projektquelle/});await added.waitFor();await sidebar.getByText('Lumen liest 3 von 4 Quellen',{exact:true}).waitFor();
 await sidebar.getByRole('button',{name:'Aus dem Projekt entfernen: Zusätzliche Projektquelle',exact:true}).click();
 const question=sidebar.getByRole('alertdialog');await question.getByText('Die Notiz bleibt in Notes.').waitFor();assert(!writes.some(w=>w.method==='DELETE'),'Source was removed without confirmation');
 await question.getByRole('button',{name:'Entfernen',exact:true}).click();await added.waitFor({state:'detached'});
 await sidebar.getByRole('button',{name:'Rückgängig',exact:true}).click();await added.waitFor();
 const changes=writes.filter(w=>w.path.endsWith('/links'));assert(changes.map(w=>w.method).join()==='POST,DELETE,POST'&&changes.every(w=>w.body.kind==='note'&&w.body.resource_id===changes[0].body.resource_id)&&changes.map(w=>w.body.revision).join()==='1,2,3','Remove and undo did not unlink and relink the same source');
 assert(!writes.some(w=>w.path.startsWith('/api/documents')),'Removing a source touched the note itself');
 await sidebar.locator('.lpn-source-open',{hasText:'Anforderungen und offene Fragen'}).click();
 const preview=page.getByRole('dialog',{name:'Quelle ansehen'});await preview.getByText('Eine geprüfte Quelle mit konkretem Inhalt.').waitFor();await preview.getByRole('button',{name:'Fertig',exact:true}).click();
 assert(await sidebar.getByRole('checkbox',{name:/Private gesperrte Notiz/}).isDisabled(),'Locked source became selectable');
 await sidebar.getByRole('button',{name:'Keine',exact:true}).click();await sidebar.getByText('Lumen liest 0 von 4 Quellen',{exact:true}).waitFor();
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
 return {passed:true,synthetic:true,backend:'mocked; real RLS and persistence checked by pytest',checks:['source assignment','source preview','locked source','explicit empty selection','in-project answer','note retry','source change notice','output format and exact source revision','result task provenance','responsive overflow'],sizes,questions:writes.filter(w=>w.path.endsWith('/questions')).length,errors};
}
