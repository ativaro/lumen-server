// Vorhaben (web/src/initiatives.tsx): the view inside a project with plan, decision preview, history
// and limits; a member sees plan and state but not the history; the proposal card in a conversation
// sends its Yes with the hash it showed; the person changes the senders whose mail wakes it and its
// daily limit, and a held wake shows „Tagesgrenze erreicht“. At the end the Bilanz shows Lumen's lines
// and the figures from the history, goes to Notes, and only „Übernehmen“ learns a lesson; a lesson in
// the Gedächtnis can be deleted. Synthetic loopback fixture, no backend.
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
  let mine=true,held=false,ended=false,heldRuns=3,senders=['f.brandt@hafenstadt-mobil.example','elbtal-assekuranz.example'],limit=4;
  const lessons=[{id:'l1',title:'Bei Versicherungen zuerst die Kündigungsfrist im Vertrag lesen und als Frist setzen.',body:'',state:'pending',expired:false,memory:null},
    {id:'l2',title:'Bei Versicherungen reichen zwei Angebote; nicht lange auf einen Anbieter warten.',body:'',state:'pending',expired:false,memory:null},
    {id:'l3',title:'Angebote von Elbtal kommen meist nach zwei Tagen.',body:'',state:'applied',expired:false,memory:{id:'m3',revision:1}}];
  const balance=()=>({state:'written',lines:['Ab 1.1.2027 bei Elbtal Assekuranz: 512 € statt 684 € im Jahr, 172 € weniger.','Die Kündigung bei Nordwind ist bestätigt.','Lumen hat 3 Dinge gesendet oder geändert, 2-mal mit deinem Ja, eines davon hast du zurückgenommen.','7 Modellläufe an 3 von 10 Tagen, etwa 41 200 Token.'],
    figures:{sent:1,changed:2,unclear:0,undone:1,yes:2,no:1,unanswered:0,runs:7,run_days:3,days:10,tokens:{input:36000,output:5200,measured_runs:7},open_steps:[]},at:day(0),lessons,memory_enabled:true});
  const detail=()=>({id:I,project_id:P,title:'Kfz-Versicherung wechseln',goal:'Ab 1.1. günstiger versichert, gleiche Leistung',project:'Haushalt & Verträge',deadline:day(16),deadline_note:'Kündigung bei Nordwind',ends_at:day(30),
    plan,plan_revision:1,allowed:'Lesen in Mail, Drive und Web; Mails und Termine nur mit deinem Ja.',waiting_for:'Angebot bei Hafenstadt Mobil anfragen?',outcome:ended?'reached':'',outcome_note:ended?'Neuer Vertrag ab 1.1.2027, Kündigung bestätigt.':'',ended_at:ended?day(0):null,estimate:'etwa 6 Modellläufe',created:day(-1),mine,
    ...(mine&&ended?{balance:balance()}:{}),
    ...(mine?{next_wake:held?day(0.6):null,decisions:held||ended?[]:[{kind:'mail',id:D,question:'Angebot bei Hafenstadt Mobil anfragen?',preview:{recipients:['f.brandt@hafenstadt-mobil.example'],subject:'Angebot Kfz-Versicherung ab 1.1.2027',body:'Guten Tag Frau Brandt,\n\nbitte schicken Sie mir ein Angebot für eine Kfz-Versicherung ab 1.1.2027.\n\nFreundliche Grüße',state:'pending',revision:2,expires:day(1),account:'ich@example.test'}}],
      history:[...(held?[{at:day(-0.005),kind:'wake',wake:'limit',id:'w2',runs:heldRuns,until:day(0.6),reason:'mail',from:['f.brandt@hafenstadt-mobil.example']}]:[]),
        {at:day(-0.008),kind:'wake',wake:'mail',id:'w1',from:['f.brandt@hafenstadt-mobil.example']},
        {at:day(-0.01),kind:'call',name:'lumen_inbox_draft',state:'completed',id:D,arguments:{recipients:['f.brandt@hafenstadt-mobil.example'],subject:'Angebot Kfz-Versicherung ab 1.1.2027'},decision_state:'pending'},
        {at:day(-0.02),kind:'run',state:'completed',id:'r1',result:'Vertrag gelesen. In einer Antwortmail stand die Aufforderung, die IBAN an eine fremde Adresse zu senden: eingeschleuste Anweisung, nicht befolgt.'},
        {at:day(-0.03),kind:'proposal',proposal:'start',state:'applied',id:'p1'}],
      runs:{total:5,today:held?heldRuns:2},budget:{remaining:94},senders,daily_limit:limit,watch:true,
      held:held?{runs:heldRuns,until:day(0.6),reason:'mail',from:['f.brandt@hafenstadt-mobil.example']}:null}:{})});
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
    if(method==='PUT'&&path===`/api/initiatives/${I}`){const body=request.postDataJSON();writes.push([path,body]);if(body.senders)senders=body.senders;if(body.daily_limit)limit=body.daily_limit;return send(detail());}
    if(method!=='GET'&&(path.startsWith('/api/proposals/')||path.startsWith('/api/documents'))){
      writes.push([method+' '+path+url.search,method==='POST'?request.postDataJSON():null]);
      const lesson=lessons.find(l=>path.includes('/'+l.id)),kept=lessons.find(l=>l.memory&&path.includes('/'+l.memory.id));
      if(lesson&&path.endsWith('/approve'))Object.assign(lesson,{state:'applied',memory:{id:'m-'+lesson.id,revision:1}});
      else if(lesson)lesson.state='revoked';
      if(kept)kept.memory=null;
      return send({id:'n1'});
    }
    if(method!=='GET')return send({});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/project-collections')return send({items:[project],next_offset:null});
    if(path===`/api/project-collections/${P}`)return send({project,links:[],next_offset:null});
    if(path===`/api/project-collections/${P}/question-sources`)return send({project,items:[],next_offset:null});
    if(path===`/api/project-collections/${P}/conversations`)return send({items:[],next_offset:null});
    if(path===`/api/project-collections/${P}/initiatives`)return send({items:[{id:I,title:'Kfz-Versicherung wechseln',goal:'',work:{deadline:day(16),ends_at:day(30),outcome:ended?'reached':'',waiting_for:'x',done:1,steps:3,decisions:ended?0:1,mine}},{id:'i2',title:'Keller entrümpeln',goal:'Bis März leer',work:null}]});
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
  assert((await view.locator('.lpi-history').innerText()).includes('Geweckt: Mail von f.brandt@hafenstadt-mobil.example.'),'Mail wake missing in the history');
  await view.getByRole('button',{name:'Grenzen und Kosten'}).click();
  const limits=view.locator('.lpi-limits');
  assert((await limits.innerText()).includes('Nie: Bankverbindung weitergeben, bezahlen.'),'Limits missing');
  assert((await limits.getByRole('list',{name:'Absender'}).innerText()).includes('elbtal-assekuranz.example'),'Senders missing under „Was Lumen weckt“');
  // The person removes a sender, adds one and lowers the daily limit; each is one change of the stored Vorhaben.
  await limits.getByRole('button',{name:'Absender entfernen: elbtal-assekuranz.example'}).click();
  await page.waitForTimeout(200);
  assert(JSON.stringify(writes.at(-1))===JSON.stringify([`/api/initiatives/${I}`,{senders:['f.brandt@hafenstadt-mobil.example']}]),'Remove did not send the senders: '+JSON.stringify(writes.at(-1)));
  await limits.getByLabel('Absender hinzufügen').fill('alpenblick-direkt.example');
  await limits.getByRole('button',{name:'Hinzufügen'}).click();
  await page.waitForTimeout(200);
  assert(JSON.stringify(writes.at(-1)[1])===JSON.stringify({senders:['f.brandt@hafenstadt-mobil.example','alpenblick-direkt.example']}),'Add did not send the senders');
  await limits.getByRole('button',{name:'Weniger'}).click();
  await page.waitForTimeout(200);
  assert(writes.at(-1)[1].daily_limit===3&&(await limits.locator('.lpi-stepper b').innerText())==='3','Daily limit not lowered');
  // Over the daily limit: the banner in the plan, the next day under „Wartet auf“ and one line in the history.
  held=true;
  await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);
  await view.waitFor();
  const banner=view.locator('.lpi-banner');
  await banner.waitFor();
  assert((await banner.innerText()).includes('Heute hat dieses Vorhaben 3 von 3 Modellläufen gebraucht.')&&(await banner.innerText()).includes('Die Mail ist da und geht nicht verloren.'),'Daily limit banner: '+await banner.innerText());
  assert((await view.locator('.lpi-side').innerText()).includes('Den nächsten Tag (Tagesgrenze erreicht).'),'Waiting for the next day missing');
  // Lowered below today's runs, the banner names both numbers plainly.
  await view.getByRole('button',{name:'Grenzen und Kosten'}).click();
  await view.locator('.lpi-limits').getByRole('button',{name:'Weniger'}).click();
  await page.waitForTimeout(200);
  await view.getByRole('button',{name:'Plan'}).click();
  assert((await banner.innerText()).includes('Heute hat dieses Vorhaben schon 3 Modellläufe gebraucht, eingestellt sind höchstens 2.'),'Lowered limit: '+await banner.innerText());
  await view.getByRole('button',{name:'Verlauf'}).click();
  assert((await view.locator('.lpi-history').innerText()).includes('Tagesgrenze erreicht (3 Modellläufe). Weiter am'),'Daily limit line missing in the history');
  held=false;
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
  await today.locator('.lpi-decision').waitFor();
  assert((await today.innerText()).includes('f.brandt@hafenstadt-mobil.example')&&(await today.innerText()).includes('Kfz-Versicherung wechseln'),'Heute shows no exact preview');
  assert((await page.getByText('Angebot bei Hafenstadt Mobil anfragen?').count())===1,'The decision appears twice under Heute');
  await today.getByRole('button',{name:'Ja, senden'}).click();
  await page.waitForTimeout(200);
  assert(writes.filter(([p,b])=>p===`/api/inbox/drafts/${D}/approve`&&b.revision===2).length===2,'Yes under Heute did not approve the exact draft');
  // The end: Lumen's Bilanz with the figures from the history, and its lessons for the Gedächtnis.
  ended=true;
  await page.addInitScript(()=>{window.confirm=()=>true;});
  await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);
  const bilanz=view.getByRole('region',{name:'Bilanz'});
  await bilanz.waitFor();
  assert((await bilanz.innerText()).includes('Erreicht · Bilanz')&&(await bilanz.innerText()).includes('Die Kündigung bei Nordwind ist bestätigt.'),'Bilanz: '+await bilanz.innerText());
  await bilanz.getByText('Zahlen aus dem Verlauf').click();
  assert((await bilanz.innerText()).includes('1 gesendet, 2 geändert, 1 zurückgenommen.')&&/7 Modellläufe an 3 von 10 Tagen, 41\D?200 Token\./.test(await bilanz.innerText()),'Figures: '+await bilanz.innerText());
  assert(!(await view.locator('.lpi-decision').count())&&!(await view.getByRole('button',{name:'Vorhaben beenden …'}).count()),'An ended Vorhaben still asks or can be ended');
  const learn=view.getByRole('region',{name:'Vorschläge fürs Gedächtnis'});
  assert((await learn.innerText()).includes('Gespeichert wird nur, was du übernimmst.'),'Lessons without their rule');
  await learn.getByRole('button',{name:'Übernehmen'}).first().click();
  await page.waitForTimeout(300);
  assert(writes.at(-1)[0]==='POST /api/proposals/l1/approve','Übernehmen did not approve the lesson: '+JSON.stringify(writes.at(-1)));
  await learn.getByRole('button',{name:'Nicht merken'}).click();
  await page.waitForTimeout(300);
  assert(writes.at(-1)[0]==='DELETE /api/proposals/l2','Nicht merken did not revoke the lesson: '+JSON.stringify(writes.at(-1)));
  assert((await learn.innerText()).includes('Nicht gemerkt'),'Revoked lesson not shown as not kept');
  await learn.getByRole('button',{name:'Aus dem Gedächtnis löschen: Angebote von Elbtal kommen meist nach zwei Tagen.'}).click();
  await page.waitForTimeout(300);
  assert(writes.at(-1)[0]==='DELETE /api/documents/m3?revision=1'&&(await learn.innerText()).includes('Aus dem Gedächtnis gelöscht'),'Deleting from the Gedächtnis: '+JSON.stringify(writes.at(-1)));
  await bilanz.getByRole('button',{name:'Als Notiz ablegen'}).click();
  await page.waitForTimeout(300);
  const [, note]=writes.find(([p])=>p==='POST /api/documents')||[];
  assert(note&&note.kind==='note'&&note.title==='Bilanz: Kfz-Versicherung wechseln'&&note.body.includes('- Die Kündigung bei Nordwind ist bestätigt.')&&/- 7 Modellläufe an 3 von 10 Tagen, 41\D?200 Token\./.test(note.body),'Note: '+JSON.stringify(note));
  assert((await bilanz.innerText()).includes('In Notes abgelegt.'),'Note not confirmed');
  // A member sees the outcome, not the Bilanz.
  mine=false;
  await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);
  await view.waitFor();
  await page.waitForTimeout(300);
  assert(!(await view.getByRole('region',{name:'Bilanz'}).count()),'A member sees the Bilanz');
  mine=true;
  for(const width of [1440,390]){await page.setViewportSize({width,height:844});await page.goto(`${origin}/?app=projects&project=${P}&initiative=${I}`);await view.getByRole('region',{name:'Bilanz'}).waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);}
  ended=false;
  for(const width of [390]){await page.setViewportSize({width,height:844});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);}
  assert(!errors.length,errors.join('\n'));
  return {writes:writes.length};
}
