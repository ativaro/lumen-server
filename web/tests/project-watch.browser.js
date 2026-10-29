async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const note='22222222-2222-4222-8222-222222222222',task='33333333-3333-4333-8333-333333333333';
 let saved;
 const routine={id:'44444444-4444-4444-8444-444444444444',revision:1,enabled:false,source_ids:[note],prompt:'Prüfe das Projektziel.',timezone:'Europe/Zurich',quiet_start:22,quiet_end:7,project_error:''};
 await page.route('**/api/projects/*/watch',async route=>{
  if(route.request().method()==='PUT'){saved=route.request().postDataJSON();await route.fulfill({json:{...routine,...saved,revision:2}});}
  else await route.fulfill({json:{routine,latest:null}});
 });
 await page.route('**/api/projects/*/suggestions',route=>route.fulfill({json:[{routine_id:routine.id,key:task+':approval',title:'Freigabe fehlt',detail:'Vor Beginn benötigt.',next_step:'Freigabe prüfen.',revision:1,feedback:'open',snoozed_until:null,evidence:[{id:task,kind:'project_task',revision:2,quote:'Die Freigabe fehlt.'},{id:note,kind:'note',revision:1,quote:'Lieferung zugesagt.'}]}]}));
 await page.goto(origin+'/tests/project-watch.html');
 await page.getByRole('checkbox',{name:'Freigabe einholen · Aufgabe'}).check();
 await page.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).fill('Melde fehlende Freigaben vor dem Start.');
 await page.getByRole('button',{name:'Mitdenken aktivieren',exact:true}).click();
 if(!saved?.enabled||saved.prompt!=='Melde fehlende Freigaben vor dem Start.'||saved.source_ids.length!==2||!saved.source_ids.includes(task))throw Error('Watch selection or prompt lost');
 await page.getByText('Quellenbelege',{exact:true}).click();
 await page.getByRole('button',{name:'Aufgabe öffnen'}).click();
 if(await page.getByTestId('opened').textContent()!=='project_task:'+task)throw Error('Task evidence target wrong');
 await page.getByRole('button',{name:'Notiz öffnen'}).click();
 if(await page.getByTestId('opened').textContent()!=='note:'+note)throw Error('Note evidence target wrong');
 await page.getByRole('button',{name:'Mitdenken pausieren',exact:true}).click();
 if(saved.enabled)throw Error('Watch did not pause');
 const layouts=[];
 for(const width of [390,1440]){
  await page.setViewportSize({width,height:1100});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Horizontal overflow');
  layouts.push(width);
 }
 return {passed:true,selectedNoteAndTask:true,promptSaved:true,evidenceNavigation:true,paused:true,widths:layouts};
}
