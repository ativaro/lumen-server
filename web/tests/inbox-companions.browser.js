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
 await s('Kalender').selectOption('10000000-0000-4000-8000-000000000001');await s('Beispieltermin für den Test').selectOption('meeting:2030-01-01T09:00:00Z');await b('Übernehmen').click();await b('Weiter zur Prüfung').click();await b('Pausiert speichern').click();await s('Lumen darf').waitFor({state:'visible'});
 const calls=await p.evaluate(()=>JSON.parse(document.getElementById('fixture-log').textContent));
 const saved=calls.filter(c=>c.path==='/api/inbox/rules'&&c.method==='POST');
 assert(saved.length===2&&saved[0].body.policy==='inbox_tasks'&&saved[1].body.policy==='read','Explicit policies persisted');
 assert(JSON.parse(saved[1].body.plan.nodes[0].config).trigger.calendar_id,'Calendar reference persisted');
 assert(!calls.some(c=>c.method==='POST'&&c.path.endsWith('/block-runs')),'Saving never executes');
 await tab.goto('http://127.0.0.1:18670/tests/inbox-rules.html?template=meeting_brief');
 await b('30 Minuten vor Terminbeginn').waitFor({state:'visible'});
 return {calendar_entry_seed:true,mail_template:true,calendar_template:true,permissions_persisted:true,no_run_on_save:true};
}
