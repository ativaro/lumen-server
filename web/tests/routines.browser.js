async page => {
  // Routines: one kind, a text and a start. Create, change, run once; the requests carry only name, prompt, start and sources.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],posts=[],puts=[],patches=[],tests=[],deletes=[],opened=[],resumes=[],requested=[];
  const wake=(id,fields)=>({id,name:'Wecken',prompt:'',kind:'assistant',trigger:'interval',interval_minutes:1440,cron:'0 9 * * *',timezone:'Europe/Zurich',source_ids:[],service_refs:[],enabled:true,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_plan:{},code_entry_id:null,origin:'lumen',wake_conversation:'70000000-0000-4000-8000-000000000001',once:false,until:null,idle_runs:0,...fields});
  const once=wake('60000000-0000-4000-8000-000000000001',{name:'Pakete prüfen',prompt:'Prüfe um 7 Uhr, ob alle Pakete angekommen sind.\nMelde nur, was fehlt.',once:true,next_run:'2026-12-02T06:00:00+00:00',after_foreign:true});
  const stopped=wake('60000000-0000-4000-8000-000000000002',{name:'Wocheninfo',prompt:'Fasse jeden Montag die offenen Aufgaben zusammen.',enabled:false,trigger:'schedule',project_error:'Zwölfmal hintereinander nichts gemeldet und nichts geändert. Lumen hat dieses Wecken angehalten; du kannst es weiterlaufen lassen.'});
  const changes=wake('60000000-0000-4000-8000-000000000003',{name:'Notizen',prompt:'Sieh nach, was sich in den Notizen geändert hat.',trigger:'document.changed',until:'2026-12-31T22:00:00+00:00',next_run:'2026-12-01T10:00:15+00:00',edited:'2026-12-01T09:30:00+00:00'});
  let rows=[once,stopped,changes],next=1,budgetLimit=8;
  const stamp=()=>new Date().toISOString();
  // The runs of a routine with the answer of each: a long one is cut and says so.
  const runs=[
    {id:'90000000-0000-4000-8000-000000000001',state:'completed',error:null,created:stamp(),artifact_id:null,result:'# Pakete\n**Nichts Neues.** Alle Pakete sind angekommen.',result_cut:false},
    {id:'90000000-0000-4000-8000-000000000002',state:'completed',error:null,created:stamp(),artifact_id:'91000000-0000-4000-8000-000000000001',result:'Lange Antwort. '.repeat(70),result_cut:true},
    {id:'90000000-0000-4000-8000-000000000003',state:'failed',error:'Das Modell hat keine Antwort geliefert.',created:stamp(),artifact_id:null,result:'',result_cut:false},
  ];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    const found=rows.find(row=>path.startsWith('/api/routines/'+row.id));
    requested.push(method+' '+path);
    if(path==='/api/routines'&&method==='GET')return send(rows);
    if(path==='/api/routines'&&method==='POST'){
      const body=request.postDataJSON();posts.push(body);
      const row={id:'50000000-0000-4000-8000-00000000000'+next++,...body,enabled:false,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_plan:null,code_entry_id:null};
      rows.push(row);return send(row);
    }
    if(found&&path==='/api/routines/'+found.id&&method==='DELETE'){deletes.push(found.id);rows=rows.filter(row=>row!==found);return send({ok:true});}
    if(path.startsWith('/api/conversations/')&&method==='GET'){opened.push(path);return send({id:'80000000-0000-4000-8000-000000000001',kind:'assistant',state:'completed',prompt:'Setze ein Wecken.',result:'Erledigt.',title:'Pakete',created:stamp(),conversation_id:path.split('/').pop(),can_write:true});}
    if(found&&path==='/api/routines/'+found.id&&method==='PUT'){const body=request.postDataJSON();puts.push(body);Object.assign(found,body,{revision:found.revision+1});return send(found);}
    if(found&&found.origin==='lumen'&&path==='/api/routines/'+found.id&&method==='PATCH'){resumes.push(request.postDataJSON());found.enabled=true;found.project_error='';return send({ok:true});}
    if(found&&path==='/api/routines/'+found.id&&method==='PATCH'){const body=request.postDataJSON();patches.push(body);Object.assign(found,{enabled:body.enabled,revision:found.revision+1,next_run:body.enabled&&found.trigger==='schedule'?stamp():null});return send(found);}
    if(found&&path.endsWith('/event-key')){found.event_key=true;found.revision++;return send({url:origin+'/api/routine-events/'+found.id,token:'synthetic-token'});}
    if(found&&path.endsWith('/event-test')){tests.push(path);return send({outcome:'started'});}
    if(found&&path.endsWith('/history'))return send(runs);
    if(found&&path.endsWith('/events'))return send([]);
    if(path==='/api/chats')return send({chats:[],names:{}});
    if(path==='/api/automation-budget')return send({remaining:Math.min(5,budgetLimit),limit:budgetLimit});
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=routines');
  const main=page.locator('#main-content');
  await main.getByText('Dein Rhythmus. Deine Regeln.',{exact:true}).waitFor();

  // The wakes Lumen set for itself: a list of their own, apart from the routines of the person.
  assert(await main.getByRole('table').count()===0,'The wakes are not rows of the routine table');
  const wakes=main.getByRole('region',{name:'Von Lumen gesetzt'});
  await wakes.getByRole('heading',{name:'Von Lumen gesetzt'}).waitFor();
  const wording=await wakes.innerText();
  for(const part of ['Prüfe um 7 Uhr, ob alle Pakete angekommen sind.\nMelde nur, was fehlt.','Lumen meldet sich wieder am','Fasse jeden Montag die offenen Aufgaben zusammen.','Angehalten','Lumen hat dieses Wecken angehalten','Lumen meldet sich wieder bei einer geänderten Notiz','Bis ','Nach gelesenem fremdem Inhalt gesetzt','Auftrag zuletzt geändert am','von Lumen'])assert(wording.includes(part),'The list shows: '+part+' in '+wording);
  assert(await wakes.getByRole('listitem').count()===3&&await wakes.getByRole('button',{name:'Beenden'}).count()===3,'Three wakes, each with its end button');
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the wakes at '+width);
  }
  // A stopped wake is let go on by the person, with its revision; the model cannot.
  assert(await wakes.getByRole('button',{name:'Weiterlaufen lassen'}).count()===1,'One stopped wake offers to go on');
  await wakes.getByRole('button',{name:'Weiterlaufen lassen'}).click();
  await wakes.getByRole('button',{name:'Weiterlaufen lassen'}).waitFor({state:'detached'});
  assert(resumes.length===1&&resumes[0].enabled===true&&resumes[0].revision===1,'The person let it go on: '+JSON.stringify(resumes));
  assert(!(await wakes.innerText()).includes('Angehalten'),'No stopped wake is left in the list');
  // End one with the keyboard: it is gone at once, the others stay.
  const first=wakes.getByRole('listitem').first().getByRole('button',{name:'Beenden'});
  await first.focus();await page.keyboard.press('Enter');
  await wakes.getByRole('listitem').nth(2).waitFor({state:'detached'});
  assert(deletes.length===1&&deletes[0]===once.id,'The end asked the server once for the right wake: '+deletes);
  assert(!(await wakes.innerText()).includes('Prüfe um 7 Uhr'),'The ended wake is gone from the list');
  await page.setViewportSize({width:1440,height:1000});

  // Create: a text and a start, saved and switched on.
  await main.getByRole('button',{name:'Neue Routine'}).click();
  await main.getByRole('button',{name:/Eigene Aufgabe/}).click();
  await main.getByLabel('Name',{exact:true}).fill('Wochenblick');
  await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Fasse zusammen, was diese Woche erledigt wurde.');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  await main.getByRole('heading',{name:'Wochenblick'}).waitFor();
  // A routine shows its latest runs with their answers, in the one list of runs; no list of findings.
  const list=main.getByRole('region',{name:'Läufe'});
  await list.getByText('Alle Pakete sind angekommen.').waitFor();
  assert(await list.locator('strong',{hasText:'Nichts Neues.'}).count()===1,'The answer is shown as the text it is, not as markup');
  assert((await list.getByRole('article').count())===3,'Three runs');
  assert((await list.innerText()).includes('Lange Antwort. Lange Antwort.')&&(await list.innerText()).includes('…'),'A cut answer ends with an ellipsis');
  assert(await list.locator('.routine-events h1,.routine-events h2').count()===0&&await list.getByRole('heading',{name:'Pakete',level:3}).count()===1,'A heading of an answer sits below the heading of the list');
  assert(await list.getByRole('link',{name:'Ergebnis'}).count()===1,'Only the run with a file links to its result');
  assert((await list.innerText()).includes('Das Modell hat keine Antwort geliefert.'),'A failed run says why');
  assert(!requested.some(line=>line.endsWith('/findings')),'No list of findings is asked for: '+requested.filter(line=>line.includes('findings')));
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the answers at '+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  assert(posts.length===1,'One create request');
  assert(!('kind' in posts[0])&&!('template' in posts[0]),'No kind and no template: '+JSON.stringify(Object.keys(posts[0])));
  assert(posts[0].name==='Wochenblick'&&posts[0].prompt.startsWith('Fasse zusammen')&&posts[0].trigger==='schedule','Text and start sent');
  assert(patches.length===1&&patches[0].enabled===true,'Switched on once');
  await main.getByText('Aktiv',{exact:false}).first().waitFor();

  // Change the text.
  await main.getByRole('button',{name:'Bearbeiten'}).click();
  await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Fasse zusammen, was diese Woche erledigt wurde und was offen ist.');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  assert(puts.length===1&&puts[0].prompt.endsWith('was offen ist.')&&puts[0].revision===2,'Change sent with its revision: '+JSON.stringify(puts));
  assert(!('kind' in puts[0])&&!('template' in puts[0]),'No kind and no template on change');

  // Run once: a routine started by an event.
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  await main.getByRole('button',{name:/Wenn jemand klingelt/}).click();
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).click();
  assert(tests.length===1,'Run once asked the server once');
  assert(posts.length===2&&posts[1].trigger==='external','Event start sent');

  // The editor offers no kind, no ready-made report and no overview card.
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  const text=await main.innerText();
  for(const gone of ['Überblick','Wachdienst','Vorhaben','Auftragsart','Fertige Berichte','Art der Routine'])assert(!text.includes(gone),'Gone from the editor: '+gone);
  for(const width of [1440,1024,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+width);
  }
  // The template Herzschlag only fills the form: an hourly start from 8 to 21 and a task anyone can read and change.
  await page.setViewportSize({width:1440,height:1000});
  if(page.lumenShot)await page.lumenShot('vorlagen-1440');
  await main.getByRole('button',{name:/Herzschlag/}).click();
  assert(await main.getByRole('button',{name:'Stündlich · 8 bis 21 Uhr'}).getAttribute('aria-pressed')==='true','The hourly start is chosen');
  const beat=await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').inputValue();
  for(const part of ['fällige Aufgaben in meinen Projekten','wichtige neue Mails','Termine heute und morgen','fehlgeschlagene Aufträge','Notiz „Herzschlag“','melde nichts zweimal','Schicke nur dann eine Mitteilung'])assert(beat.includes(part),'The task of the Herzschlag names: '+part);
  assert((await main.innerText()).includes('„Zusätzlich aufs Handy“'),'The template says where its notices reach the phone');
  const onlyNew=main.getByRole('checkbox',{name:/Nur wenn es Neues gibt/});
  assert(await onlyNew.isChecked(),'The Herzschlag starts only when there is something new');
  assert((await main.getByRole('complementary',{name:'Zusammenfassung'}).innerText()).includes('nur wenn es Neues gibt'),'The summary says so');
  await main.getByRole('button',{name:'Wenn mein Haus etwas meldet'}).click();
  assert(await onlyNew.count()===0,'A start by an event has nothing to skip');
  await main.getByRole('button',{name:'Stündlich · 8 bis 21 Uhr'}).click();
  assert(await onlyNew.isChecked(),'The choice is kept while the start is changed');
  const before=patches.length;
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the Herzschlag at '+width);
    if(page.lumenShot)await page.lumenShot('herzschlag-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  const saved=posts.at(-1);
  assert(saved.name==='Herzschlag'&&saved.trigger==='schedule'&&saved.cron==='0 8-21 * * *'&&saved.prompt===beat&&saved.only_new===true,'The Herzschlag is saved as an ordinary routine: '+JSON.stringify(saved));
  assert(posts[0].only_new===false,'Another routine starts every time unless the person chooses otherwise');
  assert(patches.length===before,'Nothing is switched on by the template');
  await main.getByText('Stündlich · 8 bis 21 Uhr · nur wenn es Neues gibt').first().waitFor();
  if(page.lumenShot)await page.lumenShot('herzschlag-routine-1440');
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  // The template Rückschau: every evening, over the conversations since the last one.
  await main.getByRole('button',{name:/Rückschau/}).click();
  assert(await main.getByRole('button',{name:'Jeden Abend · 21 Uhr'}).getAttribute('aria-pressed')==='true','The Rückschau starts every evening');
  assert(!(await main.getByRole('checkbox',{name:/Nur wenn es Neues gibt/}).isChecked()),'Its conversations are no event: it starts every evening');
  const back=await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').inputValue();
  for(const part of ['seit deiner letzten Rückschau','schlage eine Anleitung vor oder ändere die passende','montags alle Anleitungen','Doppelte zu einer zusammenführen','Überholtes ändern','Erlauben'])assert(back.includes(part),'The task of the Rückschau names: '+part);
  assert((await main.innerText()).includes('„Anleitungen vorschlagen und wiederverwenden“'),'The template says which switch guides need');
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the Rückschau at '+width);
    if(page.lumenShot)await page.lumenShot('rueckschau-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  const review=posts.at(-1);
  assert(review.name==='Rückschau'&&review.trigger==='schedule'&&review.cron==='0 21 * * *'&&review.only_new===false&&patches.length===before,'The Rückschau is saved as an ordinary routine, switched off: '+JSON.stringify(review));
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  // „Nur Mail von …“: a start on new mail may be narrowed to pieces of the sender line; no other start offers it.
  await main.getByRole('button',{name:/Eigene Aufgabe/}).click();
  await main.getByLabel('Name',{exact:true}).fill('Rechnungen');
  await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Leg für jede Rechnung eine Aufgabe an.');
  assert(await main.getByLabel('Nur Mail von').count()===0,'No sender field before the start is new mail');
  await main.getByRole('button',{name:'Wenn neue Mail kommt'}).click();
  assert(await main.getByRole('group',{name:'Start'}).getByRole('button',{name:'Wenn neue Mail kommt'}).getAttribute('aria-pressed')==='true','The start on new mail is chosen');
  const from=main.getByLabel('Nur Mail von');
  await from.waitFor();
  await from.fill(' @firma.de, Rechnung@beispiel.ch ,, ');
  assert((await main.locator('.routine-flow-summary').innerText()).includes('nur von @firma.de, Rechnung@beispiel.ch'),'The summary names the senders');
  await main.getByRole('button',{name:'Wenn eine neue Datei kommt'}).click();
  assert(await main.getByLabel('Nur Mail von').count()===0,'Another start has no sender field');
  await main.getByRole('button',{name:'Wenn neue Mail kommt'}).click();
  assert(await main.getByLabel('Nur Mail von').inputValue()===' @firma.de, Rechnung@beispiel.ch ,, ','What was typed is still there');
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the sender field at '+width);
    if(page.lumenShot)await page.lumenShot('absender-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  const billing=posts.at(-1);
  assert(billing.name==='Rechnungen'&&billing.trigger==='mail.received'&&JSON.stringify(billing.senders)==='["@firma.de","Rechnung@beispiel.ch"]','The trimmed pieces are sent, no empty one: '+JSON.stringify(billing));
  assert(posts.slice(0,-1).every(body=>Array.isArray(body.senders)&&body.senders.length===0),'Any other routine sends no senders: '+JSON.stringify(posts.map(body=>body.senders)));
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  // The list and the wakes say it in words, and without senders they say what they said before.
  const kept_rows=rows;
  rows=[{...rows.find(row=>row.name==='Rechnungen')},wake('60000000-0000-4000-8000-000000000006',{prompt:'Sieh die Rechnung nach.',trigger:'mail.received',senders:['paypal']}),
    wake('60000000-0000-4000-8000-000000000007',{prompt:'Sieh jede Mail an.',trigger:'mail.received'})];
  await page.goto(origin+'/?app=routines');
  await main.getByText('Bei neuer Mail von @firma.de, Rechnung@beispiel.ch',{exact:true}).waitFor();
  await main.getByText('Lumen meldet sich wieder bei neuer Mail von paypal',{exact:true}).waitFor();
  await main.getByText('Lumen meldet sich wieder bei neuer Mail',{exact:true}).waitFor();
  rows=kept_rows;
  await page.goto(origin+'/?app=routines');
  await main.getByRole('button',{name:'Neue Routine'}).click();
  // A daily budget of one leaves nothing to the wakes, and the list says so; with eight it says nothing.
  assert(!(await page.locator('#main-content').innerText()).includes('erlaubt nur einen Lauf am Tag'),'No budget note with a budget of eight');
  budgetLimit=1;
  await page.goto(origin+'/?app=routines');
  await main.getByText('Dein KI-Budget erlaubt nur einen Lauf am Tag',{exact:false}).waitFor();
  budgetLimit=8;
  // A wake that waits for a computer or a command says for what, and names no time.
  const kept=rows;
  rows=[wake('60000000-0000-4000-8000-000000000004',{prompt:'Erledige es.',trigger:'computer.back',once:true,awaits:{name:'Büro'}}),
    wake('60000000-0000-4000-8000-000000000005',{prompt:'Sag, wie es ausging.',trigger:'command.done',once:true,awaits:{name:''}})];
  await page.goto(origin+'/?app=routines');
  await main.getByText('Lumen meldet sich wieder, sobald dieser Rechner da ist: Büro',{exact:true}).waitFor();
  await main.getByText('Lumen meldet sich wieder, wenn der Befehl fertig ist auf: Lumens Rechner',{exact:true}).waitFor();
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the waiting wakes at '+width);
    if(page.lumenShot)await page.lumenShot('warten-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  rows=kept;
  // A wake leads to its conversation.
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click().catch(()=>{});
  await page.goto(origin+'/?app=routines');
  await main.getByRole('region',{name:'Von Lumen gesetzt'}).getByRole('button',{name:'Gespräch öffnen'}).first().click();
  assert(opened.length===1&&opened[0]==='/api/conversations/70000000-0000-4000-8000-000000000001','The conversation of the wake was asked for: '+opened);
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,created:posts.length,changed:puts.length,runOnce:tests.length,wakes:deletes.length};
}
