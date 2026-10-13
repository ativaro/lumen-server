// Use the backend catalogue; synthetic writes test browser state, not database permissions.
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || "")) throw Error("CLI and loopback fixture required");
const catalogue = JSON.parse(fs.readFileSync(".runtime/persona-catalogue.json", "utf8"));
const code = String.raw`async page => {
 const assert=(value,message)=>{if(!value)throw Error(message)};
 let catalogue=CATALOGUE, tasks=[], failSave=false, conflict=false;
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/api/**',async route=>{
  const req=route.request(),p=new URL(req.url()).pathname;let data=[];
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')data={user:{id:'test',name:'Alex',email:'fixture@example.test',csrf:'test',admin:false},workspaces:[{id:'space',title:'Lumen Zuhause',private:true,role:'manager'}]};
  if(p==='/api/health')data={worker:true};
  if(p==='/api/status')data={ready:true};
  if(p==='/api/sync-preferences')data={enabled:false,revision:0,profile:{language:'de',appearance:'system'}};
  if(p==='/api/provider')data={provider:'opencode',model:'',base_url:'',configured:false,has_key:false};
  if(p==='/api/security')data={two_factor:false};
  if(/^\/api\/tasks\/[^/]+\/sources$/.test(p))data={items:[],unavailable:0};
  if(p==='/api/persona'){
   if(req.method()==='PUT'){
    const body=req.postDataJSON();
    if(failSave){failSave=false;return route.fulfill({status:503,json:{detail:'Synthetic save failure'}})}
    if(conflict){conflict=false;catalogue.revision++}
    if(body.revision!==catalogue.revision)return route.fulfill({status:409,json:{detail:'Die Persona wurde inzwischen geändert. Lade den aktuellen Stand und vergleiche deine Änderungen.'}});
    catalogue={...catalogue,profile:body.profile,revision:catalogue.revision+1};
   }
   data=catalogue;
  }
  if(p==='/api/tasks'){
   if(req.method()==='POST'){const body=req.postDataJSON();data={...body,id:'task-'+tasks.length,title:body.prompt,state:'completed',created:new Date().toISOString(),result:'Synthetic answer',error:'',revision:1};data.conversation_id=data.id;data.conversation_title=data.title;tasks.unshift(data)}else data=tasks;
  }
  if(p==='/api/conversations')data={items:tasks,next:null};
  if(p.startsWith('/api/conversations/'))data=tasks.find(task=>p.endsWith(task.conversation_id));
  if(/^\/api\/tasks\/[^/]+$/.test(p))data=tasks.find(task=>p.endsWith(task.id));
  await route.fulfill({json:data});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto('ORIGIN');
 await page.getByRole('button',{name:'Einstellungen',exact:true}).click();await page.locator('.settings-sidebar').getByRole('button',{name:'Persona',exact:true}).click();
 const editor=page.getByRole('region',{name:'Personas',exact:true});
 const presets=editor.getByRole('combobox',{name:'Persönlichkeitsvorlage',exact:true});
 await presets.selectOption('companion');
 await editor.getByText('Persönlich anpassen',{exact:true}).click();
 await editor.getByRole('textbox',{name:'Name der Persona',exact:true}).fill('Lumi');
 await editor.getByRole('textbox',{name:'Dein bevorzugter Name',exact:true}).fill('Alex');
 await editor.getByRole('combobox',{name:'Anrede',exact:true}).selectOption('sie');
 await editor.getByRole('combobox',{name:'Antwortlänge',exact:true}).selectOption('detailed');
 assert((await editor.locator('.persona-preview').textContent()).includes('Alex,'),'Preview did not update');
 await page.evaluate(()=>{window.confirm=()=>false});
 await page.getByRole('button',{name:'Apps',exact:true}).click();
 await presets.waitFor();
 failSave=true;await editor.getByRole('button',{name:'Persönlichkeit übernehmen',exact:true}).click();
 await editor.getByRole('alert').filter({hasText:'Synthetic save failure'}).waitFor();
 assert(await editor.getByRole('textbox',{name:'Name der Persona',exact:true}).inputValue()==='Lumi','Failed save discarded draft');
 await editor.getByRole('button',{name:'Persönlichkeit übernehmen',exact:true}).click();
 await editor.getByRole('status').filter({hasText:'Persönlichkeit gespeichert.'}).waitFor();
 assert(catalogue.profile.name==='Lumi'&&catalogue.profile.address==='sie','Settings not saved');
 for(const width of [320,768,1024,1440]){
  await page.setViewportSize({width,height:1050});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);
  await editor.screenshot({path:'output/playwright/personas-'+width+'.png'});
 }
 await presets.selectOption('professional');
 assert(await editor.getByRole('textbox',{name:'Name der Persona',exact:true}).inputValue()==='Lumi','Preset lost identity');
 assert(await editor.getByRole('combobox',{name:'Antwortlänge',exact:true}).inputValue()==='short','Preset did not apply traits');
 conflict=true;await editor.getByRole('button',{name:'Persönlichkeit übernehmen',exact:true}).click();
 await editor.getByRole('alert').filter({hasText:'Die Persona wurde inzwischen geändert.'}).waitFor();
 assert(await presets.inputValue()==='professional','Conflict lost draft');
 await page.evaluate(()=>{window.confirm=()=>true});
 await editor.getByRole('button',{name:'Aktuellen Stand laden',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.persona-settings select')?.value==='companion');
 await page.locator('.server-nav').getByLabel('Sprache / Language').selectOption('en');
 await editor.getByRole('combobox',{name:'Personality preset',exact:true}).waitFor();
 const englishPresets=editor.getByRole('combobox',{name:'Personality preset',exact:true});
 await englishPresets.selectOption('kate');
 assert((await editor.locator('.persona-preview').textContent()).includes('That is frustrating.'),'Kate preview was not translated');
 assert(await editor.getByRole('textbox',{name:'Persona name',exact:true}).inputValue()==='Lumi','Kate changed the assistant name');
 await editor.getByRole('button',{name:'Apply personality',exact:true}).click();
 await editor.getByRole('status').filter({hasText:'Personality saved.'}).waitFor();
 await page.reload();await page.getByRole('button',{name:'Einstellungen',exact:true}).click();await page.locator('.settings-sidebar').getByRole('button',{name:'Persona',exact:true}).click();
 await presets.waitFor();assert(await presets.inputValue()==='kate','Kate profile was not persisted');
 await page.locator('.server-nav').getByLabel('Sprache / Language').selectOption('de');
 await page.getByRole('button',{name:'Gespräche',exact:true}).click();
 const choice=page.getByRole('combobox',{name:'Persona für dieses Gespräch',exact:true});
 await choice.selectOption('kate');
 await page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true}).fill('Synthetic conversation');
 await page.getByRole('button',{name:'Nachricht senden',exact:true}).click();
 await page.getByRole('paragraph').filter({hasText:/^Synthetic answer$/}).waitFor();
 assert(tasks[0].persona_choice==='kate','Selected persona not submitted');
 await page.waitForFunction(()=>document.querySelector('.persona-picker select')?.value==='kate');
 await page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true}).fill('Synthetic follow-up');
 await page.getByRole('button',{name:'Nachricht senden',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.user-message')?.textContent==='Synthetic follow-up');
 assert(tasks[0].persona_choice==='kate'&&tasks[0].parent_id==='task-0','Follow-up lost persona or parent');
 await page.getByRole('button',{name:'Neues Gespräch',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.persona-picker select')?.value==='');
 await page.getByRole('button',{name:'Einstellungen',exact:true}).click();await page.locator('.settings-sidebar').getByRole('button',{name:'Persona',exact:true}).click();
 await editor.getByRole('button',{name:'Auf Lotse zurücksetzen',exact:true}).click();
 await editor.getByRole('button',{name:'Persönlichkeit übernehmen',exact:true}).click();
 await editor.getByRole('status').filter({hasText:'Persönlichkeit gespeichert.'}).waitFor();
 await page.reload();await page.getByRole('button',{name:'Einstellungen',exact:true}).click();await page.locator('.settings-sidebar').getByRole('button',{name:'Persona',exact:true}).click();
 await presets.waitFor();assert(await presets.inputValue()==='guide','Reset not persistent');
 assert(errors.length===0,errors.join('\n'));
 return 'PASS: presets, live preview, customization, dirty navigation, failed save/conflict preserve draft, save/reload/reset, DE/EN, four widths, chat override/inheritance/new chat, no browser exceptions.';
}`.replace('CATALOGUE',JSON.stringify(catalogue)).replaceAll('ORIGIN',origin);
const result=execFileSync('/bin/bash',[cli,'--session','lumen-personas','run-code',code],{encoding:'utf8'});
if(result.includes('### Error')||!result.includes('"PASS:'))throw Error(result);
console.log(result);
