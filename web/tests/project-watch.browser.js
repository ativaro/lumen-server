async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const note='22222222-2222-4222-8222-222222222222',task='33333333-3333-4333-8333-333333333333';
 let saved, savedGoal;
 const service='99999999-9999-4999-8999-999999999999';
 await page.route('**/api/services/mcp',route=>route.fulfill({json:[{id:service,title:'Statusdienst',enabled:true,allow_tools:true,project_ids:['11111111-1111-4111-8111-111111111111']}]}));
 await page.route('**/watch/mcp/*/tools',route=>route.fulfill({json:[{name:'read_status',description:'Status lesen',inputSchema:{type:'object',properties:{}}}]}));
 const account='77777777-7777-4777-8777-777777777777',calendar='88888888-8888-4888-8888-888888888888';
 await page.route('**/api/inbox/accounts',route=>route.fulfill({json:[{id:account,title:'Testmail'}]}));
 await page.route('**/api/inbox/accounts/*/folders',route=>route.fulfill({json:{folders:[{id:'INBOX',name:'Posteingang'}]}}));
 await page.route('**/api/calendar/local',route=>route.fulfill({json:[{id:calendar,title:'Testkalender',role:'owner',archived:false}]}));
 const file="55555555-5555-4555-8555-555555555555",fileVersion="66666666-6666-4666-8666-666666666666";
 const project={id:"11111111-1111-4111-8111-111111111111",title:"Prüfprojekt",notes:"",goal:"Material vor Beginn bereitstellen",revision:2,attachments:[],depends:[],done:false,archived:false};
 await page.route(/\/api\/projects\/[^/]+$/,route=>route.fulfill({json:{project,files:[{id:fileVersion,anchor_id:file,name:"Konditionen.txt"}],items:[{id:task,title:"Freigabe einholen",kind:"manual",archived:false}],notes:[{id:note,title:"Lieferzusage",ai_allowed:true}]}}));
 await page.route('**/api/projects/*/items/*',async route=>{savedGoal=route.request().postDataJSON();await route.fulfill({json:{...project,...savedGoal,revision:3}});});
 const routine={id:'44444444-4444-4444-8444-444444444444',revision:1,enabled:false,source_ids:[note],prompt:'Prüfe das Projektziel.',timezone:'Europe/Zurich',quiet_start:22,quiet_end:7,project_error:''};
 await page.route('**/api/projects/*/watch',async route=>{
  if(route.request().method()==='PUT'){saved=route.request().postDataJSON();await route.fulfill({json:{...routine,...saved,revision:2}});}
  else await route.fulfill({json:{routine,latest:null}});
 });
 await page.route('**/api/projects/*/suggestions',route=>route.fulfill({json:[{routine_id:routine.id,key:task+':approval',title:'Freigabe fehlt',detail:'Vor Beginn benötigt.',next_step:'Freigabe prüfen.',revision:1,feedback:'open',snoozed_until:null,evidence:[{id:task,kind:'project_task',revision:2,quote:'Die Freigabe fehlt.'},{id:note,kind:'note',revision:1,quote:'Lieferung zugesagt.'},{id:fileVersion,kind:'file',revision:2,quote:'Fee: 25 CHF.'},{id:account,kind:'inbox',revision:5,quote:'Eine neue Frist.'},{id:calendar,kind:'calendar',revision:6,quote:'Termin verschoben.'}]}]}));
 await page.goto(origin+'/tests/project-watch.html');
 await page.getByRole('button',{name:'Mitdenken',exact:true}).click();
 await page.getByRole('textbox',{name:'Projektziel',exact:true}).fill('Material und Freigabe vor Beginn bereitstellen');
 await page.getByRole('button',{name:'Projektziel speichern',exact:true}).click();
 if(savedGoal?.goal!=='Material und Freigabe vor Beginn bereitstellen'||savedGoal.title!==project.title)throw Error('Goal not saved independently');
 await page.getByRole('checkbox',{name:'Freigabe einholen · Aufgabe'}).check();
 await page.getByRole('checkbox',{name:'Konditionen.txt · Datei'}).check();
 await page.getByRole('spinbutton',{name:'Prüfintervall in Minuten'}).fill('60');
 await page.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).fill('Melde fehlende Freigaben vor dem Start.');
 await page.getByText('Inbox und Kalender einbeziehen',{exact:true}).click();
 await page.getByRole('combobox',{name:/Mailkonto/}).selectOption(account);
 await page.getByRole('combobox',{name:/Mailordner/}).selectOption('INBOX');
 await page.getByRole('button',{name:'Mailordner hinzufügen'}).click();
 await page.getByRole('combobox',{name:/^Kalender/}).selectOption(calendar);
 await page.getByRole('button',{name:'Kalenderzeitraum hinzufügen'}).click();
 await page.getByText('Einen Dienst beobachten',{exact:true}).click();
 await page.getByRole('combobox',{name:/Freigegebener Dienst/}).selectOption(service);
 await page.getByRole('combobox',{name:/Lesewerkzeug/}).selectOption('read_status');
 await page.getByRole('button',{name:'Lesewerkzeug hinzufügen',exact:true}).click();
 await page.getByRole('button',{name:'Mitdenken aktivieren',exact:true}).click();
 if(saved?.interval_minutes!==60||!saved?.enabled||saved.prompt!=='Melde fehlende Freigaben vor dem Start.'||saved.source_ids.length!==6||!saved.source_ids.includes(task))throw Error('Watch selection or prompt lost');
 await page.getByText('Quellenbelege',{exact:true}).click();
 await page.getByRole('button',{name:'Aufgabe öffnen'}).click();
 if(await page.getByTestId('opened').textContent()!=='project_task:'+task)throw Error('Task evidence target wrong');
 await page.getByRole('button',{name:'Notiz öffnen'}).click();
 if(await page.getByTestId('opened').textContent()!=='note:'+note)throw Error('Note evidence target wrong');
 await page.getByRole('button',{name:'Datei öffnen'}).click();
 if(await page.getByTestId('opened').textContent()!=='file:'+fileVersion)throw Error('Wrong file version opened');
 await page.getByRole('button',{name:'Nachricht öffnen',exact:true}).click();
 if(await page.getByTestId('opened').textContent()!=='inbox:'+account)throw Error('Message evidence target wrong');
 await page.getByRole('button',{name:'Kalender öffnen',exact:true}).click();
 if(await page.getByTestId('opened').textContent()!=='calendar:'+calendar)throw Error('Calendar evidence target wrong');
 await page.getByRole('button',{name:'Mitdenken pausieren',exact:true}).click();
 if(saved.enabled)throw Error('Watch did not pause');
 const layouts=[];
 for(const width of [390,1440]){
  await page.setViewportSize({width,height:1100});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Horizontal overflow');
  layouts.push(width);
 }
 return {passed:true,selectedNoteAndTask:true,selectedFile:true,fileVersionOpened:true,promptSaved:true,evidenceNavigation:true,paused:true,widths:layouts};
}
