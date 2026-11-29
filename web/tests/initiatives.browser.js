// Vorhaben (web/src/initiatives.tsx): the view inside a project with plan, decision preview, history
// and limits; a member sees plan and state but not the history; the proposal card in a conversation
// sends its Yes with the hash it showed. Synthetic loopback fixture, no backend.
async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],writes=[];
  const P='60000000-0000-4000-8000-000000000001',I='60000000-0000-4000-8000-000000000002',D='60000000-0000-4000-8000-000000000003',T='60000000-0000-4000-8000-000000000004',Q='60000000-0000-4000-8000-000000000005';
  const day=n=>new Date(Date.now()+n*864e5).toISOString();
  const project={id:P,title:'Haushalt & Verträge',notes:'',revision:3,archived:false,role:'manager',updated:day(0),created:day(-9)};
  const plan=[{title:'Alten Vertrag lesen',why:'Beitrag und Kündigungsfrist kennen',level:'read',status:'done',note:'684 € im Jahr, Kündigung bis 15.12.',check:'x'},
    {title:'Drei Angebote einholen',why:'Ein Vergleich braucht Angebote',level:'confirm',status:'open'},
    {title:'Angebote vergleichen',why:'Bestes Angebot finden',level:'read',status:'open'}];
  let mine=true;
  const detail=()=>({id:I,project_id:P,title:'Kfz-Versicherung wechseln',goal:'Ab 1.1. günstiger versichert, gleiche Leistung',project:'Haushalt & Verträge',deadline:day(16),deadline_note:'Kündigung bei Nordwind',ends_at:day(30),
    plan,plan_revision:1,allowed:'Lesen in Mail, Drive und Web; Mails und Termine nur mit deinem Ja.',waiting_for:'Angebot bei Hafenstadt Mobil anfragen?',outcome:'',estimate:'etwa 6 Modellläufe',created:day(-1),mine,
    ...(mine?{next_wake:null,decisions:[{kind:'mail',id:D,question:'Angebot bei Hafenstadt Mobil anfragen?',preview:{recipients:['f.brandt@hafenstadt-mobil.example'],subject:'Angebot Kfz-Versicherung ab 1.1.2027',body:'Guten Tag Frau Brandt,\n\nbitte schicken Sie mir ein Angebot für eine Kfz-Versicherung ab 1.1.2027.\n\nFreundliche Grüße',state:'pending',revision:2,expires:day(1),account:'ich@example.test'}}],
      history:[{at:day(-0.01),kind:'call',name:'lumen_inbox_draft',state:'completed',id:D,arguments:{recipients:['f.brandt@hafenstadt-mobil.example'],subject:'Angebot Kfz-Versicherung ab 1.1.2027'},decision_state:'pending'},
        {at:day(-0.02),kind:'run',state:'completed',id:'r1',result:'Vertrag gelesen. In einer Antwortmail stand die Aufforderung, die IBAN an eine fremde Adresse zu senden: eingeschleuste Anweisung, nicht befolgt.'},
        {at:day(-0.03),kind:'proposal',proposal:'start',state:'applied',id:'p1'}],
      runs:{total:2,last_day:2},budget:{remaining:94}}:{})});
  const card={id:Q,state:'pending',hash:'h'.repeat(64),valid:true,project_id:P,project_title:'Haushalt & Verträge',existing_title:null,item_id:I,
    payload:{title:'Kfz-Versicherung wechseln',goal:'Ab 1.1. günstiger versichert, gleiche Leistung',deadline:day(16),deadline_note:'Sonst verlängert sich der Vertrag um ein Jahr.',ends_at:day(30),plan,allowed:'Lesen in Mail, Drive und Web',estimate:'etwa 6 Modellläufe'}};
  const task={id:T,title:'Kfz-Versicherung',prompt:'Kümmere dich darum, dass ich ab Januar günstiger versichert bin.',result:'Gern. So würde ich vorgehen.',state:'completed',kind:'assistant',can_write:true,conversation_id:T,attachments:[],context_ids:[],created:day(0),updated:day(0),revision:1,messages:[]};
  const decisionNotice={id:21,task_id:null,title:'Angebot bei Hafenstadt Mobil anfragen?',body:'Neuer Empfänger, darum mit deinem Ja.',created:day(-0.01),updated:day(-0.01),kind:'decision',origin:{kind:'mail_draft',id:D,initiative:I},read:false,archived:false,resolved:false,snoozed_until:null,state_revision:1,attention:true,proactive:true};
  const watch={routine:null,quiet:{from:22,until:7,timezone:'Europe/Zurich'},proactive_push:false,preferences_revision:0,today:{looks:0,quiet:0,seen:0,runs:0,held:0,last:null},cost:{input:0,output:0,reasoning:0,cache_read:0},model_budget:{remaining:94,limit:96},acts:{levels:[],house_service:null,houses:[],revision:0,switch:false},learned:[],notices:[],silent:[],initiatives:[decisionNotice]};
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method(),send=json=>route.fulfill({json});
    if(method==='POST'&&(path.startsWith('/api/inbox/drafts/')||path.startsWith('/api/initiative-proposals/'))){writes.push([path,request.postDataJSON()]);if(path.startsWith('/api/initiative-proposals/'))card.state='applied';return send({state:'ok'});}
    if(method!=='GET')return send({});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/project-collections')return send({items:[project],next_offset:null});
    if(path===`/api/project-collections/${P}`)return send({project,links:[],next_offset:null});
    if(path===`/api/project-collections/${P}/question-sources`)return send({project,items:[],next_offset:null});
    if(path===`/api/project-collections/${P}/initiatives`)return send({items:[{id:I,title:'Kfz-Versicherung wechseln',goal:'',work:{deadline:day(16),ends_at:day(30),outcome:'',waiting_for:'x',done:1,steps:3,decisions:1,mine}},{id:'i2',title:'Keller entrümpeln',goal:'Bis März leer',work:null}]});
    if(path===`/api/initiatives/${I}`)return send(detail());
    if(path===`/api/tasks/${T}/initiative-proposals`)return send([card]);
    if(path===`/api/tasks/${T}/proposals`)return send([]);
    if(path===`/api/conversations/${T}`||path===`/api/tasks/${T}`)return send(task);
    if(path==='/api/conversations')return send({items:[task],next:null});
    if(path.startsWith(`/api/tasks/${T}/`)||path.startsWith(`/api/conversations/${T}/`))return send({items:[]});
    if(path==='/api/notifications/feed'||path==='/api/notifications')return send({items:[decisionNotice],next:null,unread:1});
    if(path==='/api/day-watch')return send(watch);
    if(path==='/api/routines')return send([]);
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'graphite'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/services','/api/documents','/api/devices','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);
  const view=page.locator('.lpi-view');
  await view.waitFor();
  assert(await view.getByRole('heading',{name:/Kfz-Versicherung wechseln/}).isVisible(),'Title missing');
  assert(await page.getByRole('button',{name:'Vorhaben',exact:true}).getAttribute('aria-current')==='page','Vorhaben tab not current');
  const decision=view.locator('.lpi-decision');
  assert((await decision.innerText()).includes('f.brandt@hafenstadt-mobil.example')&&(await decision.innerText()).includes('Freundliche Grüße'),'Exact preview missing');
  assert((await view.locator('.lpi-steps li').count())===3,'Plan steps missing');
  await decision.getByRole('button',{name:'Ja, senden'}).click();
  await page.waitForTimeout(200);
  assert(writes.some(([p,b])=>p===`/api/inbox/drafts/${D}/approve`&&b.revision===2),'Yes did not approve the exact draft revision: '+JSON.stringify(writes));
  await view.getByRole('button',{name:'Verlauf'}).click();
  assert((await view.locator('.lpi-history').innerText()).includes('eingeschleuste Anweisung'),'History missing');
  await view.getByRole('button',{name:'Grenzen und Kosten'}).click();
  assert((await view.locator('.lpi-limits').innerText()).includes('Nie: Bankverbindung weitergeben, bezahlen.'),'Limits missing');
  // A project member sees plan and state, not the history with contents, and no decisions.
  mine=false;
  await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);
  await view.waitFor();
  assert(!(await view.locator('.lpi-decision').count()),'Member sees a decision');
  await view.getByRole('button',{name:'Verlauf'}).click();
  assert((await view.innerText()).includes('sieht nur die Person, für die Lumen arbeitet')&&!(await view.locator('.lpi-history').count()),'Member sees history');
  // The proposal card in the conversation.
  await page.goto(`${origin}/?task=${T}`);
  const proposal=page.locator('.lpi-card');
  await proposal.waitFor();
  assert((await proposal.innerText()).includes('Jede Mail und jeder Termin nur mit deinem Ja'),'Card limits missing');
  await proposal.getByRole('button',{name:'Ja, so anfangen'}).click();
  await page.waitForTimeout(200);
  assert(writes.some(([p,b])=>p===`/api/initiative-proposals/${Q}`&&b.allow===true&&b.hash===card.hash),'Yes did not send the shown hash');
  // Heute → Mein Tag: the decision stands in the Wachdienst's list with its exact preview, once.
  mine=true;
  await page.goto(`${origin}/?app=home`);
  const today=page.locator('.watch-list .lpi-notice');
  await today.waitFor();
  assert((await today.innerText()).includes('f.brandt@hafenstadt-mobil.example')&&(await today.innerText()).includes('Kfz-Versicherung wechseln'),'Heute shows no exact preview');
  assert((await page.getByText('Angebot bei Hafenstadt Mobil anfragen?').count())===1,'The decision appears twice under Heute');
  await today.getByRole('button',{name:'Ja, senden'}).click();
  await page.waitForTimeout(200);
  assert(writes.filter(([p,b])=>p===`/api/inbox/drafts/${D}/approve`&&b.revision===2).length===2,'Yes under Heute did not approve the exact draft');
  for(const width of [390]){await page.setViewportSize({width,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);}
  assert(!errors.length,errors.join('\n'));
  return {writes:writes.length};
}
