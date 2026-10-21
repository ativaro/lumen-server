async page=>{
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 const origin=new URL(page.url()).origin;if(origin!=='http://127.0.0.1:45949')throw Error('Private loopback fixture required');
 const assert=(v,m)=>{if(!v)throw Error(m);},blocked=[],errors=[],calls=[];
 const id='20000000-0000-4000-8000-000000000001';
 let project={id,title:'Lumen Gartenplanung',notes:'Angebote und nächste Schritte',revision:1,archived:false,role:'manager'},items=[];
 let base={id,kind:'project',title:project.title,notes:project.notes,goal:'Garten gestalten',attachments:[{id:'photo',kind:'photo',mode:'reference',revision:1,title:'Lumen Gartenskizze'}],depends:[],done:false,archived:false,revision:1,parent_id:null};
 items=[{...base,id:'initiative',kind:'initiative',title:'Lumen Garten',attachments:[],parent_id:id}];
 const note={id:'note2',kind:'note',title:'Lumen Pflanzenauswahl',revision:1},links=[{kind:'note',resource_id:'note',available:true,resource:{...note,id:'note',title:'Lumen Gartenideen'}}];
 page.setDefaultTimeout(8000);page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method(),body=req.postDataJSON();calls.push({path,method});const send=value=>route.fulfill({json:value});
  if(path==='/api/project-collections'&&method==='GET')return send({items:[project],next_offset:null});
  if(path==='/api/project-collections/'+id){if(method==='PUT'){assert(body.revision===project.revision,'Project CAS missing');project={...project,...body,revision:project.revision+1};return send(project);}return send({project,links,next_offset:null});}
  if(path==='/api/project-collections/'+id+'/links'){assert(body.revision===project.revision,'Link CAS missing');if(method==='POST')links.push({kind:body.kind,resource_id:body.resource_id,available:true,resource:note});else links.splice(links.findIndex(r=>r.resource_id===body.resource_id),1);project={...project,revision:project.revision+1};return send({});}
  if(path==='/api/project-collections/resources/search')return send({items:url.searchParams.get('kind')==='note'?[note]:[],next_offset:null});
  if(path==='/api/projects/'+id)return send({project:base,items,notes:[],files:[],tasks:[]});
  if(path==='/api/projects/'+id+'/items'&&method==='POST'){const value={...base,...body,revision:1,attachments:[],state:'open'};items.push(value);return send(value);}
  const item=items.find(i=>path==='/api/projects/'+id+'/items/'+i.id);
  if(item&&method==='PUT'){assert(item.revision===body.revision,'Item CAS missing');Object.assign(item,body,{revision:item.revision+1});return send(item);}
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Nicht für diese App-Sitzung freigegeben.'}});
 });
 await page.goto(origin+'/tests/desktop-projects.html?app=projects&presentation=desktop');
 await page.getByRole('button',{name:'Lumen Gartenplanung',exact:true}).click();
 assert(await page.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).isDisabled(),'Unavailable project conversation offered');
 assert(await page.getByText('Projektgespräche sind in diesem Desktopfenster noch nicht verfügbar. Quellen und Aufgaben bleiben bearbeitbar.',{exact:true}).isVisible(),'Missing project chat capability explanation');
 assert(await page.getByRole('button',{name:'Lumen Gartenideen',exact:false}).first().isDisabled(),'Cross-app note opener offered');
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();const editor=page.getByRole('dialog',{name:'Projekt bearbeiten',exact:true});
 await editor.getByRole('textbox',{name:'Name',exact:true}).fill('Lumen Gartenplanung neu');await editor.getByRole('button',{name:'Speichern',exact:true}).click();await editor.waitFor({state:'hidden'});assert(project.title==='Lumen Gartenplanung neu','Project write did not persist');
 await page.getByRole('button',{name:'Lumen Notes · Notizen',exact:true}).click();
 const picker=page.getByRole('dialog',{name:'Inhalt zuordnen',exact:true});await picker.getByRole('button',{name:'Lumen Pflanzenauswahl',exact:true}).click();await picker.waitFor({state:'hidden'});assert(links.some(r=>r.resource_id==='note2'),'Source assignment did not persist');
 await page.locator('.lpj-entry').filter({hasText:'Lumen Pflanzenauswahl'}).getByRole('button',{name:'Zuordnung entfernen',exact:true}).click();await page.locator('.lpj-entry').filter({hasText:'Lumen Pflanzenauswahl'}).waitFor({state:'detached'});assert(!links.some(r=>r.resource_id==='note2'),'Source removal did not persist');
 await page.screenshot({path:'output/playwright/desktop-projects/journal-capability.png',fullPage:true,animations:'disabled'});
 await page.getByRole('button',{name:'Planung und Projektmaterial',exact:true}).click();
 await page.getByRole('button',{name:'Material ansehen und bearbeiten',exact:true}).click();
 const material=page.getByRole('dialog',{name:'Material bearbeiten',exact:true});await material.getByText('Lumen Gartenskizze',{exact:false}).waitFor();
 assert(await material.getByText('Neue Datei- und Fotoquellen können in diesem Desktopfenster noch nicht ausgewählt werden. Vorhandenes Material bleibt erhalten.',{exact:true}).isVisible(),'Missing material explanation');
 await page.screenshot({path:'output/playwright/desktop-projects/material-capability.png',fullPage:true,animations:'disabled'});
 assert(!blocked.length,'Material eagerly requested another app: '+JSON.stringify(blocked));
 await material.getByRole('button',{name:'Schließen',exact:true}).click();await page.getByRole('button',{name:'Neue Aufgabe',exact:true}).click();
 const create=page.getByRole('dialog',{name:'Eintrag anlegen',exact:true});await create.getByRole('textbox',{name:'Titel',exact:true}).fill('Lumen Angebote vergleichen');await create.getByRole('combobox',{name:'Vorhaben',exact:true}).selectOption('initiative');await create.getByRole('button',{name:'Anlegen',exact:true}).click();
 assert(items.length===2&&items[1].title==='Lumen Angebote vergleichen','Task creation did not persist');
 const edit=page.getByRole('dialog',{name:'Eintrag bearbeiten',exact:true});await edit.getByRole('textbox',{name:'Gedanken & Notizen',exact:true}).fill('Drei Angebote vergleichen.');await edit.getByRole('button',{name:'Speichern',exact:true}).click();assert(items[1].notes==='Drei Angebote vergleichen.','Task edit did not persist');
 await edit.getByRole('button',{name:'Schließen',exact:true}).click();assert(!blocked.length,'Projects escaped scoped APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
 const images=[];for(const theme of ['graphite','atelier'])for(const width of [390,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow');const path='output/playwright/desktop-projects/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);}
 return {passed:true,apiMocked:true,projectWrites:project.revision-1,items,calls,blocked,errors,images};
}
