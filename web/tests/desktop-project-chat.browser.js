async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m);};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 const origin=new URL(page.url()).origin;if(origin!=='http://127.0.0.1:18918')throw Error('Private project fixture required');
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
  if(path==='/api/project-collections/'+id)return send({project,links:latest?[{kind:'conversation',resource_id:first,available:true,resource:latest}]:[],next_offset:null});
  if(path==='/api/project-collections/'+id+'/questions'){
   const body=req.postDataJSON();assert(body.project_chat&&body.sources.length===0&&body.revision===project.revision,'Lost project boundary');
   latest=base;project={...project,revision:2};return send({task:base});
  }
  if(path==='/api/tasks'&&method==='POST'){
   const body=req.postDataJSON();assert(body.parent_id===first&&!body.attachments&&!body.context_ids&&!body.service_ids,'Expanded project follow-up context');
   latest={...base,id:second,parent_id:first,prompt:body.prompt,state:'completed',revision:2,result:'Die Planung bleibt im Projekt.\n\n| Quelle | Status |\n| --- | --- |\n| Gartenangebot.pdf | Gelesen |'};return send(latest);
  }
  if(path==='/api/conversations/'+first)return send(latest);
  if(path==='/api/tasks/'+latest?.id){latest={...latest,state:'completed',revision:2,result:latest.id===first?'Gartenangebot.pdf gehört zu diesem Projekt.':latest.result};return send(latest);}
  if(path.endsWith('/tools'))return send([{id:'tool',name:'lumen_project_read',state:'completed',error:null}]);
  if(path.endsWith('/history'))return send([{...base,state:'completed',result:'Gartenangebot.pdf gehört zu diesem Projekt.'},latest]);
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Nicht für diese App-Sitzung freigegeben.'}});
 });
 await page.goto(origin+'/tests/desktop-projects.html?app=projects&presentation=desktop');
 await page.getByRole('button',{name:project.title,exact:true}).click();
 const question=page.getByRole('textbox',{name:'Frage zum Projekt',exact:true});await question.fill(base.prompt);await question.press('Shift+Enter');assert((await question.inputValue()).endsWith('\n'),'Shift+Enter lost newline');await question.fill(base.prompt);
 await question.press('Enter');
 await page.getByText('Gartenangebot.pdf gehört zu diesem Projekt.',{exact:true}).waitFor();
 assert(await page.getByRole('dialog').count()===0,'Project question opened source picker');
 assert(await page.getByRole('button',{name:'Neues Gespräch',exact:true}).count()===0,'Project chat exposed generic task creation');
 assert(await page.getByRole('button',{name:'Als Werkzeug speichern',exact:true}).count()===0,'Project chat exposed another app');
 const followup=page.getByRole('textbox',{name:'Frage zum Projekt',exact:true});await followup.fill('Was folgt als Nächstes?');await followup.press('Enter');
 await page.getByRole('cell',{name:'Gartenangebot.pdf',exact:true}).waitFor();assert(latest.id===second,'Follow-up did not select next turn');
 assert(await page.getByText('Projektgespräch: Lumen Gartenplanung',{exact:true}).isVisible(),'Visible project context missing');
 const images=[];
 for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [320,1440]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow: '+theme+' '+width);
  const path='/mnt/data/home/user/Lumen-Development/projects-server-cutover-20261021/evidence/images/chat-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
 }
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');assert(await page.getByText('Project conversation: Lumen Gartenplanung',{exact:true}).isVisible(),'English context missing');
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 await page.getByRole('button',{name:'Zurück zum Projektjournal',exact:true}).click();
 await page.getByRole('button',{name:/Welche Quellen sind vorhanden/}).click();
 await page.getByRole('cell',{name:'Gartenangebot.pdf',exact:true}).waitFor();
 assert(!blocked.length,'Escaped scoped APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
 assert(writes.filter(r=>r.path.endsWith('/questions')).length===1&&writes.filter(r=>r.path==='/api/tasks').length===1,'Duplicated submit');
 return {passed:true,apiMocked:true,question:1,followup:1,reopened:true,sourcePicker:false,images,blocked,errors};
}
