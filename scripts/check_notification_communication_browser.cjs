// Only synthetic loopback messages; never sends a conversation or approves a service.
const {execFileSync}=require('node:child_process');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI,origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli||!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('Loopback fixture required');
const code=String.raw`async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m)},errors=[],writes=[];
 page.on('pageerror',e=>errors.push(e.message));
 const now=new Date().toISOString();
 const messages=[['result','Deine Recherche ist fertig','Drei Ergebnisse sind für dein Projekt wichtig.'],
 ['question','Welches Dokument meinst du?','Es gibt zwei Fassungen. Wähle im Gespräch die passende aus.'],
 ['decision','Eine Änderung wartet auf deine Freigabe','Prüfe zuerst, was der verbundene Dienst ändern soll.'],
 ['suggestion','Eine Frist rückt näher','Beim Vertrag endet die Kündigungsfrist in vier Wochen.'],
 ['problem','Die Sicherung braucht deine Aufmerksamkeit','Deine Originaldateien sind vorhanden. Die Verbindung zum Ziel wurde unterbrochen.']]
 .map(([kind,title,body],i)=>({id:i+1,kind,title,body,created:now,updated:now,read:false,resolved:false,archived:false,snoozed_until:null,state_revision:1,task_id:null,origin:kind==='decision'?{kind:'service_call',id:'00000000-0000-0000-0000-000000000002'}:{},attention:['question','decision','problem'].includes(kind),proactive:kind==='suggestion'}));
 let fail=true;
 await page.route('**/api/**',async route=>{
  const r=route.request(),u=new URL(r.url()),p=u.pathname,m=r.method();let data=[];
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')data={can_create:true,user:{id:'qa',name:'Lumen QA',email:'qa@test.invalid',admin:false,csrf:'qa'}};
  if(p==='/api/conversations')data={items:[],next:null};
  if(p==='/api/provider')data={configured:false};
  if(p==='/api/security')data={totp:false};
  if(p==='/api/health')data={worker:true};
  if(p==='/api/notifications'||p==='/api/notifications/feed')data={items:messages,next:null,unread:messages.filter(n=>!n.read&&!n.resolved).length};
  if(/^\/api\/notifications\/\d+$/.test(p)&&m==='POST'){
   const n=messages.find(n=>n.id===Number(p.split('/').at(-1))),b=r.postDataJSON();
   if(b.resolved&&fail){fail=false;return route.fulfill({status:503,json:{detail:'Synthetic failure'}});}
   assert(n.state_revision===b.revision,'Stale state overwrote another device');
   Object.assign(n,b,{state_revision:n.state_revision+1});data=n;writes.push(p);
  }
  if(p.endsWith('/decision')){
   const n=messages[2];
   if(m==='POST'){const b=r.postDataJSON();assert(b.choice==='approve','Wrong decision');Object.assign(n,{resolved:true,read:true,state_revision:n.state_revision+1});data={state:'completed',notification:n};writes.push(p);}
   else data={revision:n.state_revision,call:{id:'qa',title:'Testdienst',origin:'https://service.test',state:'pending',method:'PATCH',path:'/api/item/1',body:{title:'Freigegeben'},expires:now,can_approve:true,unlocked:true,current:true}};
  }
  if(p.endsWith('/context'))data={prompt:'Besprich mit mir diese ausgewählte Lumen-Mitteilung:\nDeine Recherche ist fertig\nDrei Ergebnisse sind für dein Projekt wichtig.',parent_id:null,origin:{}};
  assert(!(p==='/api/tasks'&&m==='POST'),'Draft was sent without user action');
  return route.fulfill({json:data});
 });
 await page.goto('ORIGIN/?app=notifications');
 await page.getByRole('heading',{name:'Deine Recherche ist fertig',exact:true}).waitFor();
 assert(await page.locator('.notification-card').count()===5,'Missing intent');
 await page.getByRole('button',{name:'Braucht dich',exact:true}).click();
 assert(await page.locator('.notification-card').count()===3,'Attention classification');
 for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [390,1440]){
  await page.setViewportSize({width,height:1080});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow');
  await page.locator('.notification-filters').evaluate(el=>Promise.all(el.getAnimations({subtree:true}).map(a=>a.finished.catch(()=>{}))));
  await page.screenshot({path:'ARTIFACT/notifications-'+theme+'-'+width+'.png'});
 }
 const decision=page.locator('.notification-card').filter({has:page.getByRole('heading',{name:'Eine Änderung wartet auf deine Freigabe',exact:true})});
 const count=writes.length;await decision.getByRole('button',{name:'Anfrage prüfen',exact:true}).click();
 await page.getByRole('dialog').waitFor();await page.getByRole('heading',{name:'Testdienst',exact:true}).waitFor();assert(writes.length===count,'Preview executed an action');
 await page.screenshot({path:'ARTIFACT/notification-decision-1440.png'});
 await page.getByRole('button',{name:'Zurück',exact:true}).click();assert(writes.length===count,'Cancel executed an action');
 await decision.getByRole('button',{name:'Anfrage prüfen',exact:true}).click();
 await page.getByRole('button',{name:'Genau diese Anfrage ausführen',exact:true}).click();
 await page.getByRole('dialog').waitFor({state:'hidden'});assert(writes.filter(p=>p.endsWith('/decision')).length===1,'Decision repeated');
 const question=page.locator('.notification-card').filter({has:page.getByRole('heading',{name:'Welches Dokument meinst du?',exact:true})});
 await question.getByRole('button',{name:'Antworten',exact:true}).click();await question.getByLabel('Deine Antwort',{exact:true}).fill('Bitte die finale Fassung.');
 assert(!writes.some(p=>p.endsWith('/reply')),'Typing submitted a reply');
 await page.screenshot({path:'ARTIFACT/notification-question-1440.png'});await question.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await page.getByRole('button',{name:'Offen',exact:true}).click();
 const card=page.locator('.notification-card').filter({has:page.getByRole('heading',{name:'Deine Recherche ist fertig',exact:true})});
 await card.getByRole('button',{name:'Gelesen',exact:true}).click();assert(!messages[0].resolved,'Reading completed the incident');
 await card.getByRole('button',{name:'Erledigen',exact:true}).click();
 await page.getByRole('alert').getByText('Synthetic failure').waitFor();assert(!messages[0].resolved,'Failed request completed the incident');
 await card.getByRole('button',{name:'Erledigen',exact:true}).click();
 await page.getByRole('button',{name:'Erledigt',exact:true}).click();await card.waitFor();
 await card.getByRole('button',{name:'Wieder öffnen',exact:true}).click();
 await page.getByRole('button',{name:'Offen',exact:true}).click();
 await card.getByRole('button',{name:'Mit Lumen besprechen',exact:true}).click();
 await page.locator('.conversation-composer textarea').waitFor();
 assert((await page.locator('.conversation-composer textarea').inputValue()).includes('Deine Recherche ist fertig'),'Selected context lost');
 assert(!messages[0].resolved,'Opening a draft completed the incident');
 assert(errors.length===0,errors.join(';'));
 return {passed:true,intents:5,themes:4,widths:[390,1440],readingIsNotCompletion:true,retry:true,discussionDraft:true,noImplicitSend:true,errors,writes:writes.length};
}`.replaceAll('ORIGIN',origin).replaceAll('ARTIFACT',process.env.LUMEN_BROWSER_TEST_OUTPUT||'output/playwright');
process.stdout.write(execFileSync('/bin/bash',[cli,'--session','lumen-notification-communication','run-code',code],{encoding:'utf8',maxBuffer:2*1024*1024}));
