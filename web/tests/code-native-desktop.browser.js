async (page, themes=[['graphite',1440],['glass',1440],['atelier',1440],['midnight',1440],['graphite',900]]) => {
 const assert=(v,message)=>{if(!v)throw Error(message);};
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private fixture required');
 page.removeAllListeners('dialog');page.on('dialog',dialog=>dialog.accept());
 await page.unrouteAll({behavior:'wait'});await page.setViewportSize({width:1440,height:1000});
 const errors=[],calls=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(10000);
 const id='11111111-1111-4111-8111-111111111111',other='22222222-2222-4222-8222-222222222222';
 const entry=(id,title)=>({id,kind:'code',title,description:'Synthetische Ansicht',definition:{},revision:1,archived:false,favorite:false,last_task:null,project_id:null});
 const entries=[entry(id,'Meine Projektverwaltung'),entry(other,'Kleine Inventar-App')];
 let content='export const greeting = "Hallo Lumen";\n',questions=true,logCalls=0;
 await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
 await page.route('**/api/**',route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
  const body=request.postData();calls.push({path,method,body});const send=json=>route.fulfill({json});
  if(path==='/api/me')return send({user:{id:'33333333-3333-4333-8333-333333333333',name:'Lumen Prüfung',desktop_app:'code',capabilities:['code'],csrf:'synthetic'},can_create:true});
  if(path==='/api/sync-preferences')return send({enabled:false});
  if(path==='/api/desktop/events/stream'||path.endsWith('/events'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path.endsWith('/runtime/models'))return send({items:[{id:'fixture/model',name:'Prüfmodell'}],selected:'fixture/model'});
  if(path.endsWith('/runtime/execution'))return send({target:'build',available:true,items:[{id:'build',title:'Prüfziel',kind:'ssh'}]});
  if(path==='/api/code-library')return send({items:entries,next:null});
  const item=entries.find(e=>path==='/api/code-library/'+e.id);if(item)return send(item);
  if(path.endsWith('/runtime/status'))return send({head:'a'.repeat(40),changes:true,preview_port:39101,mode:'build',ports:{PORT:39101}});
  if(path.endsWith('/runtime/open'))return send({ready:true});
  if(path.endsWith('/runtime/turns'))return send({items:[]});
  if(path.endsWith('/engine/session'))return send([{id:'ses_fixture',title:'Projektverwaltung entwickeln',time:{created:1,updated:1}}]);
  if(path.endsWith('/message'))return send([{info:{id:'msg_fixture',role:'assistant',time:{created:1}},parts:[{id:'part_fixture',type:'text',text:'Die Projektstruktur ist bereit. Du kannst Dateien bearbeiten, den Entwicklungsserver starten und die vollständige App in Lumen Desktop ausprobieren.'}]}]);
  if(path.endsWith('/engine/permission'))return send([]);
  if(path.endsWith('/engine/question'))return send(questions?[{id:'que_fixture',sessionID:'ses_fixture',questions:[{question:'Wie möchtest du die Projekte darstellen?',header:'Darstellung',options:[{label:'Liste',description:'Kompakte Zeilen'},{label:'Karten',description:'Mehr Platz für Details'}]}]}]:[]);
  if(path.endsWith('/question/que_fixture/reply')){assert(JSON.parse(body).answers[0][0]==='Eine sortierbare Tabelle','Custom answer lost');questions=false;return send(true);}
  if(path.endsWith('/runtime/tree'))return send({items:url.searchParams.get('path')==='src'?[{name:'main.ts',directory:false,size:content.length}]:[{name:'src',directory:true,size:0},{name:'package.json',directory:false,size:42}]});
  if(path.endsWith('/runtime/file')){if(method==='PUT'){assert(request.headers()['if-match']==='b'.repeat(64),'Missing file CAS');content=body;return send({sha256:'c'.repeat(64)});}return route.fulfill({body:content,headers:{'Content-Type':'application/octet-stream',ETag:'b'.repeat(64)}});}
  if(path.endsWith('/runtime/diff')){const offset=Number(url.searchParams.get('offset')||0);return send({head:'a'.repeat(40),tree:'d'.repeat(40),offset,next:offset?null:65536,output:offset?'Second complete diff section':'diff --git a/src/main.ts b/src/main.ts\n+export const greeting = "Hallo Lumen";'});}
  if(path.endsWith('/runtime/jobs'))return send({items:[{id:'job_output',command:'npm run dev',exit_code:0}]});
  if(path.endsWith('/runtime/jobs/job_output')){logCalls++;return send({output:'Live process output\n'+'x'.repeat(65500),offset:logCalls*65536,more:logCalls<17,exit_code:0,skipped:logCalls===1?1024:0});}
  return route.fulfill({status:404,json:{detail:'Unexpected fixture route: '+path}});
 });
 await page.goto(origin+'/?app=code&presentation=desktop&entry='+id);
 await page.getByRole('heading',{name:'Meine Projektverwaltung',exact:true}).waitFor();
 await page.getByLabel('Eigene Antwort').fill('Eine sortierbare Tabelle');
 await page.getByRole('radio',{name:/Liste/}).check();assert(await page.getByLabel('Eigene Antwort').inputValue()==='','Custom answer still overrides selected option');
 await page.getByLabel('Eigene Antwort').fill('Eine sortierbare Tabelle');assert(!await page.getByRole('radio',{name:/Liste/}).isChecked(),'Radio answer still selected');
 await page.getByRole('button',{name:'Antwort senden',exact:true}).click();
 await page.getByLabel('Eigene Antwort').waitFor({state:'hidden'});
 const prompt=page.getByLabel('Auftrag für OpenCode');await prompt.fill('Meine nächste Idee bleibt beim Projektwechsel erhalten.');
 await page.getByRole('button',{name:'Kleine Inventar-App',exact:true}).click();
 await page.getByRole('heading',{name:'Kleine Inventar-App',exact:true}).waitFor();
 await page.getByRole('button',{name:'Meine Projektverwaltung',exact:true}).click();
 await page.getByRole('heading',{name:'Meine Projektverwaltung',exact:true}).waitFor();
 assert(await prompt.inputValue()==='Meine nächste Idee bleibt beim Projektwechsel erhalten.','Project draft lost');
 await page.locator('#cs-output-toggle').click();
 await page.getByRole('button',{name:'src',exact:true}).click();await page.getByRole('button',{name:'main.ts',exact:true}).click();
 await page.getByLabel('Datei bearbeiten: src/main.ts').fill('export const greeting = "Vollständiges Projekt";');
 await page.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('Datei in der privaten Projektkopie gespeichert.',{exact:true}).waitFor();
 assert(content.includes('Vollständiges Projekt'),'Editor save missing: '+JSON.stringify({content,calls:calls.filter(v=>v.path.includes('/runtime/file'))}));
 const images=[];
 await page.getByRole('tab',{name:'Änderungen',exact:true}).click();
 await page.getByRole('button',{name:'Nächster Abschnitt',exact:true}).click();
 await page.getByText('Second complete diff section',{exact:true}).waitFor();
 await page.getByRole('button',{name:'Vorheriger Abschnitt',exact:true}).click();
 assert((await page.getByRole('link',{name:'Vollständigen Diff herunterladen'}).getAttribute('href')).includes('/patch?tree='),'Complete patch download missing');
 for(const width of [1440,900]){await page.setViewportSize({width,height:1000});const path='/home/user/Documents/work/output/playwright/code-output-diff-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);}
 await page.getByRole('tab',{name:'Prozesse',exact:true}).click();
 await page.getByRole('button',{name:/npm run dev/}).click();
 await page.getByText('Die Liveansicht zeigt die jüngste Ausgabe.',{exact:true}).waitFor();
 await page.waitForFunction(()=>document.querySelector('.cs-terminal-output')?.textContent?.length===1048576);
 assert(await page.getByRole('link',{name:'Aufbewahrtes Protokoll herunterladen'}).isVisible(),'Retained log download missing');
 for(const width of [1440,900]){await page.setViewportSize({width,height:1000});const path='/home/user/Documents/work/output/playwright/code-output-terminal-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);}
 await page.getByRole('tab',{name:'Dateien',exact:true}).click();
 for(const [theme,width] of themes){
  await page.setViewportSize({width,height:1000});await page.evaluate(theme=>{document.documentElement.dataset.theme=theme;},theme);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal clipping');
  const path='/home/user/Documents/work/output/playwright/code-output-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:"disabled"});images.push(path);
 }
 await page.setViewportSize({width:900,height:1000});
 const menu=page.getByRole('button',{name:'Projekte',exact:true}),dialog=page.getByRole('dialog');
 await menu.click();await dialog.waitFor();
 await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
 assert(await menu.evaluate(element=>document.activeElement===element),'Project menu did not restore focus');
 await menu.click();
 const longTitle='Kleine Inventar-App mit einem langen Projektnamen für Materialverwaltung und wiederkehrende Aufgaben';
 entries[1].title=longTitle;
 await dialog.getByRole('button',{name:'Kleine Inventar-App',exact:true}).click();
 await page.getByRole('heading',{name:longTitle,exact:true}).waitFor();
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Long project name clips the document');
 await menu.click();await dialog.getByRole('button',{name:'Meine Projektverwaltung',exact:true}).click();
 await page.getByRole('heading',{name:'Meine Projektverwaltung',exact:true}).waitFor();
 await menu.click();
 await page.screenshot({path:'/home/user/Documents/work/output/playwright/code-native-project-menu-900.png',fullPage:true,animations:'disabled'});
 await dialog.getByRole('button',{name:'Neues Projekt',exact:true}).click();
 await page.getByRole('heading',{name:'Code im Projekt',exact:true}).waitFor();
 await page.getByRole('button',{name:'Schließen',exact:true}).click();
 await page.getByRole('list',{name:'Sammlungseinträge'}).waitFor();
 await page.getByRole('button',{name:'Öffnen: Meine Projektverwaltung',exact:true}).click();
 await page.getByRole('heading',{name:'Meine Projektverwaltung',exact:true}).waitFor();
 await menu.click();await dialog.getByRole('button',{name:'Sammlung & Automationen',exact:true}).click();
 await page.getByRole('list',{name:'Sammlungseinträge'}).waitFor();
 assert(!errors.length,errors.join('\n'));
 return {passed:true,apiMocked:true,customQuestion:true,projectDraftPreserved:true,fileCAS:true,narrowNavigation:true,images,requests:calls.length};
}
