async page => {
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const assert=(value,message)=>{if(!value)throw Error(message)};page.setDefaultTimeout(8000);await page.unrouteAll({behavior:'wait'});
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 const id='40000000-0000-4000-8000-000000000001',first='40000000-0000-4000-8000-000000000002',second='40000000-0000-4000-8000-000000000003';
 const project={id,title:'Gartenplanung',notes:'Angebote und nächste Schritte',revision:1,archived:false,role:'manager',updated:'2026-10-20T14:00:00Z'};
 const base={id:first,conversation_id:first,title:'Welche Quellen stehen zur Verfügung?',prompt:'Welche Quellen stehen zur Verfügung?',result:'Verfügbare Projektquelle: Gartenangebot.pdf',kind:'assistant',state:'completed',created:'2026-10-20T14:01:00Z',updated:'2026-10-20T14:01:00Z',revision:1,generation:1,can_write:true,attachments:[],project_context:{id,title:project.title,revision:2}};
 let latest=base,status=409,release,started,linked=false,change=null,held=[];const startedRequest=new Promise(resolve=>started=resolve),writes=[],reads=[],errors=[];
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname;let data=[];
  if(req.method()!=='GET')writes.push({path,body:req.postDataJSON()});else reads.push(path);
  // A change a run proposed: listed for its conversation and allowed once.
  if(path==='/api/tasks/'+latest.id+'/proposals')data=change?[{id:'change',task_id:latest.id,document_id:'note',operation:'remember',title:'Einkauf',body:'- Milch\n- Erde',before:{kind:'note',title:'Einkauf',body:'- Milch',revision:1},created:base.created,state:change,expired:false,applied_automatically:false}]:[];
  if(path==='/api/proposals/change/approve'){change='applied';data={};}
  if(path==='/api/acts')data=held;
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'project-chat@test.invalid',csrf:'fixture',admin:true},can_create:true};
  if(path==='/api/health')data={worker:true};
  if(path==='/api/speech/status')data={ready:true};
  if(path==='/api/voice/status')data={ready:false,resources:false};
  if(path==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(path==='/api/project-collections/'+id+'/question-sources')data={project,items:[],next_offset:null};
  if(path==='/api/project-collections/'+id+'/conversations')data={items:linked?[{kind:'conversation',resource_id:first,available:true,source:true,resource:latest}]:[],next_offset:null};
  if(path.endsWith('/file-updates'))data={files:[]};
  if(path.endsWith('/source-status'))data={changed:0,unavailable:0,added:0,outdated:false,sources:[]};
  if(path==='/api/conversations')data={items:linked?[latest]:[],next:null};
  if(path==='/api/conversations/'+first||path==='/api/tasks/'+latest.id)data=latest;
  if(path.endsWith('/history'))data=latest.id===second?[base,latest]:[base];
  if(path.endsWith('/sources'))data={items:[],unavailable:0};
  if(path==='/api/tasks'){
   if(req.method()==='POST'){
    const body=req.postDataJSON();assert(body.parent_id===first&&!body.attachments?.length&&!body.context_ids?.length&&!body.service_ids?.length,'Follow-up lost project parent or injected material');
    latest={...base,id:second,parent_id:first,prompt:body.prompt,title:base.title,result:'Die Folgefrage bleibt im Projekt.'};data=latest;
   }else data=linked?[latest]:[];
  }
  if(path==='/api/project-collections')data={items:[project],next_offset:null};
  if(path==='/api/project-collections/'+id)data={project,links:linked?[{kind:'conversation',resource_id:first,available:true,resource:latest}]:[],next_offset:null};
  if(path==='/api/project-collections/'+id+'/questions'){
   const body=req.postDataJSON();assert(body.project_chat===true&&body.sources.length===0,'Direct question did not bind project scope');
   if(status)return route.fulfill({status,json:{detail:status===409?'Projekt inzwischen geändert. Bitte neu laden.':'Projektquelle nicht freigegeben.'}});
   await new Promise(resolve=>{release=async()=>{linked=true;project.revision=2;await route.fulfill({json:{task:base,linked:true}});resolve();};started();});return;
  }
  await route.fulfill({json:data});
 });
 await page.setViewportSize({width:1440,height:960});await page.goto(origin+'/?app=projects&project='+id);
 const content=page.getByRole('article',{name:'Projektinhalt',exact:true}),question=content.getByRole('textbox',{name:'Frage zum Projekt',exact:true});
 await question.waitFor();assert(await content.getByRole('button',{name:'Senden',exact:true}).isDisabled(),'Empty question can be sent');
 await question.press('Enter');assert(!writes.length,'Empty Enter created task');
 assert(await content.getByRole('button',{name:'Diktieren',exact:true}).isVisible(),'The first project question has no dictation');
 const text='Welche Quellen stehen zur Verfügung?';await question.fill(text);await question.press('Shift+Enter');assert((await question.inputValue()).endsWith('\n'),'Shift+Enter did not keep newline');await question.fill(text);
 for(const failure of [409,403]){
  status=failure;await content.getByRole('button',{name:'Senden',exact:true}).click();
  await page.getByRole('alert').filter({hasText:failure===409?'Projekt inzwischen geändert':'Projektquelle nicht freigegeben'}).waitFor();
  assert(await question.inputValue()===text,'Failed send lost draft');assert(await page.locator('dialog[open]').count()===0,'Chat opened source management');
  if(failure===409){project.revision=2;await page.getByRole('alert').getByRole('button',{name:'Erneut laden',exact:true}).click();await question.waitFor();assert(await question.inputValue()===text,'Reload lost question draft');}
 }
 assert(writes[0].body.request_id===writes[1].body.request_id,'Identical retry changed request identity');
 const before=[];
 for(const theme of ['graphite','atelier'])for(const width of [390,1440]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:960});await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Composer overflows viewport');
  const path=`output/playwright/project-chat/composer-${theme}-${width}.png`;await page.screenshot({path,fullPage:true,animations:'disabled'});before.push(path);
  const contrast=await page.getByRole('alert').evaluate(node=>{const context=document.createElement('canvas').getContext('2d');const rgb=color=>{context.clearRect(0,0,1,1);context.fillStyle=color;context.fillRect(0,0,1,1);return [...context.getImageData(0,0,1,1).data].slice(0,3).map(c=>{c/=255;return c<=.04045?c/12.92:((c+.055)/1.055)**2.4})};const luminance=color=>rgb(color).reduce((sum,c,i)=>sum+c*[.2126,.7152,.0722][i],0);const style=getComputedStyle(node),a=luminance(style.color),b=luminance(style.backgroundColor);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05)});
  assert(contrast>=4.5,'Error text contrast below 4.5 in '+theme+': '+contrast);
 }
 status=0;await question.press('Enter');await startedRequest;
 assert(await question.isDisabled()&&await content.getByRole('button',{name:'Wird gesendet …',exact:true}).isDisabled(),'Loading state permits duplicate send');await release();
 await page.getByText('Projektgespräch: Gartenplanung',{exact:true}).waitFor();
 assert(await page.getByRole('button',{name:'Kontext anhängen',exact:true}).count()===0,'Bound chat offers global source picker');
 // docs/project-conversations.md: plain text dictation stays in a project conversation.
 await page.setViewportSize({width:390,height:960});
 await page.getByRole('button',{name:'Diktieren',exact:true}).click();
 const dictation=page.getByRole('region',{name:'Diktieren',exact:true});
 await dictation.getByRole('button',{name:'Diktat starten',exact:true}).waitFor();
 assert(await dictation.getByRole('button',{name:'Gespräch',exact:true}).count()===0,'Project dictation offers a spoken conversation');
 const box=await dictation.boundingBox();assert(box.x>=0&&box.x+box.width<=390,'Dictation panel leaves the narrow window: '+JSON.stringify(box));
 for(const theme of ['graphite','atelier'])for(const width of [390,1440]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:960});
  await page.screenshot({path:`output/playwright/project-chat/dictation-${theme}-${width}.png`,animations:'disabled'});
 }
 await dictation.getByRole('button',{name:'Schließen',exact:true}).click();
 const composer=content.getByRole('textbox',{name:'Frage zum Projekt',exact:true});await composer.fill('Erkläre mir die nächsten Schritte.');await composer.press('Enter');
 await page.locator('.conversation-transcript p').filter({hasText:/^Die Folgefrage bleibt im Projekt\.$/}).waitFor();assert(await page.getByText('Projektgespräch: Gartenplanung',{exact:true}).isVisible(),'Follow-up lost visible project binding');
 assert(!reads.includes('/api/search'),'Project conversation searched global account material');
 await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Projekte',exact:true}).click();
 await page.getByRole('button',{name:project.title,exact:true}).click();
 await page.getByRole('navigation',{name:'Projektansichten',exact:true}).getByRole('button',{name:'Gespräch',exact:true}).click();
 await page.getByRole('button',{name:/Welche Quellen stehen zur Verfügung/}).click();await page.getByText('Projektgespräch: Gartenplanung',{exact:true}).waitFor();
 assert(await page.locator('.conversation-transcript p').filter({hasText:/^Die Folgefrage bleibt im Projekt\.$/}).isVisible(),'Reopen did not select the current turn');
 await page.locator('.conversation-transcript p').filter({hasText:/^Verfügbare Projektquelle: Gartenangebot\.pdf$/}).waitFor({state:'attached'});
 const after=[];
 for(const theme of ['graphite','atelier'])for(const lang of ['de','en'])for(const width of [390,1440]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.getByLabel('Sprache / Language',{exact:true}).selectOption(lang);await page.setViewportSize({width,height:960});await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Conversation overflows viewport');
  const path=`output/playwright/project-chat/conversation-${theme}-${lang}-${width}.png`;await page.screenshot({path,fullPage:true,animations:'disabled'});after.push(path);
 }
 // Her change is decided here, in the project conversation; another of the project reads it and gets no card.
 await page.getByLabel('Sprache / Language',{exact:true}).selectOption('de');
 const open=async()=>{await page.goto(origin+'/?app=projects&project='+id);
  await page.getByRole('navigation',{name:'Projektansichten',exact:true}).getByRole('button',{name:'Gespräch',exact:true}).click();
  await page.getByRole('button',{name:/Welche Quellen stehen zur Verfügung/}).click();await page.getByText('Projektgespräch: Gartenplanung',{exact:true}).waitFor();};
 const yes=page.getByRole('button',{name:'Einmal erlauben',exact:true}),cards=[];
 for(const width of [1440,390]){
  change='pending';latest={...latest,actor_id:'fixture'};await page.setViewportSize({width,height:960});await open();
  await yes.waitFor();assert(await yes.count()===1,'Her card does not stand once');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'The card overflows the viewport');
  await yes.scrollIntoViewIfNeeded();if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/karte-projekt-${width}.png`});
  await yes.click();await page.getByText('Übernommen',{exact:true}).waitFor();
  assert(await yes.count()===0&&await page.getByRole('button',{name:'Änderung zurücknehmen',exact:true}).count()===1,'Not what came of it with its way back');
 }
 // The card of a finished run in the project's chat: on a phone nothing of it is cut off and there is one field to scroll.
 change=null;latest={...latest,actor_id:'fixture'};
 held=[1,2,3].map(n=>({id:'50000000-0000-4000-8000-00000000000'+n,task_id:latest.id,state:'proposed',can_decide:true,title:'Notiz '+n,why:[],error:'',names:{},step:{kind:'note',title:'Notiz '+n,body:'Eine Zeile der Notiz\n'.repeat(8)}}));
 await page.setViewportSize({width:390,height:844});await open();
 const card=page.locator('.approval-card');await card.waitFor();await page.waitForTimeout(500);
 const fields=await card.locator('li').nth(2).evaluate(el=>{const found=[];for(let at=el;at;at=at.parentElement){const flow=getComputedStyle(at).overflowY;if(flow!=='visible'&&at.scrollHeight>at.clientHeight+1&&at!==document.documentElement&&at!==document.body)found.push(flow+':'+(at.className||at.tagName));}return found;});
 assert(fields.length<=1&&!fields.some(field=>/^(hidden|clip):/.test(field)),'The card of the project chat stands in one scroll field, uncut: '+fields.join(' | '));
 for(const name of ['Erlauben','Nicht jetzt']){
  const button=card.getByRole('button',{name,exact:true});await button.scrollIntoViewIfNeeded();
  assert(await button.evaluate(el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}),name+' is not reached in the project chat');
 }
 if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/karte-projekt-fertig-390.png`});
 held=[];
 change='pending';latest={...latest,actor_id:'someone-else'};await open();reads.length=0;await page.waitForTimeout(1500);
 assert(await yes.count()===0&&!reads.some(path=>path.endsWith('/proposals')),'Another of the project is asked to decide');
 assert(writes.filter(w=>w.path.endsWith('/questions')).length===3,'Duplicate project submission');assert(!errors.length,errors.join('\n'));
 return {passed:true,composer_images:before,conversation_images:after,question_requests:3,followups:1,reopened:true,global_search:false,source_picker:false};
}
