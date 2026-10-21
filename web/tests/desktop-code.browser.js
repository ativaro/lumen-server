async page => {
 const assert=(value,message)=>{if(!value)throw Error(message);};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 const origin=new URL(page.url()).origin,calls=[],blocked=[],errors=[],writes=[];
 if(origin!=='http://127.0.0.1:45949')throw Error('Private loopback fixture required');
 const id='10000000-0000-4000-8000-000000000001',projectId='20000000-0000-4000-8000-000000000001';
 let entry={id,kind:'tool',title:'Lumen Prüfwerkzeug',description:'Synthetischer Inhalt',definition:{prompt:'Prüfe diesen Text.'},project_id:projectId,favorite:false,archived:false,revision:1,last_task:null};
 const start={id:'00000000000000000000000000000001',kind:'manual',title:'Start',config:JSON.stringify({kind:'text',text:'Prüftext',trigger:{kind:'clock',timezone:'Europe/Zurich',clock:{kind:'daily',time:'09:00',date:'2026-10-21',days:[],month_day:1,minutes:60}}})};
 const plan={version:3,nodes:[start,{id:'00000000000000000000000000000002',kind:'save_note',title:'Notiz speichern',config:'Ergebnis'}]};
 let embedded=true;const tasks={};let job=0;
 let runs=[],trigger={entry_id:id,entry_revision:1,revision:1,enabled:false,test_run_id:null,next_run:null,error:null,daily_budget:24,max_parallel:1};
 page.setDefaultTimeout(8000);page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname,method=req.method(),body=req.postDataJSON();calls.push({path,method});
  const send=value=>route.fulfill({json:value});
  if(path==='/api/code-library'&&method==='GET')return send({items:[entry],next:null});
  if(path==='/api/code-library/'+id&&method==='GET')return send(entry);
  if(path==='/api/code-library/'+id&&method==='PUT'){assert(body.revision===entry.revision,'Catalogue CAS missing');writes.push(body);entry={...entry,...body,revision:entry.revision+1};return send(entry);}
  if(path==='/api/code-library/'+id+'/sources'&&method==='GET')return send({entry_revision:entry.revision,repo_revision:1,sha256:'a'.repeat(64),files:{}});
  if(path==='/api/code-library/'+id+'/coding-runs'&&method==='GET')return send({items:[]});
  if(path==='/api/code-library/'+id+'/tool-usages'&&method==='GET')return send([]);
  if(path==='/api/code-library/'+id+'/tool-test'&&method==='POST'){assert(body.input==='Lumen Beispiel','Example input missing');const task={id:'task-example-'+(++job),state:'queued',result:'',error:null};tasks[task.id]={...task,state:'completed',result:'Lumen Beispiel geprüft'};return send(task);}
  if(path==='/api/code-library/'+id+'/runs'&&method==='POST'){assert(body.revision===entry.revision,'Saved tool revision missing');assert(body.target==='server'&&!body.parent_id&&!body.service_ids.length&&!body.attachments.length,'Tool escaped qualified server contract');assert(body.input==='Lumen neue Eingabe','Run input missing');const task={id:'task-run-'+(++job),state:'queued',result:'',error:null};tasks[task.id]={...task,state:'completed',result:'Lumen Werkzeug Ergebnis'};return send(task);}
  if(path.startsWith('/api/tasks/')&&method==='GET'&&tasks[path.split('/').at(-1)])return send(tasks[path.split('/').at(-1)]);
  if(path==='/api/code-library/clock-preview')return send({next_runs:['2026-10-22T07:00:00Z']});
  if(path==='/api/code-library/capabilities')return send({kinds:{manual:{title:'Start',group:'Steuern',description:'Auslöser'},save_note:{title:'Notiz speichern',group:'Handeln',description:'Notiz speichern'}},triggers:{manual:{},clock:{},file:{},folder:{},project:{}},legacy_version2:{kinds:[]}});
  if(path.endsWith('/block-trigger')){if(method==='PATCH'){assert(body.trigger_revision===trigger.revision,'Trigger CAS missing');trigger={...trigger,enabled:body.enabled,revision:trigger.revision+1};}return send(trigger);}
  if(path.endsWith('/block-runs')&&method==='GET')return send(runs);
  if(path.endsWith('/block-preview'))return send({labels:plan.nodes.map(n=>n.title),writes:false});
  if(path.endsWith('/block-runs')&&method==='POST'){
   const run={id:'run-'+runs.length,entry_revision:entry.revision,revision:1,state:'completed',cursor:plan.nodes.length,testing:body.testing,value:{plan,text:'Prüftext',steps:plan.nodes.map(()=>({state:'completed',input:'Prüftext',output:'Prüftext',error:'',task_id:null})),context:{}}};
   runs=[run,...runs];if(body.testing)trigger={...trigger,test_run_id:run.id,revision:trigger.revision+1};return send(run);
  }
  if(!embedded&&path==='/api/project-collections')return send({items:[],next_offset:null});
  if(!embedded&&['/api/routines','/api/services','/api/devices'].includes(path))return send([]);
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Für diese App-Sitzung nicht freigegeben.'}});
 });
 await page.goto(origin+'/tests/code-wiring.html?app=code&presentation=desktop');
 await page.evaluate(()=>window.wiringFixture.library(null));
 await page.getByRole('button',{name:'Öffnen: Lumen Prüfwerkzeug',exact:true}).waitFor();
 assert(!blocked.length,'Collection eagerly requested another app: '+JSON.stringify(blocked));
 assert(await page.locator('.lc-row-meta small').nth(1).textContent()==='Zugeordnetes Projekt','Assigned collection row was mislabelled as missing');
 assert(await page.locator('.lc-selection dd').first().textContent()==='Zugeordnetes Projekt','Assigned selection was mislabelled as unassigned');
 await page.getByRole('button',{name:'Öffnen: Lumen Prüfwerkzeug',exact:true}).click();
 await page.getByRole('textbox',{name:'Name',exact:true}).fill('Lumen Prüfwerkzeug geändert');
 await page.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('Gespeichert.',{exact:true}).waitFor();assert(writes.at(-1).title==='Lumen Prüfwerkzeug geändert','Draft did not save');
 assert(await page.getByRole('button',{name:'Mit Lumen ausführen',exact:true}).isEnabled(),'Qualified server tool execution is unavailable');
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();
 await page.getByRole('heading',{name:'Werkzeug bearbeiten',exact:true}).waitFor();
 await page.getByRole('textbox',{name:'Regel 1',exact:true}).fill('Prüfe die Zahlen und nenne offene Fragen.');
 await page.getByRole('textbox',{name:'Beispieleingabe',exact:true}).fill('Lumen Beispiel');
 await page.getByRole('button',{name:'Beispiel prüfen',exact:true}).click();
 await page.getByText('Lumen Beispiel geprüft',{exact:true}).waitFor();
 const toolImages=[];for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [320,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Tool editor horizontal overflow');assert(await page.locator('.lc-tool-editor .text-button').evaluate(async el=>{getComputedStyle(el).color;await Promise.all(el.getAnimations().map(a=>a.finished.catch(()=>{})));const sample=document.createElement('span');sample.style.color='var(--accent)';el.append(sample);const expected=getComputedStyle(sample).color;sample.remove();return getComputedStyle(el).color===expected;}),'Tool back action ignores theme');assert(await page.getByRole('button',{name:'Regel entfernen 1',exact:true}).evaluate(el=>el.getBoundingClientRect().width>=36&&el.getBoundingClientRect().height>=36),'Rule action touch target too small');const path='output/playwright/desktop-code/tool-editor-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});toolImages.push(path);}
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
 await page.getByRole('heading',{name:'Edit tool',exact:true}).waitFor();
 assert(await page.getByRole('button',{name:'Test example',exact:true}).isEnabled(),'English example action unavailable');
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 await page.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();
 await page.getByRole('dialog').getByRole('button',{name:'Version speichern',exact:true}).click();
 await page.getByRole('textbox',{name:'Neue Eingabe',exact:true}).fill('Lumen neue Eingabe');
 await page.getByRole('button',{name:'Mit Lumen ausführen',exact:true}).click();
 await page.getByText('Lumen Werkzeug Ergebnis',{exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
 assert(await page.getByRole('button',{name:'Attach context',exact:true}).isEnabled(),'Qualified context picker unavailable');
 assert(await page.getByRole('button',{name:'Run with Lumen',exact:true}).isEnabled(),'English direct run unavailable');
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 assert(entry.definition.tool_spec&&JSON.parse(entry.definition.tool_spec).rules[0]==='Prüfe die Zahlen und nenne offene Fragen.','Rule changes were not persisted');
 assert(await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).isDisabled(),'Unqualified global task detail was opened');
 assert(!blocked.length,'Details eagerly requested another app: '+JSON.stringify(blocked));
 await page.screenshot({path:'output/playwright/desktop-code/tool-capability.png',fullPage:true,animations:'disabled'});
 entry={...entry,kind:'code',definition:{prompt:'Ein Code-Projekt',draft_prompt:''},last_task:null};
 await page.evaluate(()=>window.wiringFixture.unmount());await page.locator('.lc-page .lc-detail,.lc-coding').waitFor({state:'detached'});
 await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByRole('textbox',{name:'Dein Auftrag',exact:true}).fill('Behalte meinen Coding-Entwurf.');
 await page.getByRole('button',{name:'Entwurf speichern',exact:true}).click();
 assert(writes.at(-1).definition.draft_prompt==='Behalte meinen Coding-Entwurf.','Coding draft did not save');
 assert(writes.length===3&&writes.every(write=>write.project_id===projectId),'Saving a desktop draft changed its existing project ID');
 await page.waitForFunction(()=>[...document.querySelectorAll('button')].some(b=>b.textContent.trim()==='Auftrag starten'&&b.matches(':enabled')));
 assert(await page.getByRole('button',{name:'Auftrag starten',exact:true}).isEnabled(),'Qualified server Coding start is unavailable');
 assert(await page.getByText('Enter startet · Umschalt+Enter für eine neue Zeile. Veröffentlichen und Codeausführung sind getrennt.',{exact:true}).isVisible(),'Coding publication/execution boundary missing');
 await page.screenshot({path:'output/playwright/desktop-code/coding-capability.png',fullPage:true,animations:'disabled'});
 entry={...entry,kind:'automation',title:'Lumen tägliche Notiz',definition:{flow:JSON.stringify(plan)},revision:entry.revision+1};trigger={...trigger,entry_revision:entry.revision};
 await page.evaluate(()=>window.wiringFixture.unmount());await page.locator('.lc-page .lc-detail,.lc-coding').waitFor({state:'detached'});
 await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByRole('button',{name:'Zu einem Zeitpunkt',exact:true}).click();
 const dialog=page.getByRole('dialog');await dialog.getByRole('combobox',{name:'Eingabequelle',exact:true}).waitFor();
 assert(await dialog.getByRole('combobox',{name:'Auslöser',exact:true}).locator('option[value=clock]').evaluate(o=>!o.disabled),'Clock trigger disabled');
 assert(await dialog.getByRole('combobox',{name:'Auslöser',exact:true}).locator('option[value=file]').evaluate(o=>!o.disabled),'Qualified file trigger unavailable');
 for(const value of ['project','folder'])assert(await dialog.getByRole('combobox',{name:'Auslöser',exact:true}).locator('option[value='+value+']').evaluate(o=>o.disabled),'Unavailable trigger offered: '+value);
 assert(await dialog.getByText('Projekt- und Ordnerquellen sind hier noch nicht verfügbar. Bestehende Zuordnungen bleiben erhalten.',{exact:true}).isVisible(),'Missing source capability explanation');
 await dialog.getByText('Vorschau wird geladen …',{exact:true}).waitFor({state:'detached'});
 await page.screenshot({path:'output/playwright/desktop-code/source-capability.png',fullPage:true,animations:'disabled'});
 await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await page.getByRole('button',{name:'Bearbeitung beenden',exact:true}).click();
 await page.getByRole('button',{name:'Testlauf',exact:true}).click();
 await page.getByRole('dialog').getByRole('button',{name:'Test starten',exact:true}).click();
 await page.getByRole('button',{name:'Aktivieren',exact:true}).click();
 await page.getByRole('button',{name:'Pausieren',exact:true}).waitFor();assert(trigger.enabled,'Clock activation failed');
 assert(!blocked.length,'Embedded Code escaped its app API: '+JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
 const images=[];for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [320,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow');const path='output/playwright/desktop-code/code-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);}
 entry={...entry,project_id:null};await page.evaluate(()=>window.wiringFixture.unmount());await page.locator('.lc-block-editor').waitFor({state:'detached'});await page.evaluate(()=>window.wiringFixture.library(null));await page.getByRole('button',{name:'Öffnen: Lumen tägliche Notiz',exact:true}).waitFor();
 assert(await page.locator('.lc-row-meta small').nth(1).textContent()==='Ohne Projekt','Unassigned row lost its neutral label');assert(await page.locator('.lc-selection dd').first().textContent()==='Ohne Projekt','Unassigned selection lost its neutral label');
 embedded=false;await page.goto(origin+'/tests/code-wiring.html');entry={...entry,kind:'tool',definition:{prompt:'Prüfe diesen Text.'}};await page.evaluate(e=>window.wiringFixture.library(e),entry);await page.getByRole('textbox',{name:'Name',exact:true}).waitFor();
 for(const path of ['/api/project-collections','/api/routines','/api/services','/api/devices'])assert(calls.some(c=>c.path===path),'Normal browser lost its existing access path: '+path);
 assert(!blocked.length,'Unexpected request: '+JSON.stringify(blocked));
 return {passed:true,apiMocked:true,normalBrowserPreserved:true,qualifiedToolExample:true,qualifiedDirectToolRun:true,toolImages,calls,writes:writes.length,blocked,errors,images};
}
