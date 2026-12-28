async tab=>{
 const p=tab.playwright,b=name=>p.getByRole('button',{name,exact:true}),s=name=>p.getByRole('combobox',{name,exact:true});
 const assert=(v,m)=>{if(!v)throw Error(m);};
 await tab.goto('http://127.0.0.1:18670/tests/inbox-rules.html');
 await b('Aufgaben aus Mails Lumen erkennt Handlungsbedarf und Fristen in neuer Post.').click();
 await b('Wenn eine neue Mail eintrifft').click();
 await s('Mailkonto').selectOption('10000000-0000-4000-8000-000000000001');await s('Mailordner').selectOption('INBOX');await s('Beispielmail für den Test').selectOption('12');await b('Übernehmen').click();
 await s('Lumen darf').selectOption('inbox_tasks');await b('Weiter zur Prüfung').click();await b('Pausiert speichern').click();await s('Lumen darf').waitFor({state:'visible'});
 assert(!(await s('Lumen darf').isEnabled()),'Saved permissions only change during explicit edit');
 await b('Zur Sammlung').click();await b('Termin vorbereiten Lumen stellt vor einem Termin die passenden Informationen zusammen.').click();await b('30 Minuten vor Terminbeginn').click();
 // Select a fresh calendar rule, without the template's preset zone.
 await s('Auslöser').selectOption('message');await s('Auslöser').selectOption('calendar');
 await s('Kalender').selectOption('10000000-0000-4000-8000-000000000001');await s('Beispieltermin für den Test').selectOption('meeting:2030-01-01T09:00:00Z');await b('Übernehmen').click();await b('Weiter zur Prüfung').click();await b('Pausiert speichern').click();await s('Lumen darf').waitFor({state:'visible'});
 const calls=await p.evaluate(()=>JSON.parse(document.getElementById('fixture-log').textContent));
 const saved=calls.filter(c=>c.path==='/api/inbox/rules'&&c.method==='POST');
 assert(saved.length===2&&saved[0].body.policy==='inbox_tasks'&&saved[1].body.policy==='read','Explicit policies persisted');
 assert(JSON.parse(saved[1].body.plan.nodes[0].config).trigger.calendar_id,'Calendar reference persisted');
 assert(JSON.parse(saved[1].body.plan.nodes[0].config).trigger.timezone==='America/New_York','Calendar sample lost its zone');
 assert(!calls.some(c=>c.method==='POST'&&c.path.endsWith('/block-runs')),'Saving never executes');
 await tab.goto('http://127.0.0.1:18670/tests/inbox-rules.html?template=meeting_brief');
 await b('30 Minuten vor Terminbeginn').waitFor({state:'visible'});
 const context=await p.context().browser().newContext({locale:'en-US',timezoneId:'America/New_York'});
 try{
  const en=await context.newPage(),button=name=>en.getByRole('button',{name,exact:true});
  await en.goto('http://127.0.0.1:18670/tests/inbox-rules.html');
  const preset=en.locator('.li-rule-templates button').last();
  assert((await preset.innerText()).includes('Prepare for an event')&&(await preset.innerText()).includes('Lumen gathers the relevant information'),'Rule catalog is still German');
  await preset.click();
  await button('30 minutes before the event starts').click();
  await en.getByRole('combobox',{name:'Calendar',exact:true}).selectOption('10000000-0000-4000-8000-000000000001');
  await en.getByRole('combobox',{name:'Sample event for the test',exact:true}).selectOption('meeting:2030-01-01T09:00:00Z');
  await button('Apply').click();
  await button('Continue to review').click();
  await button('Save paused').click();
  await en.waitForFunction(()=>JSON.parse(document.querySelector('#fixture-log').textContent).some(r=>r.path==='/api/inbox/rules'&&r.method==='POST'));
  const {name,plan}=await en.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent).find(r=>r.path==='/api/inbox/rules'&&r.method==='POST').body);
  assert(name==='Prepare for an event'&&plan.nodes[1].config.startsWith('Briefly prepare me')&&plan.nodes[2].title==='Your event preparation','New rule did not keep the template language');
 }finally{await context.close();}
 return {calendar_entry_seed:true,mail_template:true,calendar_template:true,permissions_persisted:true,no_run_on_save:true};
}
