// Run against the built web UI. Only the server responses are simulated.
async (page, origin) => {
  const check=(value,message)=>{if(!value)throw new Error(message);};
  const id='10000000-0000-4000-8000-000000000001';
  let entry,trigger,acknowledgeCreate,runs=[],creates=0,updates=0,activation=0,conflict=false;
  const errors=[],queries=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname.slice(4),method=req.method(),body=req.postDataJSON();
    const reply=value=>route.fulfill({json:value});
    if(method!=='GET')writes.push([method,path]);
    if(path==='/me')return reply({time_zone:'America/New_York',user:{id:'demo',name:'Demo',csrf:'fixture',admin:false},can_create:true});
    if(path==='/code-library/clock-preview')return reply({next_runs:['2027-01-04T08:00:00Z']});
    if(path==='/code-library/capabilities')return reply({triggers:{manual:{},clock:{}},kinds:{notify:{title:'Mich informieren',group:'Handeln',description:'Mitteilung anzeigen'},ai:{title:'KI befragen',group:'Verarbeiten',description:'Text verarbeiten'}},legacy_version2:{kinds:[]}});
    if(path==='/code-library'&&method==='GET'){
      const kind=url.searchParams.get('kind');queries.push(kind);
      return reply({items:entry&&kind==='automation'?[entry]:[],next:null});
    }
    if(path==='/code-library'&&method==='POST'){
      check(!!url.searchParams.get('operation_id'),'idempotent create');
      creates++;await new Promise(resolve=>{acknowledgeCreate=resolve;});
      entry={...body,id,favorite:false,archived:false,revision:1,last_task:null};
      trigger={entry_id:id,entry_revision:1,enabled:false,revision:1,test_run_id:null};
      return reply(entry);
    }
    if(path==='/code-library/'+id&&method==='GET')return reply(entry);
    if(path==='/code-library/'+id&&method==='PUT'){
      if(conflict)return route.fulfill({status:409,json:{detail:'Eintrag inzwischen geändert. Bitte neu laden.'}});
      check(body.revision===entry.revision&&body.paused_trigger_revision===trigger.revision,'revision bound write');
      updates++;entry={...entry,...body,revision:entry.revision+1};
      trigger={...trigger,entry_revision:entry.revision,revision:trigger.revision+1,enabled:false,test_run_id:null};
      return reply(entry);
    }
    if(path.endsWith('/block-trigger')&&method==='PATCH'){
      check(body.revision===entry.revision&&body.trigger_revision===trigger.revision,'revision bound activation');
      check(!body.enabled||!!trigger.test_run_id,'activation without test');
      activation++;trigger={...trigger,revision:trigger.revision+1,enabled:body.enabled};return reply(trigger);
    }
    if(path.endsWith('/block-trigger'))return reply(trigger);
    if(path.endsWith('/block-preview'))return reply({labels:['Start','Mitteilung'],writes:false});
    if(path.endsWith('/block-runs'))return reply(runs);
    if(path==='/project-collections')return reply({items:[],next_offset:null});
    if(path.includes('stream'))return route.fulfill({contentType:'text/event-stream',body:': ready\n\n'});
    if(path.includes('notifications'))return reply({items:[],unread:0});
    return reply([]);
  });
  const button=(text,root=page)=>root.getByRole('button',{name:text,exact:true});
  const nav=page.getByRole('navigation',{name:'Sammlungsbereiche'});
  const editor=page.locator('.lc-living-editor');
  const sentence=async()=>(await editor.locator('.ls-prose').innerText()).replace(/\s+/g,' ');
  // The sentence is one sentence: each language puts its parts where they belong.
  await page.goto(origin+'/?app=code');
  await page.evaluate(()=>localStorage.setItem('lumen-language','en'));
  await page.reload();
  await button('Create automation').click();
  await editor.waitFor();
  check((await sentence()).startsWith('On demand, Lumen should use the supplied text and notify me.'),'English sentence: '+await sentence());
  await page.screenshot({path:'output/playwright/sentence-en.png'});
  await page.evaluate(()=>localStorage.setItem('lumen-language','de'));
  await page.goto(origin+'/?app=code');
  await button('Automation erstellen').click();
  await editor.waitFor();
  check((await sentence()).startsWith('Auf Knopfdruck soll Lumen den eingegebenen Text verwenden und mir Bescheid geben.'),'German sentence: '+await sentence());
  check((await nav.getByRole('button').allTextContents()).join('|')==='Werkzeuge|Automationen|Code-Projekte|Eigene Dienste ','side navigation');
  await button('Routinen').waitFor();
  check(creates===0,'opening editor must not create an empty entry');
  await editor.locator('.ls-example select').selectOption('miss');
  await editor.getByText('Dieser Ablauf würde nicht starten.').waitFor();
  await editor.locator('.ls-example select').selectOption('match');
  await button('Zweck ergänzen',editor).click();
  const why=editor.getByRole('textbox',{name:'Warum soll Lumen das tun?'});
  await why.fill('ich rechtzeitig reagieren kann');
  await page.waitForTimeout(700);
  check(!!acknowledgeCreate,'first save was sent');
  await why.fill('mein Team informiert ist');
  acknowledgeCreate();
  await editor.getByText('Pausiert · Gespeichert',{exact:true}).waitFor();
  check(creates===1&&updates===1&&entry.description==='mein Team informiert ist','edits during save survived');
  check((await sentence()).includes('mir Bescheid geben, damit mein Team informiert ist.'),'purpose in the sentence: '+await sentence());
  await button('mir Bescheid geben',editor).click();
  const dialog=page.locator('.ls-dialog[open]');
  const search=dialog.getByRole('searchbox');await search.fill('Zusammenfassen');
  await dialog.getByRole('button',{name:/Zusammenfassen/i}).first().click();
  await button('Übernehmen',dialog).click();
  await editor.getByText('Pausiert · Gespeichert',{exact:true}).waitFor();
  check(JSON.parse(entry.definition.flow).nodes[1].kind==='ai','catalog action persisted');
  await button('Testlauf',editor).click();
  await page.getByRole('dialog',{name:'Testlauf prüfen'}).waitFor();
  check(!writes.some(([,path])=>path.endsWith('/block-runs')||path.endsWith('/block-trigger')),'example and preview had no effects');
  await button('Zurück',page.getByRole('dialog',{name:'Testlauf prüfen'})).click();
  await button('Zum Satz').click();
  await Promise.all([page.waitForRequest(req=>new URL(req.url()).searchParams.get('kind')==='tool'),button('Werkzeuge',nav).click()]);
  await page.getByRole('heading',{name:'Werkzeuge',exact:true}).waitFor();await page.getByRole('heading',{name:'Hier beginnt deine Sammlung'}).waitFor();
  await button('Automationen',nav).click();await page.locator('[data-select-entry]').first().click();
  await editor.getByText('Pausiert · Gespeichert',{exact:true}).waitFor();
  check(await button('mein Team informiert ist',editor).isVisible(),'persisted purpose reopened');
  await editor.locator('.lc-create-context summary').click();
  const name=editor.getByRole('textbox',{name:'Name',exact:true});
  conflict=true;await name.fill('Eigene Änderung');
  await editor.getByRole('alert').waitFor();
  check(await name.inputValue()==='Eigene Änderung'&&entry.title!=='Eigene Änderung','conflict preserved input');
  conflict=false;await button('Erneut versuchen',editor).click();await editor.getByText('Pausiert · Gespeichert',{exact:true}).waitFor();
  check(entry.title==='Eigene Änderung','explicit retry');
  for(const width of [1080,768,390,320]){
    await page.setViewportSize({width,height:940});
    check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page overflow at '+width);
    if(width<700)check(await page.getByRole('combobox',{name:'Sammlungsbereiche'}).isVisible(),'mobile navigation');
  }
  // Reopen a previously tested, timed workflow and explicitly activate it.
  await page.setViewportSize({width:1080,height:940});await button('Automationen',nav).click();
  const plan=JSON.parse(entry.definition.flow);
  plan.nodes[0].config=JSON.stringify({kind:'text',text:'',trigger:{kind:'clock',clock:{kind:'daily',time:'09:00',date:'2026-11-19',days:[0],month_day:1,minutes:60}}});
  entry.definition.flow=JSON.stringify(plan);trigger.test_run_id='tested';
  await page.locator('[data-select-entry]').first().click();
  await button('Aktivieren',editor).click();await button('Pausieren',editor).waitFor();
  check(!await button('mein Team informiert ist',editor).isEnabled(),'active flow read only');
  await button('Pausieren',editor).click();await button('Aktivieren',editor).waitFor();
  check(activation===2&&queries.includes('tool')&&errors.length===0,'navigation and explicit activation: '+JSON.stringify({activation,queries,errors}));
  await editor.getByRole('button',{name:/Auslöser · Jeden Tag/}).click();
  check(await page.getByLabel('Zeitzone',{exact:true}).inputValue()==='Europe/Zurich','Old clock moved to the account zone');
  await button('Übernehmen').click();
  await editor.locator('.lc-create-context summary').click();
  await name.fill('Old clock');
  await editor.getByText('Pausiert · Gespeichert',{exact:true}).waitFor();
  check(entry.definition.flow===JSON.stringify(plan),'Renaming rewrote the saved clock');
  // A run that waits for her says so on the automation and leads to the card.
  const card='20000000-0000-4000-8000-000000000002';
  runs=[{id,state:'running',cursor:1,value:{steps:[{state:'completed'},{state:'waiting_approval',waiting:card}]}}];
  await button('Automationen',nav).click();await page.locator('[data-select-entry]').first().click();
  const allow=editor.getByRole('link',{name:'Ansehen und erlauben'});await allow.waitFor();
  check((await allow.getAttribute('href')).includes('task='+card),'the waiting run leads to its card');
  for(const width of [1080,390]){
    await page.setViewportSize({width,height:940});
    check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow of the waiting run at '+width);
    await page.screenshot({path:`output/playwright/waiting-${width}.png`});
  }
  // With a condition and two actions the English sentence is still one sentence in its own order.
  const long=JSON.parse(entry.definition.flow),row=(n,kind,title,config='')=>({id:String(n).repeat(32),kind,title,config});
  long.nodes=[long.nodes[0],row(7,'condition','Bedingung prüfen',JSON.stringify({field:'text',op:'contains',value:'offer'})),row(8,'ai','Zusammenfassen'),row(9,'notify','Mich informieren')];
  entry={...entry,description:'my team is informed',definition:{flow:JSON.stringify(long)}};trigger.enabled=false;
  await page.evaluate(()=>localStorage.setItem('lumen-language','en'));
  await page.goto(origin+'/?app=code');
  await page.locator('[data-select-entry]').first().click();await editor.locator('.ls-prose').waitFor();
  const english=await sentence();
  check(/^Every day at .*, Lumen should use the supplied text and summarize and then notify me, only if .*offer.*, so that my team is informed\./.test(english),'English long sentence: '+english);
  // A condition on the weekday names its zone where that is not the browser's: the remembered one, else the old one.
  const here=await page.evaluate(()=>Intl.DateTimeFormat().resolvedOptions().timeZone),away=here==='Asia/Kolkata'?'Asia/Tokyo':'Asia/Kolkata';
  const said=editor.getByText('Time and weekday in conditions are read in the');
  long.nodes[1].config=JSON.stringify({field:'weekday',op:'equals',value:0});
  const mail={kind:'message',text:'',trigger:{kind:'message',account_id:id,mailbox:'INBOX',sender:''}};
  for(const [own,source,zone] of [[away,{kind:'text',text:''},away],[here,{kind:'text',text:''},''],[null,mail,here==='UTC'?'':'UTC']]){
    long.nodes[0].config=JSON.stringify(source);
    entry={...entry,condition_zone:own,definition:{flow:JSON.stringify(long)}};
    await page.goto(origin+'/?app=code');
    await page.locator('[data-select-entry]').first().click();await editor.locator('.ls-prose').waitFor();
    if(zone){await said.filter({hasText:' '+zone+' time zone.'}).waitFor();await page.screenshot({path:`output/playwright/condition-zone-${own||'old'}.png`.replace('Asia/',''),fullPage:true});}
    else check(await said.count()===0,'the browser zone is not named');
  }
  return {creates,updates,activation,errors};
}
