async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m);};
 const origin='http://127.0.0.1:45949',calls=[],blocked=[],errors=[],writes=[];
 assert(new URL(page.url()).origin===origin,'Private fixture required');
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());page.setDefaultTimeout(8000);
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 const id='10000000-0000-4000-8000-000000000061',note='20000000-0000-4000-8000-000000000061',file='30000000-0000-4000-8000-000000000061';
 const sources=[{id:note,kind:'note',title:'Lumen ausgewählte Notiz',revision:3,mode:'reference',supported:true,format:'note',limits:{characters:60000},reason:''},{id:file,kind:'file',title:'Lumen ausgewählte Datei.txt',revision:2,mode:'reference',supported:true,format:'text',limits:{characters:60000},reason:''}];
 let entry={id,kind:'tool',title:'Lumen Quellenwerkzeug',description:'',definition:{prompt:'Fasse die gewählte Quelle zusammen.'},project_id:null,revision:1,favorite:false,archived:false,last_task:null};
 const flow={version:3,nodes:[{id:'00000000000000000000000000000061',kind:'manual',title:'Start',config:JSON.stringify({kind:'text',text:'Lumen Eingabe',trigger:{kind:'clock',timezone:'Europe/Zurich',clock:{kind:'daily',time:'09:00',date:'2026-10-22',days:[],month_day:1,minutes:60}}})},{id:'00000000000000000000000000000062',kind:'save_note',title:'Lumen Notiz',config:'Lumen Ergebnis'}]};
 let trigger={entry_id:id,entry_revision:1,revision:1,enabled:false,next_run:null,test_run_id:null,daily_budget:24,max_parallel:1,error:null};
 const sourceCalls=()=>calls.filter(c=>c.path.startsWith('/api/context/'));
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname,method=req.method(),body=req.postDataJSON();calls.push({path,method,body});const send=json=>route.fulfill({json});
  if(path==='/api/code-library/'+id&&method==='GET')return send(entry);
  if(path==='/api/code-library'&&method==='GET')return send({items:[entry],next:null});
  if(path==='/api/code-library/'+id&&method==='PUT'){assert(body.revision===entry.revision,'Entry CAS missing');writes.push(body);entry={...entry,...body,revision:entry.revision+1};return send(entry);}
  if(path==='/api/context/sources'&&method==='GET')return send({items:sources,next_offset:null});
  if(['/api/context/preview','/api/context/capability'].includes(path)&&method==='POST'){const source=sources.find(s=>s.id===body.id);assert(source&&source.revision===body.revision,'Source identity/revision lost');return send({...source,...body,...(path.endsWith('/preview')?{text:'LUMEN-PICKER-901'}:{})});}
  if(path==='/api/code-library/'+id+'/runs'&&method==='POST'){assert(body.revision===entry.revision&&body.target==='server','Tool contract lost');assert(JSON.stringify(body.attachments)==JSON.stringify([{id:note,kind:'note',revision:3,mode:'reference'}]),'Selected reference was not submitted');return send({id:'tool-task',state:'queued',result:'',error:null});}
  if(path==='/api/tasks/tool-task')return send({id:'tool-task',state:'completed',result:'LUMEN-PICKER-901',error:null});
  if(path==='/api/code-library/capabilities')return send({kinds:{manual:{title:'Start',group:'Steuern',description:'Auslöser'},save_note:{title:'Notiz speichern',group:'Handeln',description:'Notiz speichern'}},triggers:{manual:{},clock:{},file:{},folder:{},project:{}},legacy_version2:{kinds:[]}});
  if(path.endsWith('/block-trigger')){if(method==='PATCH')trigger={...trigger,revision:trigger.revision+1,enabled:body.enabled};return send(trigger);}
  if(path.endsWith('/block-runs')&&method==='GET')return send([]);
  if(path.endsWith('/clock-preview'))return send({next_runs:['2026-10-22T07:00:00Z']});
  if(path.endsWith('/block-preview'))return send({labels:['Lumen Datei','Notiz speichern'],writes:false});
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unqualified API'}});
 });
 await page.goto(origin+'/tests/code-wiring.html?app=code&presentation=desktop');await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByRole('button',{name:'Mit Lumen ausführen',exact:true}).waitFor();assert(!sourceCalls().length,'Tool startup eagerly loaded sources');
 assert(await page.getByRole('button',{name:'Kontext anhängen',exact:true}).count()===1,'Qualified on-demand context picker missing');
 await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();let dialog=page.getByRole('dialog',{name:'Kontext für Lumen',exact:true});
 // The existing dialog is labelled by its heading rather than aria-label.
 if(!await dialog.count())dialog=page.locator('.context-dialog[open]');
 await dialog.getByRole('combobox',{name:'Notiz, Dokument oder Gesprächsbeitrag'}).selectOption('note:'+note);
 await dialog.getByText('LUMEN-PICKER-901',{exact:true}).waitFor();
 for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [390,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Source dialog overflow');await page.screenshot({path:'output/playwright/desktop-code-sources/tool-selection-'+theme+'-'+width+'.png',fullPage:true,animations:'disabled'});}
 await dialog.getByRole('button',{name:'Diesen Kontext hinzufügen',exact:true}).click();
 await page.getByRole('textbox',{name:'Neue Eingabe',exact:true}).fill('Fasse die gewählte Notiz zusammen.');await page.getByRole('button',{name:'Mit Lumen ausführen',exact:true}).click();await page.locator('.lc-result pre').getByText('LUMEN-PICKER-901',{exact:true}).waitFor();
 await page.evaluate(()=>window.wiringFixture.unmount());entry={...entry,kind:'automation',title:'Lumen Quellenauswahl',definition:{flow:JSON.stringify(flow)},last_task:null};trigger={...trigger,entry_revision:entry.revision};
 const count=sourceCalls().length;await page.setViewportSize({width:1440,height:1000});await page.evaluate(e=>window.wiringFixture.library(e),entry);await page.getByRole('button',{name:'Zu einem Zeitpunkt',exact:true}).waitFor();assert(sourceCalls().length===count,'Automation startup eagerly loaded sources');
 await page.getByRole('button',{name:'Zu einem Zeitpunkt',exact:true}).click();dialog=page.locator('.ls-dialog[open]');await dialog.getByRole('combobox',{name:'Eingabequelle',exact:true}).selectOption('file');
 await dialog.getByRole('combobox',{name:'Ausgewählte Quelle',exact:true}).selectOption('file:'+file+':2:reference');await dialog.getByText('Lumen ausgewählte Datei.txt · Fassung 2 · text',{exact:true}).waitFor();
 await page.screenshot({path:'output/playwright/desktop-code-sources/automation-selection-1440.png',fullPage:true});
 await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();await page.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();await page.getByRole('dialog').getByRole('button',{name:'Speichern',exact:true}).click();
 const saved=JSON.parse(writes.at(-1).definition.flow);assert(JSON.stringify(JSON.parse(saved.nodes[0].config).ref)===JSON.stringify({id:file,kind:'file',revision:2,mode:'reference'}),'Automation did not retain exact selected source');
 assert(!blocked.length,'Picker escaped qualified APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join(';'));
 return {passed:true,realReact:true,apiMocked:true,onDemand:true,toolAttachment:true,automationSource:true,sourceCalls:sourceCalls(),blocked,errors};
}
