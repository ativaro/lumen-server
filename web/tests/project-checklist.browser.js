async page=>{
  await page.unrouteAll({behavior:"wait"});page.removeAllListeners("dialog");page.removeAllListeners("pageerror");
  page.setDefaultTimeout(10000);
  const assert=(yes,message)=>{if(!yes)throw Error(message);};
  const root='/api/project-collections/10000000-0000-4000-8000-000000000001';
  const project={id:root.split('/').at(-1),title:'Renovierung Küche',notes:'Von den ersten Ideen bis zur fertigen Küche.',role:'manager',revision:1,archived:false};
  const action={id:'20000000-0000-4000-8000-000000000001',title:'Angebote vergleichen',kind:'tool',description:'Preis, Lieferzeit und Montage gegenüberstellen.',revision:1,available:true};
  const rows=[['Angebote der Küchenstudios vergleichen','Preis, Lieferzeit und Montage vergleichen. Offene Fragen für den nächsten Termin festhalten.'],['Maße an Küchenstudio senden','Fenster, Wasseranschluss und Steckdosen einzeichnen.'],['Fliesenmuster gemeinsam aussuchen','Die beiden Muster bei Tageslicht ansehen.'],['Termin für das Aufmaß bestätigen','Dienstag, 10:00 Uhr.']].map(([title,notes],i)=>({id:'30000000-0000-4000-8000-00000000000'+i,project_id:project.id,title,notes,done:i===3,due:null,archived:false,revision:1,created:'2026-10-23T08:00:00Z',updated:'2026-10-23T08:00:00Z',code_entry_id:i===0?action.id:null,code_revision:i===0?1:null,action:i===0?action:null,reminder:null,last_action:null}));
  const errors=[],writes=[],screens=[];let runCount=0,runReads=0,failNextSave=false;
  page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();let data=[];
    if(method!=='GET')writes.push({path,body:req.postDataJSON()});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': synthetic\n\n'});
    if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'project-tasks@test.invalid',csrf:'fixture',admin:true},can_create:true};
    if(path==='/api/conversations')data={items:[],next:null};
    if(path==='/api/chats/linked')data={places:[],chats:[],names:{}};
    if(path===root+'/question-sources')data={project,items:[],next_offset:null};
    if(path===root+'/conversations')data={items:[],next_offset:null};
    if(path==='/api/notifications')data={items:[],next:null,unread:0};
    if(path==='/api/sync-preferences')data={enabled:false,revision:1,profile:{}};
    if(path==='/api/project-collections')data={items:[project],next_offset:null};
    if(path===root)data={project,links:rows.filter(t=>!t.archived).map(t=>({created:t.created,kind:'project_task',resource_id:t.id,available:true,resource:{id:t.id,title:t.title,kind:'manual',done:t.done,revision:t.revision}})),next_offset:null};
    if(path===root+'/tasks'){
      if(method==='GET')data={items:rows.filter(t=>t.archived===(url.searchParams.get('trashed')==='true'))};
      else{const b=req.postDataJSON(),t={...rows[1],...b,done:false,notes:'',due:null,code_entry_id:null,code_revision:null,action:null,reminder:null,last_action:null,revision:1};rows.push(t);project.revision++;data=t;}
    }
    if(path===root+'/tasks/actions')data={items:[action],next:null};
    const t=rows.find(t=>path.startsWith(root+'/tasks/'+t.id));
    if(t){
      const tail=path.slice((root+'/tasks/'+t.id).length),b=method==='GET'?{}:req.postDataJSON();
      if(method==='GET'&&tail==='')data=t;
      if(method==='PUT'&&tail===''){
        if(failNextSave||b.revision!==t.revision){failNextSave=false;return route.fulfill({status:409,json:{detail:'Aufgabe inzwischen geändert. Bitte neu laden.'}});}
        Object.assign(t,b,{revision:t.revision+1,action:b.code_entry_id?{...action}:null});data=t;
      }
      if(tail==='/archive'){Object.assign(t,{archived:b.archived,revision:t.revision+1});data=t;}
      if(tail==='/reminder'){t.reminder=b.due?{due:b.due,phone:b.phone,revision:(t.reminder?.revision??0)+1}:null;data=t;}
      if(tail==='/action/preview')data={title:action.title,kind:'tool',labels:['Vergleiche Preis, Lieferzeit und Montage.'],input:t.title+'\n\n'+t.notes};
      if(tail==='/action'){
        if(method==='POST'){runCount++;runReads=0;t.last_action={kind:'task',id:'40000000-0000-4000-8000-000000000001',entry_id:action.id};}
        else runReads++;
        // Its model takes nothing at first, then the result is there.
        data={kind:'task',run:{id:'40000000-0000-4000-8000-000000000001',revision:1,...runReads>1?{state:'completed',result:'Studio Nord: Montage enthalten.\n\nStudio Süd: Montage zusätzlich.'}:{state:'running',result:'',engine_trace:{provider:{state:'waiting',until:'2099-01-01T10:00:00Z',quote:'Overloaded'}}}}};
      }
    }
    await route.fulfill({json:structuredClone(data)});
  });
  await page.setViewportSize({width:1440,height:1100});
  await page.goto('http://127.0.0.1:18687/?app=projects&project='+project.id);
  await page.locator('.lpj-tabs').getByRole('button',{name:'Aufgaben',exact:true}).click();
  await page.getByRole('region',{name:'Projektaufgaben',exact:true}).waitFor();
  assert(await page.getByRole('button',{name:'Planung und Projektmaterial',exact:true}).count()===0,'Old planner entry remains');
  const detail=page.getByRole('complementary',{name:'Aufgabe bearbeiten'});
  await detail.getByRole('textbox',{name:'Titel',exact:true}).waitFor();
  assert(await detail.getByRole('textbox',{name:'Titel',exact:true}).inputValue()===rows[0].title,'Task click did not stay local');
  for(const theme of ['graphite','glass','atelier','midnight']){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await page.evaluate(()=>document.fonts.ready);
    assert(await page.evaluate(()=>document.fonts.check('14px "DM Sans"')),'Product font missing');
    await page.screenshot({path:'output/playwright/project-checklist-'+theme+'.png',animations:'disabled',fullPage:true});screens.push(theme);
  }
  await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
  await detail.getByRole('textbox',{name:'Notiz',exact:true}).fill('test\n\n\n\ntest1');
  await detail.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('.lpt-footer')?.textContent?.includes('Ungespeicherte'));
  assert(rows[0].notes==='test\n\n\n\ntest1','Blank lines were lost');
  await detail.getByRole('combobox',{name:'Erinnerung',exact:true}).selectOption('custom');
  await detail.getByLabel('Datum und Uhrzeit',{exact:true}).fill('2026-11-01T10:30');
  await detail.getByRole('checkbox',{name:/Auch auf dem Handy/}).check();
  await detail.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('.lpt-footer')?.textContent?.includes('Ungespeicherte'));
  assert(rows[0].reminder?.phone===true&&runCount===0,'Reminder started Code or lost mobile choice');
  await detail.getByRole('button',{name:'Werkzeug starten',exact:true}).click();
  const review=page.getByRole('dialog',{name:'Code-Aktion starten',exact:true});await review.waitFor();
  assert(runCount===0,'Preview executed Code');
  await review.getByRole('button',{name:'Ausführen',exact:true}).click();
  await detail.getByText(/Aufgabe weiterhin offen/).waitFor();
  await detail.locator('.provider-note').getByText('Wartet auf das Modell. Nächster Versuch:',{exact:false}).waitFor({timeout:5000});
  await detail.locator('.provider-note').waitFor({state:'detached'});
  assert(runCount===1&&!rows[0].done,'Execution completed the human to-do');
  await detail.getByRole('checkbox',{name:'Als erledigt markieren',exact:true}).check();
  assert(rows[0].done,'Checkbox did not persist');
  await detail.getByRole('checkbox',{name:'Erledigt',exact:true}).uncheck();
  await page.getByRole('textbox',{name:'Neue Aufgabe',exact:true}).fill('Arbeitsplatte auswählen');
  await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.lpt-title textarea')?.value==='Arbeitsplatte auswählen');
  await detail.getByRole('button',{name:'Werkzeug oder Automation verknüpfen',exact:true}).click();
  const chooser=page.getByRole('dialog',{name:'Code-Aktion verknüpfen',exact:true});
  await chooser.getByRole('button',{name:/Angebote vergleichen/}).click();
  await detail.getByRole('button',{name:'Werkzeug starten',exact:true}).waitFor();
  assert(runCount===1,'Linking automatically ran Code');
  await detail.getByRole('textbox',{name:'Notiz',exact:true}).fill('Nicht verlieren');failNextSave=true;
  await detail.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'Aufgabe inzwischen geändert.'}).waitFor();
  assert(await detail.getByRole('textbox',{name:'Notiz',exact:true}).inputValue()==='Nicht verlieren','Conflict discarded draft');
  await page.getByRole('button',{name:'Aktuelle Fassung laden',exact:true}).click();
  await detail.getByRole('button',{name:'In Papierkorb',exact:true}).click();
  await page.getByRole('button',{name:'Zurücknehmen',exact:true}).click();
  assert(rows.find(t=>t.title==='Arbeitsplatte auswählen')?.archived===false,'Trash undo failed');
  for(const width of [1024,736,390,320]){
    await page.setViewportSize({width,height:1100});
    if(width<=760&&await detail.isVisible())await detail.getByRole('button',{name:'Zur Liste',exact:true}).click();
    await page.locator('.lpt-row-body').first().click();
    const overflow=await page.evaluate(()=>({document:document.documentElement.scrollWidth>innerWidth+1,controls:[...document.querySelectorAll('.lpt button,.lpt input,.lpt select,.lpt textarea')].filter(e=>e.getClientRects().length&&e.getBoundingClientRect().right>innerWidth+1).map(e=>e.textContent)}));
    assert(!overflow.document&&!overflow.controls.length,'Clipped controls at '+width+': '+JSON.stringify(overflow));
    await page.screenshot({path:'output/playwright/project-checklist-'+width+'.png',animations:'disabled',fullPage:true});
    if(width<=760){await detail.getByRole('button',{name:'Zur Liste',exact:true}).click();assert(await page.locator('.lpt-list').isVisible(),'Back to task list failed');}
  }
  assert(errors.length===0,'JavaScript errors: '+errors.join('\n'));
  assert(new URL(page.url()).searchParams.get('app')==='projects','Task navigated to the global job system');
  return {passed:true,runCount,writes:writes.length,screens,errors};
}
