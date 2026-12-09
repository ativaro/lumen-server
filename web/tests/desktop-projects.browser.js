async page=>{
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
 const origin=new URL(page.url()).origin;if(!origin.startsWith('http://127.0.0.1:'))throw Error('Private loopback fixture required');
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
  if(path==='/api/project-collections/'+id+'/question-sources')return send({project,items:links.map(r=>({id:r.resource_id,kind:r.kind,revision:1,title:r.resource.title,eligible:true,reason:'',link:{kind:r.kind,resource_id:r.resource_id}})),next_offset:null});
  if(path==='/api/project-collections/'+id+'/conversations')return send({items:[],next_offset:null});
  if(path==='/api/project-collections/'+id+'/source-preview')return send({text:'Beete an der Südseite.'});
  if(path==='/api/project-collections/'+id){if(method==='PUT'){assert(body.revision===project.revision,'Project CAS missing');project={...project,...body,revision:project.revision+1};return send(project);}return send({project,links,next_offset:null});}
  if(path==='/api/project-collections/'+id+'/links'){assert(body.revision===project.revision,'Link CAS missing');if(method==='POST')links.push({kind:body.kind,resource_id:body.resource_id,available:true,resource:note});else links.splice(links.findIndex(r=>r.resource_id===body.resource_id),1);project={...project,revision:project.revision+1};return send({});}
  if(path==='/api/project-collections/resources/search')return send({items:url.searchParams.get('kind')==='note'?[note]:[],next_offset:null});
  if(path==='/api/project-collections/'+id+'/tasks'){
   if(method==='GET')return send({items:items.filter(i=>i.kind==='manual')});
   const value={...body,notes:'',done:false,due:null,archived:false,revision:1,action:null,reminder:null,code_entry_id:null,code_revision:null};items.push(value);return send(value);
  }
  const task=items.find(i=>path==='/api/project-collections/'+id+'/tasks/'+i.id);
  if(task&&method==='PUT'){assert(task.revision===body.revision,'Task CAS missing');Object.assign(task,body,{revision:task.revision+1});return send(task);}
  if(path==='/api/projects/'+id)return send({project:base,items,notes:[],files:[],tasks:[]});
  if(path==='/api/projects/'+id+'/items'&&method==='POST'){const value={...base,...body,revision:1,attachments:[],state:'open'};items.push(value);return send(value);}
  const item=items.find(i=>path==='/api/projects/'+id+'/items/'+i.id);
  if(item&&method==='PUT'){assert(item.revision===body.revision,'Item CAS missing');Object.assign(item,body,{revision:item.revision+1});return send(item);}
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Nicht für diese App-Sitzung freigegeben.'}});
 });
 await page.goto(origin+'/tests/desktop-projects.html?app=projects&presentation=desktop');
 await page.getByRole('button',{name:'Lumen Gartenplanung',exact:true}).click();
 assert(await page.getByRole('textbox',{name:'Frage zum Projekt',exact:true}).isEnabled(),'Qualified project conversation is unavailable');
 // A source opens as a preview inside Projects; the fixture throws on any cross-app opener.
 await page.locator('.lpn-source-open',{hasText:'Lumen Gartenideen'}).click();
 const preview=page.getByRole('dialog',{name:'Quelle ansehen'});await preview.getByText('Beete an der Südseite.').waitFor();await preview.getByRole('button',{name:'Schließen',exact:true}).click();
 await page.locator('.lpn-project-menu > summary').click();await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();const editor=page.getByRole('dialog',{name:'Projekt bearbeiten',exact:true});
 await editor.getByRole('textbox',{name:'Name',exact:true}).fill('Lumen Gartenplanung neu');await editor.getByRole('button',{name:'Speichern',exact:true}).click();await editor.waitFor({state:'hidden'});assert(project.title==='Lumen Gartenplanung neu','Project write did not persist');
 await page.getByRole('button',{name:'Quelle hinzufügen',exact:true}).click();
 await page.locator('.lpn-add-kinds').getByRole('button',{name:/^Notiz/}).click();await page.locator('.lpn-add-found').getByRole('button',{name:/Lumen Pflanzenauswahl/}).click();
 const detach=page.getByRole('button',{name:'Aus dem Projekt entfernen: Lumen Pflanzenauswahl',exact:true});await detach.waitFor();assert(links.some(r=>r.resource_id==='note2'),'Source assignment did not persist');
 await detach.click();await page.getByRole('alertdialog').getByRole('button',{name:'Entfernen',exact:true}).click();await detach.waitFor({state:'detached'});assert(!links.some(r=>r.resource_id==='note2'),'Source removal did not persist');
 await page.screenshot({path:'output/playwright/desktop-projects/journal-capability.png',fullPage:true,animations:'disabled'});
 await page.locator('.lpj-tabs').getByRole('button',{name:'Aufgaben',exact:true}).click();
 await page.getByRole('textbox',{name:'Neue Aufgabe',exact:true}).fill('Lumen Angebote vergleichen');
 await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();
 const edit=page.getByRole('complementary',{name:'Aufgabe bearbeiten',exact:true});
 await edit.getByRole('textbox',{name:'Notiz',exact:true}).fill('Drei Angebote vergleichen.');
 await edit.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('Aufgabe gespeichert.',{exact:true}).waitFor();
 assert(items.length===2&&items[1].notes==='Drei Angebote vergleichen.','Task create/edit did not persist');
 assert(!blocked.length,'Projects escaped scoped APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
 const images=[];for(const theme of ['graphite','atelier'])for(const width of [390,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow');const path='output/playwright/desktop-projects/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);}
 return {passed:true,apiMocked:true,projectWrites:project.revision-1,items,calls,blocked,errors,images};
}
