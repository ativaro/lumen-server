async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m);};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private project fixture required');
 const id='20000000-0000-4000-8000-000000000001',first='20000000-0000-4000-8000-000000000002',second='20000000-0000-4000-8000-000000000003';
 let project={id,title:'Lumen Gartenplanung',notes:'Angebote und nächste Schritte',revision:1,archived:false,role:'manager'},latest;
 const base={id:first,conversation_id:first,title:'Welche Quellen sind vorhanden?',prompt:'Welche Quellen sind vorhanden?',result:null,kind:'assistant',state:'queued',created:'2026-10-21T12:00:00Z',revision:1,can_write:true,attachments:[],project_context:{id,title:project.title,revision:2}};
 const blocked=[],errors=[],writes=[],reads=[];
 page.setDefaultTimeout(8000);page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname,method=req.method();const send=json=>route.fulfill({json});
  (method==='GET'?reads:writes).push({path,body:method==='GET'?null:req.postDataJSON()});
  if(path==='/api/project-collections')return send({items:[project],next_offset:null});
  if(path==='/api/project-collections/'+id+'/question-sources')return send({project,items:[],next_offset:null});
  if(path==='/api/project-collections/'+id+'/conversations')return send({items:latest?[{kind:'conversation',resource_id:first,available:true,source:true,resource:latest}]:[],next_offset:null});
  if(path.endsWith('/file-updates'))return send({files:[]});
  if(path.endsWith('/source-status'))return send({changed:0,unavailable:0,added:0,outdated:false,sources:[]});
  if(path==='/api/project-collections/'+id)return send({project,links:latest?[{kind:'conversation',resource_id:first,available:true,resource:latest}]:[],next_offset:null});
  if(path==='/api/project-collections/'+id+'/questions'){
   const body=req.postDataJSON();assert(body.project_chat&&body.sources.length===0&&body.revision===project.revision,'Lost project boundary');
   latest=base;project={...project,revision:2};return send({task:base});
  }
  if(path==='/api/tasks'&&method==='POST'){
   const body=req.postDataJSON();assert(body.parent_id===first&&!body.attachments&&!body.context_ids&&!body.service_ids,'Expanded project follow-up context');
   latest={...base,id:second,parent_id:first,prompt:body.prompt,state:'completed',revision:2,result:'Die Planung bleibt im Projekt.\n\n| Quelle | Status |\n| --- | --- |\n| Gartenangebot.pdf | Gelesen |'};return send(latest);
  }
  if(path==='/api/tasks/'+first+'/cancel'&&method==='POST'){
   latest={...latest,state:'cancelled',revision:3,result:'Gartenangebot.pdf gehört zu diesem Projekt.'};return send(latest);
  }
  if(path==='/api/conversations/'+first)return send(latest);
  if(path==='/api/tasks/'+latest?.id){if(latest.state==='queued')latest={...latest,state:'running',revision:2};return send(latest);}
  if(path.endsWith('/tools'))return send([{id:'tool',name:'lumen_project_read',label:'Projekt lesen',state:'completed',error:null}]);
  if(path.endsWith('/history'))return send([{...base,state:'completed',result:'Gartenangebot.pdf gehört zu diesem Projekt.'},latest]);
  // An answer asks what Lumen did in its run; a window of a device may be refused, and then shows none of it.
  if(path==='/api/acts')return route.fulfill({status:403,json:{detail:'Nicht für diese App-Sitzung freigegeben.'}});
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Nicht für diese App-Sitzung freigegeben.'}});
 });
 await page.goto(origin+'/tests/desktop-projects.html?app=projects&presentation=desktop');
 await page.getByRole('button',{name:project.title,exact:true}).click();
 const question=page.getByRole('textbox',{name:'Frage zum Projekt',exact:true});await question.fill(base.prompt);await question.press('Shift+Enter');assert((await question.inputValue()).endsWith('\n'),'Shift+Enter lost newline');await question.fill(base.prompt);
 await question.press('Enter');
 await page.getByRole('button',{name:'Antwort stoppen',exact:true}).waitFor();
 const runningInput=page.getByRole('textbox',{name:'Frage zum Projekt',exact:true});
 await runningInput.fill('Was folgt als Nächstes?');await runningInput.press('Enter');
 assert(writes.filter(r=>r.path==='/api/tasks').length===0,'Running Enter submitted a second project task');
 const sizes=[];
 for(const width of [900,390]){
  await page.setViewportSize({width,height:1000});await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  const toggle=page.getByRole('button',{name:'Arbeitsschritte',exact:true});
  if(await toggle.getAttribute('aria-expanded')==='true')await toggle.click();
  const measure=()=>page.locator('.lpj-chat').evaluate(node=>{
   const layout=node.querySelector('.conversation-layout').getBoundingClientRect(),main=node.querySelector('.conversation-main').getBoundingClientRect(),panel=node.querySelector('.conversation-context').getBoundingClientRect();
   return {layoutWidth:layout.width,mainWidth:main.width,layoutHeight:layout.height,panelHeight:panel.height,panelRight:panel.right,layoutRight:layout.right};
  });
  const closed=await measure();await toggle.click();await page.getByRole('complementary',{name:'Arbeitsschritte',exact:true}).waitFor();const opened=await measure();
  assert(Math.abs(opened.mainWidth-closed.mainWidth)<2&&Math.abs(opened.mainWidth-opened.layoutWidth)<2,'Project overlay reserves a column at '+width+': '+JSON.stringify({closed,opened}));
  assert(opened.panelHeight>=opened.layoutHeight-2,'Project overlay retains obsolete height cap at '+width+': '+JSON.stringify(opened));
  assert(opened.panelRight<=opened.layoutRight+2,'Project overlay escapes horizontal boundary at '+width);
  await page.getByRole('complementary',{name:'Arbeitsschritte',exact:true}).getByRole('button',{name:'Schließen',exact:true}).click();
  await runningInput.scrollIntoViewIfNeeded();assert(await runningInput.isVisible()&&await page.getByRole('button',{name:'Antwort stoppen',exact:true}).isVisible(),'Running project composer missing at '+width);
  sizes.push({width,...opened});
 }
 await page.getByRole('button',{name:'Antwort stoppen',exact:true}).click();
 await page.getByRole('button',{name:'Frage senden',exact:true}).waitFor();
 assert(await runningInput.inputValue()==='Was folgt als Nächstes?','Project cancellation erased the draft');
 await page.setViewportSize({width:1440,height:1000});
 await page.getByText('Gartenangebot.pdf gehört zu diesem Projekt.',{exact:true}).waitFor();
 assert(await page.getByRole('dialog').count()===0,'Project question opened source picker');
 assert(await page.getByRole('button',{name:'Neues Gespräch',exact:true}).count()===0,'Project chat exposed generic task creation');
 assert(await page.getByRole('button',{name:'Als Werkzeug speichern',exact:true}).count()===0,'Project chat exposed another app');
 assert(await page.getByRole('button',{name:'Diktieren',exact:true}).count()===0,'An app session is offered dictation, which the server refuses');
 const followup=page.getByRole('textbox',{name:'Frage zum Projekt',exact:true});await followup.fill('Was folgt als Nächstes?');await followup.press('Enter');
 await page.getByRole('cell',{name:'Gartenangebot.pdf',exact:true}).waitFor();assert(latest.id===second,'Follow-up did not select next turn');
 assert(await page.getByText('Projektgespräch: Lumen Gartenplanung',{exact:true}).isVisible(),'Visible project context missing');
 const images=[];
 for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [320,1440]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow: '+theme+' '+width);
  const path='output/playwright/project-chat/desktop-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
 }
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');await page.getByText('Project conversation: Lumen Gartenplanung',{exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 await page.getByRole('button',{name:'Gesprächsübersicht',exact:true}).click();
 await page.getByRole('button',{name:/Welche Quellen sind vorhanden/}).click();
 await page.getByRole('cell',{name:'Gartenangebot.pdf',exact:true}).waitFor();
 assert(!blocked.length,'Escaped scoped APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
 assert(writes.filter(r=>r.path.endsWith('/questions')).length===1&&writes.filter(r=>r.path==='/api/tasks').length===1,'Duplicated submit');
 assert(writes.filter(r=>r.path.endsWith('/cancel')).length===1,'Cancellation must occur exactly once');
 return {passed:true,apiMocked:true,question:1,followup:1,cancellation:1,runningDraft:true,overlaySizes:sizes,reopened:true,sourcePicker:false,images,blocked,errors};
}
