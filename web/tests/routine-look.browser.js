async (page, screenshot) => {
  // „Erst nachsehen“: the field in the editor, when Lumen last looked, and a run by hand that looks first.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],runs=[],puts=[];
  const command='neu=$(curl -fsS https://example.org/preise) && { [ "$neu" = "$(cat ~/.lumen-keep/preise 2>/dev/null)" ] || printf %s "$neu" | tee ~/.lumen-keep/preise; }';
  const routine={id:'50000000-0000-4000-8000-000000000001',name:'Preis beobachten',prompt:'Sag mir, was sich am Preis geändert hat.',kind:'assistant',trigger:'interval',interval_minutes:15,cron:'0 9 * * *',timezone:'Europe/Zurich',source_ids:[],service_refs:[],enabled:true,revision:1,next_run:'2026-12-28T06:00:00+00:00',project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_entry_id:null,origin:'person',only_new:false,check_command:command,looking:false,check_last:{at:'2026-12-27T08:15:00Z',outcome:'failed',reason:'Der Befehl endete mit Fehler 6.'}};
  const wake={...routine,id:'60000000-0000-4000-8000-000000000001',name:'Freie Termine',prompt:'Sag Bescheid, sobald ein Termin frei ist.',origin:'lumen',wake_conversation:'70000000-0000-4000-8000-000000000001',once:false,until:null,check_command:'seite=$(curl -fsS https://example.org/termine) && { echo "$seite" | grep -i frei; [ $? -le 1 ]; }',check_last:{at:'2026-12-27T08:30:00Z',outcome:'nothing'}};
  const later={...wake,id:'60000000-0000-4000-8000-000000000002',name:'Wartende Termine',check_last:{at:'2026-12-27T08:45:00Z',outcome:'news'},waiting:true};
  const notice={id:7,title:'„Preis beobachten“ kann nicht nachsehen',body:'Der Befehl endete mit Fehler 6.\ncurl: (6) Could not resolve host: example.org',created:'2026-12-27T08:15:00Z',updated:'2026-12-27T08:15:00Z',read:false,archived:false,resolved:false,state_revision:1,kind:'problem',attention:true,proactive:false,snoozed_until:null,task_id:null,origin:{kind:'routine',id:routine.id},source_key:'routine.check:'+routine.id+':2026-12-27T08:15:00Z'};
  let language='de',appearance='glass',history=[];
  const rows=[routine,wake,later];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/routines'&&method==='GET')return send(rows);
    if(path==='/api/routines/'+routine.id+'/runs'){
      const body=request.postDataJSON();runs.push(body);
      // What waited for its start is tried at once: the list says waiting until the server's clock has started it.
      if(routine.waiting){setTimeout(()=>{routine.waiting=false;history=[{id:'90000000-0000-4000-8000-000000000002',state:'completed',created:'2026-12-27T09:11:00Z',result:'Der Preis ist gefallen.',result_cut:false,error:'',artifact_id:null}]},1500);return send({looking:true});}
      if(body.anyway){routine.check_last={at:'2026-12-27T09:00:00Z',outcome:'nothing'};return send({id:'90000000-0000-4000-8000-000000000001',state:'queued'});}
      // The server answers at once and looks meanwhile; the next read of the list has the outcome.
      routine.looking=true;setTimeout(()=>{routine.looking=false;routine.check_last={at:'2026-12-27T09:00:00Z',outcome:'nothing'}},1500);
      return send({looking:true});
    }
    if(path==='/api/routines/'+routine.id&&method==='PUT'){const body=request.postDataJSON();puts.push(body);Object.assign(routine,body,{revision:routine.revision+1});return send(routine);}
    if(path==='/api/routines/'+routine.id&&method==='PATCH'){routine.enabled=request.postDataJSON().enabled;routine.revision++;return send(routine);}
    if(path.endsWith('/history'))return send(history);
    if(path.endsWith('/events'))return send([]);
    if(path==='/api/chats')return send({chats:[],names:{}});
    if(path==='/api/acts/levels')return send({levels:[],house_service:null,houses:[],autonomous:false,revision:1});
    if(path==='/api/notifications/preferences')return send({revision:1,proactive_push:false});
    if(path==='/api/automation-budget')return send({used:0,remaining:480000000,limit:480000000,max_limit:480000000,revision:1});
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language,appearance},enabled:false,revision:0});
    if(path==='/api/notifications/feed')return send({items:[notice],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions','/api/acts','/api/inbox/accounts'].includes(path))return send([]);
    return send({});
  });
  const shots=async(name,show)=>{
    for(const width of [1440,390]){
      await page.setViewportSize({width,height:width===390?1400:1000});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow: '+name+' at '+width);
      if(show)await show.evaluate(element=>element.scrollIntoView({block:'center'}));
      if(screenshot)await screenshot(name+'-'+width);
    }
    await page.setViewportSize({width:1440,height:1000});
  };
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=routines');
  const main=page.locator('#main-content');
  const wakes=main.getByRole('region',{name:'Von Lumen gesetzt'});
  await wakes.getByText('Nichts Neues.',{exact:false}).waitFor();
  assert((await wakes.innerText()).includes(wake.check_command)&&(await wakes.innerText()).includes('Zuletzt nachgesehen:'),'The wake shows its command and when it looked: '+await wakes.innerText());
  assert((await wakes.innerText()).includes('Es gab etwas Neues. Der Lauf startet später.'),'A look that waits for its start says so: '+await wakes.innerText());
  await shots('liste');
  await main.getByRole('table').getByRole('button',{name:'Öffnen'}).click();
  await main.getByRole('heading',{name:'Preis beobachten',level:1}).waitFor();
  await main.getByText('Nachsehen ging nicht: Der Befehl endete mit Fehler 6.',{exact:false}).waitFor();
  assert((await main.getByRole('region',{name:'VORHER NACHSEHEN'}).innerText()).includes(command),'The command stands word for word beside the task');
  assert(await main.getByRole('button',{name:'Trotzdem starten'}).count()===0,'Nothing to force before she asked');
  await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).click();
  await main.getByText('Lumen sieht gerade nach …').waitFor();
  assert(await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).isDisabled(),'One look at a time');
  await main.getByText('Nichts Neues.',{exact:false}).waitFor({timeout:20000});
  await shots('nichts-neues');
  await main.getByRole('button',{name:'Trotzdem starten'}).click();
  await page.waitForTimeout(500);
  assert(runs.length===2&&!runs[0].anyway&&runs[1].anyway===true&&runs[0].idempotency_key!==runs[1].idempotency_key,'Looked first, then started anyway: '+JSON.stringify(runs));
  await main.getByRole('button',{name:'Bearbeiten'}).click();
  const field=main.getByLabel('Vorher nachsehen (freiwillig)',{exact:false});
  assert(await field.inputValue()===command,'The editor has the command');
  await shots('editor',field);
  // The quiet time in the person's clock, and the way to change it, one click away.
  assert((await main.innerText()).includes('In deiner Ruhezeit (22:00–07:00) läuft die Routine trotzdem'),'Quiet time: '+await main.innerText());
  const change=main.getByRole('link',{name:'Ruhezeit ändern'});
  assert(await change.getAttribute('href')==='/?app=home&section=quiet'&&await change.getAttribute('target')==='_blank','The quiet time is not one click away');
  assert((await main.innerText()).includes('Auch wenn es nichts Neues gibt, muss er ohne Fehler enden'),'The editor says how a command ends: '+await main.innerText());
  await field.fill('curl -fsS https://example.org/neu');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  assert(puts.length===1&&puts[0].check_command==='curl -fsS https://example.org/neu','The command is saved: '+JSON.stringify(puts));
  // While a look waits for its start, the button is free and nothing is to force.
  Object.assign(routine,{waiting:true,looking:false,check_last:{at:'2026-12-27T09:10:00Z',outcome:'news'}});
  await page.goto(origin+'/?app=routines');
  await main.getByRole('table').getByRole('button',{name:'Öffnen'}).click();
  await main.getByText('Der Lauf startet später.',{exact:false}).waitFor();
  assert(await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).isEnabled(),'She may ask for it now');
  assert(await main.getByRole('button',{name:'Trotzdem starten'}).count()===0,'Nothing to force while something waits');
  await shots('wartet');
  await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).click();
  await main.getByText('Der Preis ist gefallen.').waitFor({timeout:20000});
  assert(!(await main.innerText()).includes('Der Lauf startet später.'),'The page follows what waited until it has started');
  // A run that found no AI set up offers the way to it in the history, as the task does.
  history=[{...history[0],state:'failed',result:'',error:'Bitte zuerst eine KI-Anbindung einrichten und ein Modell auswählen.',engine_trace:{provider:{state:'setup'}}}];
  await page.goto(origin+'/?app=routines');
  await main.getByRole('table').getByRole('button',{name:'Öffnen'}).click();
  await main.getByRole('link',{name:'KI verbinden'}).waitFor({timeout:8000});
  // For a new routine „Vorher nachsehen“ lies folded: one everyday sentence first, the command and its rules below.
  await page.goto(origin+'/?app=routines');
  await main.getByRole('button',{name:'Neue Routine'}).click();
  await main.getByRole('button',{name:'Herzschlag'}).click();
  const look=main.locator('details').filter({hasText:'Vorher nachsehen (freiwillig)'});
  await look.locator('summary').waitFor();
  assert(await look.getAttribute('open')===null&&!await main.getByRole('textbox',{name:'Vorher nachsehen (freiwillig)'}).isVisible(),'Open for everyone');
  await look.locator('summary').click();
  assert((await look.innerText()).includes('So startet die Routine nur, wenn es wirklich etwas zu tun gibt.'),'No everyday sentence: '+await look.innerText());
  await shots('neu',look);
  const claim='Der Wochenbericht liegt vor.',check="lumen-tool lumen_notes_search '{}'";
  Object.assign(routine,{check_command:check,check_claim:claim,check_last:{at:'2026-12-27T09:15:00Z',outcome:'nothing',found:false}});
  await page.goto(origin+'/?app=routines');
  await main.getByRole('table').getByRole('button',{name:'Öffnen'}).click();
  const section=main.getByRole('region',{name:'VORHER NACHSEHEN'});
  await section.waitFor();
  assert((await section.innerText()).includes('Soll gelten: '+claim)&&!(await section.innerText()).includes(check),'Show the claim first, as the goal: '+await section.innerText());
  await main.getByText('Hat noch nie etwas Fehlendes gefunden.',{exact:false}).waitFor();
  await shots('nachgeprueft',section);
  await section.locator('summary').click();
  assert((await section.innerText()).includes(check),'The command can be read');
  await main.getByRole('button',{name:'Bearbeiten'}).click();
  const statement=main.getByLabel('Was gilt, wenn nichts fehlt?',{exact:false});
  assert(await statement.inputValue()===claim,'The editor has the claim');
  await statement.fill('Der neue Wochenbericht liegt vor.');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  assert(puts.at(-1).check_claim==='Der neue Wochenbericht liegt vor.'&&puts.at(-1).check_command===check,'Save both fields together');
  await page.goto(origin+'/?app=routines');
  await main.getByRole('table').getByText('Soll gelten: Der neue Wochenbericht liegt vor.',{exact:true}).waitFor();
  routine.check_last={at:'2026-12-27T09:26:00Z',outcome:'news',found:true,missing:'KW 52',open:'KW 52',partial:'Nicht alles konnte gelesen werden.'};
  history=[{...history[0],state:'completed',error:'',engine_trace:{},result:'Gespeichert.\nDer neue Wochenbericht liegt vor.\nVorher fehlte: KW 51, KW 52 · Danach: es fehlt: KW 52 · 27.12.2026 09:26 UTC'}];
  for(appearance of ['atelier','graphite']){
    await page.evaluate(value=>localStorage.setItem('lumen-appearance',value),appearance);
    await page.goto(origin+'/?app=routines');
    await main.getByRole('table').getByRole('button',{name:'Öffnen'}).click();
    await main.getByText('Vorher fehlte: KW 51, KW 52',{exact:false}).waitFor();
    assert(!(await main.innerText()).includes('Hat noch nie etwas Fehlendes gefunden.'),'A positive first observation clears the note');
    await main.getByText('es fehlt: KW 52 (Nicht alles konnte gelesen werden.)',{exact:false}).first().waitFor();
    await shots('nachgeprueft-'+appearance);
  }
  // The link lands at the quiet time itself.
  await page.goto(origin+'/?app=home&section=quiet');
  await page.locator('#watch-quiet').waitFor();
  await page.waitForFunction(()=>document.activeElement?.id==='watch-quiet');
  await shots('ruhezeit',page.locator('#watch-quiet'));
  // The notice about a look that fails, in English: the program's words are translated, what the command printed stays.
  language='en';
  await page.evaluate(()=>localStorage.setItem('lumen-language','en'));
  await page.goto(origin+'/?app=notifications');
  await main.getByText('cannot look',{exact:false}).waitFor();
  const card=await main.locator('.notification-card').innerText();
  assert(card.includes('The command ended with error 6.')&&card.includes('curl: (6) Could not resolve host: example.org'),'Notice in English: '+card);
  await shots('mitteilung');
  routine.check_last={at:'2026-12-27T09:30:00Z',outcome:'failed',reason:'Nicht alles konnte gelesen werden.',found:false};
  history=[];
  await page.goto(origin+'/?app=routines');
  await main.getByRole('table').getByRole('button',{name:'Open'}).click();
  await main.getByText('couldn’t check: Not everything could be read.',{exact:false}).waitFor();
  await main.getByText('Should be true: Der neue Wochenbericht liegt vor.',{exact:false}).first().waitFor();
  await main.getByText('This check has never found anything missing.',{exact:false}).waitFor();
  await main.getByText('Show command',{exact:true}).waitFor();
  await shots('checked-en');
  assert(!errors.length,'No page errors: '+errors.join('; '));
  return 'looked, forced, edited';
}
