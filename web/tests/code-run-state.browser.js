async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private synthetic fixture only');
 const checks=[],errors=[],requests=[];
 const assert=(value,label)=>{checks.push({label,passed:!!value});if(!value)throw Error(label);};
 page.on('pageerror',error=>errors.push(error.message));
 const id='10000000-0000-4000-8000-000000000001';
 const plan={version:3,nodes:[{id:'1'.repeat(32),kind:'manual',title:'Text übernehmen',config:JSON.stringify({kind:'text',text:'Synthetische Eingabe'})},{id:'2'.repeat(32),kind:'delay',title:'Prüfung abwarten',config:'0'},{id:'3'.repeat(32),kind:'delay',title:'Ergebnis bereitstellen',config:'0'}]};
 const entry={id,kind:'automation',title:'Status eines gespeicherten Durchlaufs',description:'',definition:{flow:JSON.stringify(plan)},project_id:null,favorite:false,archived:false,revision:1,last_task:null};
 const steps=['completed','running','pending'].map((state,i)=>({state,input:'Eingabe '+i,output:i===0?'Gespeichertes Ergebnis':'',error:'',task_id:null}));
 // A step whose model takes nothing for now says why, from its task.
 let run={id:'status-run',revision:1,entry_revision:1,state:'running',cursor:1,testing:true,value:{plan,text:'',steps},step_task:{state:'running',engine_trace:{provider:{state:'waiting',until:'2099-01-01T10:00:00Z',quote:'Overloaded'}}}};
 const receipt=JSON.stringify(steps);
 await page.route('**/api/**',route=>{
  const req=route.request(),path=new URL(req.url()).pathname;
  requests.push({path,method:req.method(),body:req.postDataJSON()});
  if(path==='/api/code-library/content/preview')return route.fulfill({json:{groups:req.postDataJSON().blocks.map(b=>({kind:b.kind,items:[]})),projects:{},writes:false}});
  if(path==='/api/code-library/capabilities')return route.fulfill({json:{kinds:{delay:{title:'Warten',group:'Steuern',description:'Warten'}},triggers:{manual:{}},legacy_version2:{kinds:[]}}});
  if(path.endsWith('/block-runs/'+run.id)){
   const body=req.postDataJSON();assert(body.revision===run.revision,'Run action keeps its revision');
   delete run.step_task;
   run={...run,revision:run.revision+1,state:body.action==='pause'?'paused':'cancelled'};
   return route.fulfill({json:run});
  }
  if(path.endsWith('/block-runs'))return route.fulfill({json:[run]});
  if(path.endsWith('/block-trigger'))return route.fulfill({json:{entry_id:id,entry_revision:entry.revision,revision:1,enabled:false,test_run_id:null,next_run:null,error:'',daily_budget:480000000,max_parallel:1}});
  return route.fulfill({json:entry});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto(origin+'/tests/code-wiring.html');
 await page.waitForFunction(()=>!!window.wiringFixture);
 await page.evaluate(entry=>window.wiringFixture.entry(entry),entry);
 const editor=page.locator('.lc-block-editor'),rows=editor.locator('.lc-block-results>li');
 const status=editor.locator('.lc-block-run > p[role="status"]');
 await editor.getByRole('tab',{name:'Test & Ergebnis',exact:true}).click();
 const labels=()=>rows.locator(':scope > p').allTextContents();
 await rows.nth(2).waitFor();
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Läuft','Wartet']),'Active run preserves completed, running and pending labels');
 const why=await editor.locator('.lc-block-run .provider-note').textContent({timeout:5000}).catch(()=>'');
 assert(why.includes('Wartet auf das Modell. Nächster Versuch:')&&why.includes('Overloaded'),'A waiting model step says why: '+why);
 await editor.getByRole('button',{name:'Pausieren',exact:true}).click();
 await status.getByText('Pausiert',{exact:true}).waitFor();
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Pausiert','Wartet']),'Paused run does not report an active step as running');
 await editor.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await status.getByText('Abgebrochen',{exact:true}).waitFor();
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Abgebrochen','Abgebrochen']),'Cancelled run does not report running or waiting steps');
 assert(JSON.stringify(run.value.steps)===receipt,'Pause and cancellation preserve stored step receipts');
 for(let i=0;i<steps.length;i++){
  await rows.nth(i).locator('summary').click();
  assert(await rows.nth(i).locator('pre').nth(0).textContent()===steps[i].input&&await rows.nth(i).locator('pre').nth(1).textContent()===steps[i].output,'Step '+i+' keeps original input and output');
 }
 const show=async (state,states)=>{
  entry.revision++;run={...run,state,entry_revision:entry.revision,value:{...run.value,steps:states.map((state,i)=>({...steps[i],state}))}};
  await page.evaluate(entry=>window.wiringFixture.entry(entry),entry);
  await editor.getByRole('tab',{name:'Test & Ergebnis',exact:true}).click();await status.filter({hasText:'Version '+entry.revision}).waitFor();await rows.nth(2).waitFor();
 };
 await show('cancelled',['completed','failed','skipped']);
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Fehlgeschlagen','Übersprungen']),'Cancelled run preserves completed, failed and skipped receipts');
 await show('cancelled',['completed','waiting_approval','pending']);
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Abgebrochen','Abgebrochen']),'Cancelled approval no longer asks for confirmation');
 await show('completed',['completed','completed','skipped']);
 assert(JSON.stringify(await labels())===JSON.stringify(['Abgeschlossen','Abgeschlossen','Übersprungen']),'Completed run labels remain unchanged');
 await show('cancelled',['completed','running','pending']);
 for(const theme of ['graphite','atelier']){
  await page.getByRole('combobox',{name:'Theme',exact:true}).selectOption(theme);
  for(const width of [390,1440]){
   await page.setViewportSize({width,height:1000});
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal clipping at '+theme+' '+width);
   await page.evaluate(async()=>{await document.fonts.ready;getComputedStyle(document.querySelector('.lc-block-results')).color;await Promise.allSettled(document.getAnimations().filter(a=>Number.isFinite(a.effect?.getComputedTiming().endTime)).map(a=>a.finished));});
   await page.screenshot({path:'output/playwright/run-cancelled-'+theme+'-'+width+'.png',fullPage:true});
  }
 }
 await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
 await rows.getByText('Completed',{exact:true}).waitFor();
 assert(JSON.stringify(await labels())===JSON.stringify(['Completed','Cancelled','Cancelled']),'Cancelled step labels reuse existing English translations');
 assert(requests.filter(request=>request.method!=='GET'&&request.path!=='/api/code-library/content/preview').length===2,'Rendering causes no additional writes');
 assert(errors.length===0,'No component runtime errors');
 return {passed:true,checks,errors,requests};
}
