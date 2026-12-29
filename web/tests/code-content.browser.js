async page=>{
 const base='http://127.0.0.1:18794';if(new URL(page.url()).origin!==base)throw Error('Synthetic local fixture only');
 const dir='output/playwright/automation-content';
 await page.waitForFunction(()=>window.codeCapabilities);const capabilities=await page.evaluate(()=>window.codeCapabilities);
 const assert=(v,label)=>{if(!v)throw Error(label);},errors=[],checks=[];
 page.on('pageerror',e=>errors.push(e.message));
 const id=n=>'10000000-0000-4000-8000-'+String(n).padStart(12,'0'),pid=id(1);
 const tasks=[{id:id(2),title:'Budget mit Küchenstudio abstimmen',state:'open',due:'2026-10-26'},{id:id(3),title:'Steckdosenplan freigeben',state:'open',due:'2026-10-29'},{id:id(4),title:'Fronten auswählen',state:'open',due:'2026-11-10'}];
 const conv=[{id:id(5),title:'Planung mit Küchenstudio'},{id:id(6),title:'Budget und Geräte'}];
 const sources=[{id:id(7),kind:'file',title:'Angebot Küchenstudio.pdf',eligible:true},{id:id(8),kind:'note',title:'Wünsche & Maße',eligible:true},{id:id(9),kind:'url',title:'Gerätevergleich',eligible:true}];
 const makePreview=blocks=>({groups:blocks.map(b=>({kind:b.kind,project_id:b.project_id||null,items:b.kind==='tasks'?tasks.filter(t=>b.scope==='selected'?b.ids.includes(t.id):b.scope==='open'||t.due<='2026-10-30'):b.kind==='conversations'?conv.filter(c=>b.ids.includes(c.id)):b.kind==='sources'?sources.filter(s=>b.refs.some(r=>r.id===s.id)):b.kind==='changes'?[tasks[0],conv[0],sources[0]]:[{id:'text',title:'Eigener Text'}]})),projects:{[pid]:{title:'Renovierung Küche',revision:4}},since:null,until:'2026-10-23T07:40:00Z',writes:false});
 let deny=false,slow=false;const previews=[];
 await page.route(base+'/api/**',async route=>{
  const req=route.request(),url=new URL(req.url());let data;
  if(url.pathname==='/api/code-library/capabilities')data=capabilities;
  else if(url.pathname==='/api/code-library/content/catalog'){
   const kind=url.searchParams.get('kind');data={items:kind==='projects'?[{id:pid,title:'Renovierung Küche',revision:4}]:kind==='tasks'?tasks:kind==='conversations'?conv:sources,next_offset:null};
  }else if(url.pathname==='/api/code-library/content/preview'){
   previews.push(req.postDataJSON());if(slow)await new Promise(r=>setTimeout(r,250));
   if(deny)return route.fulfill({status:403,contentType:'application/json',body:JSON.stringify({detail:'Diese Quelle ist nicht mehr für Lumen freigegeben.'})});
   data=makePreview(req.postDataJSON().blocks);
  }else if(url.pathname==='/api/project-collections/'+pid)data={project:{id:pid,revision:7}};
  else if(url.pathname==='/api/code-library/clock-preview')data={next_runs:['2026-10-26T08:00:00Z']};
  else throw Error('Unexpected fixture request '+url.pathname);
  return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)}).catch(()=>{});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.reload();await page.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).waitFor();
 const clock={kind:'weekly',time:'09:00',date:'2026-10-23',days:[0],month_day:1,minutes:60};
 const makePlan=blocks=>({version:3,nodes:[{id:'1'.repeat(32),kind:'manual',title:'Start',config:JSON.stringify({kind:'text',text:'',blocks,trigger:{kind:'clock',clock,timezone:'Europe/Zurich'}})},{id:'2'.repeat(32),kind:'ai',title:'Zusammenfassen',config:'Fasse den Inhalt zusammen.'},{id:'3'.repeat(32),kind:'notify',title:'Mich informieren',config:''}]});
 const initial=[{kind:'tasks',project_id:pid,scope:'due',ids:[]},{kind:'conversations',project_id:pid,scope:'new',ids:[id(5)]}];
 await page.evaluate(p=>window.sentenceFixture.reset(p),makePlan(initial));
 const root=page.locator('.ls-builder'),picker=page.locator('.lcc-picker'),plan=()=>page.evaluate(()=>window.sentenceFixture.value());
 const click=name=>page.getByRole('button',{name,exact:true}).click();
 await page.getByText('2 Aufgaben · Budget mit Küchenstudio abstimmen · Steckdosenplan freigeben',{exact:true}).waitFor();
 assert(await root.locator('.lcc-block').count()===2,'initial concrete blocks');
 assert((await root.locator('.ls-flat-summary').innerText()).includes('verwenden und anschließend Zusammenfassen und danach dich informieren'),'sentence describes real actions rather than notification titles');
 await click('Aufgaben mit naher Frist');await click('Einzelne auswählen');await picker.getByRole('checkbox',{name:/Fronten auswählen/}).check();await picker.getByRole('button',{name:'Änderungen übernehmen',exact:true}).click();await picker.waitFor({state:'hidden'});
 assert(JSON.parse((await plan()).nodes[0].config).blocks[0].ids[0]===id(4),'exact task persisted in plan');
 await click('Neue Gesprächsbeiträge');await click('Ganzer Verlauf');await picker.getByRole('checkbox',{name:/Planung mit Küchenstudio/}).uncheck();await picker.getByRole('checkbox',{name:/Budget und Geräte/}).check();await picker.getByRole('button',{name:'Änderungen übernehmen',exact:true}).click();await picker.waitFor({state:'hidden'});
 assert(JSON.parse((await plan()).nodes[0].config).blocks[1].scope==='all','conversation scope persisted');
 await click('Inhalt hinzufügen');await picker.getByRole('button',{name:/Quellen Dateien/}).click();assert(await picker.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).isDisabled(),'no empty source selection');
 await picker.getByRole('checkbox',{name:/Angebot Küchenstudio.pdf/}).check();await picker.getByRole('checkbox',{name:/Wünsche & Maße/}).check();await picker.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).click();await picker.waitFor({state:'hidden'});
 assert(JSON.parse((await plan()).nodes[0].config).blocks[2].refs.length===2,'two concrete sources combined');
 const before=JSON.stringify(await plan());await click('Ausgewählte Quellen');await picker.getByRole('checkbox',{name:/Gerätevergleich/}).check();await picker.getByRole('button',{name:'Abbrechen',exact:true}).click();assert(JSON.stringify(await plan())===before,'cancel preserves source selection');
 await click('Inhalt hinzufügen');await picker.getByRole('button',{name:/Eigener Text Eine feste/}).click();await picker.getByRole('textbox',{name:'Text für Lumen',exact:true}).fill('Zuerst Budget und Termine.');slow=true;await picker.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).click();await picker.getByRole('button',{name:'Abbrechen',exact:true}).click();await page.waitForTimeout(350);slow=false;assert(JSON.stringify(await plan())===before,'cancelled asynchronous apply cannot alter plan');
 await click('Inhalt hinzufügen');await picker.getByRole('button',{name:/Quellen Dateien/}).click();await picker.getByRole('checkbox',{name:/Angebot Küchenstudio.pdf/}).check();deny=true;await picker.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).click();await picker.getByRole('alert').waitFor();assert(JSON.stringify(await plan())===before,'revoked capability blocks adoption');deny=false;await picker.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await click('Bedingung ergänzen');const dialog=page.getByRole('dialog');await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();await dialog.waitFor({state:'hidden'});
 assert((await plan()).nodes.map(n=>n.kind).join(',')==='manual,condition,ai,notify','optional condition executes before actions');
 await click('Nach oben: Mich informieren');assert((await plan()).nodes.map(n=>n.kind).join(',')==='manual,condition,notify,ai','reorder keeps start, content and condition');
 await click('Entfernen: Mich informieren');assert((await plan()).nodes[0].kind==='manual'&&(await plan()).nodes[1].kind==='condition','remove does not delete unrelated blocks');
 await click('Inhalt hinzufügen');await picker.getByRole('button',{name:/Eigener Text Eine feste/}).click();await picker.getByRole('textbox',{name:'Text für Lumen',exact:true}).fill('Neue Auswahl');slow=true;await picker.getByRole('button',{name:'Inhalt hinzufügen',exact:true}).click();await click('Entfernen: Zusammenfassen');await picker.getByRole('alert').waitFor();slow=false;assert(!(await plan()).nodes.some(n=>n.kind==='ai'),'late apply cannot restore removed action');await picker.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await page.evaluate(p=>{window.sentenceFixture.previewContext({entryId:p.id,revision:4,dirty:false});window.sentenceFixture.reset(p.plan);},{id:pid,plan:makePlan(initial)});await page.waitForTimeout(350);assert(previews.at(-1).revision===4,'saved preview uses saved successful baseline');
 await page.evaluate(()=>window.sentenceFixture.previewContext({entryId:'10000000-0000-4000-8000-000000000001',revision:4,dirty:true}));await page.waitForTimeout(350);assert(!previews.at(-1).entry_id,'dirty preview starts at the new revision baseline');
 const zoned=makePlan(initial);zoned.nodes[0].config=JSON.stringify({...JSON.parse(zoned.nodes[0].config),trigger:{kind:'clock',clock,timezone:'Pacific/Honolulu'}});await page.evaluate(p=>window.sentenceFixture.reset(p),zoned);await page.waitForTimeout(350);assert(previews.at(-1).timezone==='Pacific/Honolulu','timezone change refreshes preview');
 // Without a schedule the day is read in the zone the entry remembers, before it did in Zurich, as the run reads it.
 const untimed=makePlan(initial);untimed.nodes[0].config=JSON.stringify({...JSON.parse(untimed.nodes[0].config),trigger:undefined});
 for(const [zone,read] of [['Asia/Kolkata','Asia/Kolkata'],[null,'Europe/Zurich']]){await page.evaluate(([zone,p])=>{window.sentenceFixture.previewContext({zone});window.sentenceFixture.reset(p);},[zone,untimed]);await page.waitForTimeout(350);assert(previews.at(-1).timezone===read,'preview zone without schedule '+read+' was '+previews.at(-1).timezone);}
 await page.evaluate(()=>window.sentenceFixture.previewContext({dirty:true}));await page.evaluate(p=>window.sentenceFixture.reset(p),zoned);await page.waitForTimeout(350);
 await root.locator('.ls-trigger-actions').getByRole('button').first().click();await dialog.getByRole('combobox',{name:'Auslöser',exact:true}).selectOption('project');await dialog.getByRole('combobox',{name:'Zielprojekt',exact:true}).selectOption(pid);await dialog.getByText('Ausgewählte Projektfassung: 7',{exact:false}).waitFor();await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();assert(JSON.parse((await plan()).nodes[0].config).revision===7,'project selection adopts current revision');await page.evaluate(()=>window.sentenceFixture.previewContext({}));
 await page.evaluate(p=>window.sentenceFixture.reset(p),makePlan(initial));await page.getByText('2 Aufgaben · Budget mit Küchenstudio abstimmen · Steckdosenplan freigeben',{exact:true}).waitFor();
 const inspect=async(theme,width,opened)=>{
  await page.getByRole('combobox',{name:'Theme',exact:true}).selectOption(theme);await page.setViewportSize({width,height:2400});await page.evaluate(async()=>{await document.fonts.ready;await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));});
  const m=await root.evaluate(el=>({width:innerWidth,overflow:document.documentElement.scrollWidth>innerWidth+1,outside:[...el.querySelectorAll('button,input,select,textarea')].filter(x=>x.getClientRects().length).filter(x=>{const r=x.getBoundingClientRect();return r.left< -1||r.right>innerWidth+1;}).map(x=>x.getAttribute('aria-label')||x.textContent.trim())}));
  assert(!m.overflow&&!m.outside.length,'fit '+theme+' '+width+' '+JSON.stringify(m));checks.push({theme,width,opened,...m});
 };
 for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [390,1120])await inspect(theme,width,false);
 await inspect('graphite',320,false);await inspect('graphite',1024,false);await page.locator('main').screenshot({path:dir+'/actual-graphite-1024.png'});
 await click('Inhalt hinzufügen');await picker.getByRole('button',{name:/Quellen Dateien/}).click();await picker.getByRole('checkbox',{name:/Angebot Küchenstudio.pdf/}).check();
 for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [390,1120])await inspect(theme,width,true);
 await inspect('graphite',320,true);await inspect('graphite',1024,true);await page.locator('main').screenshot({path:dir+'/actual-picker-1024.png'});await inspect('graphite',390,true);await page.locator('main').screenshot({path:dir+'/actual-picker-390.png'});
 await picker.getByRole('button',{name:'Abbrechen',exact:true}).click();
 assert(errors.length===0,'No runtime errors '+errors.join(';'));
 return {passed:true,concreteTask:true,conversationScope:true,sourceCombination:true,cancel:true,lateApplyCancellation:true,stalePlan:true,projectRevision:true,timezones:true,draftBaseline:true,revocation:true,conditionOrder:true,reorder:true,remove:true,checks,errors};
}
