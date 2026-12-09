async page => {
 const assert=(value,message)=>{if(!value)throw Error(message)};
 page.setDefaultTimeout(8000);await page.unrouteAll({behavior:'wait'});
 const id='20000000-0000-4000-8000-000000000001', folder='20000000-0000-4000-8000-000000000002', file='20000000-0000-4000-8000-000000000003', turn='20000000-0000-4000-8000-000000000004';
 const project={id,title:'Quellen zusammenführen',notes:'Zugriffsrechte bleiben erhalten.',revision:1,archived:false,role:'manager',updated:'2026-10-19T12:00:00Z'}, writes=[],reads=[],errors=[];
 const links=[];
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 page.on('pageerror',error=>errors.push(error.message));
 await page.route('**/api/**',async route=>{
  const req=route.request(),u=new URL(req.url()),p=u.pathname,m=req.method();let data=[];
  if(m!=='GET')writes.push({p,body:req.postDataJSON()});else reads.push(p);
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'sources@test.invalid',csrf:'fixture',admin:true},can_create:true};
  if(p==='/api/conversations')data={items:[],next:null};
  if(p==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(p==='/api/project-collections/'+id+'/question-sources')data={project,items:[],next_offset:null};
  if(p==='/api/project-collections/'+id+'/conversations')data={items:[],next_offset:null};
  if(p==='/api/project-collections')data={items:[project],next_offset:null};
  if(p==='/api/project-collections/'+id)data={project,links,next_offset:null};
  if(p==='/api/project-collections/resources/search')data={items:u.searchParams.get('kind')==='folder'?[{id:folder,title:'Dauerhaft verknüpfte Unterlagen',kind:'folder',revision:1}]:[],next_offset:null};
  if(p==='/api/project-collections/'+id+'/links'){
   const body=req.postDataJSON();assert(body.kind==='folder'&&body.resource_id===folder,'wrong folder ref');
   links.push({kind:'folder',resource_id:folder,available:true,resource:{id:folder,title:'Dauerhaft verknüpfte Unterlagen',revision:1}});project.revision++;data=project;
  }
  if(p==='/api/project-collections/'+id+'/web-links'){
   const body=req.postDataJSON();assert(body.revision===project.revision,'stale project');
   links.push({kind:'url',resource_id:body.id,available:true,resource:{id:body.id,title:body.title,url:body.url,revision:1}});project.revision++;data=project;
  }
  if(p==='/api/context/folders/'+folder+'/sources')data={folder:{id:folder,name:'Unterlagen',revision:1},items:[{id:file,kind:'file',title:'Angebot.pptx',revision:2,mode:'reference',supported:true,reason:''}],next_offset:null};
  if(p==='/api/context/sources')data={items:[{id:file,kind:'file',title:'Angebot.pptx',revision:2,mode:'reference',supported:true,reason:''},{id:turn,kind:'conversation',title:'Frühere Auswertung',revision:3,mode:'reference',supported:true,reason:''},{id:'binary',kind:'file',title:'Image.iso',revision:1,mode:'reference',supported:false,reason:'Dieser Dateityp ist nicht als Textquelle unterstützt.'}].filter(row=>row.kind===u.searchParams.get('kind')),next_offset:null};
  if(p==='/api/context/capability'){const body=req.postDataJSON();assert(Object.keys(body).sort().join(',')==='id,kind,mode,revision','wire metadata leaked');data={...body,title:'Angebot.pptx'};}
  if(p==='/api/context/preview'){
   const body=req.postDataJSON();assert(Object.keys(body).sort().join(',')==='id,kind,mode,revision','wire metadata leaked');
   data={...body,title:body.kind==='conversation'?'Frühere Auswertung':'Angebot.pptx',text:body.kind==='conversation'?'Earlier AI analysis: Auswertung':'Slide 1\nWärmepumpe'};
  }
  await route.fulfill({json:data});
 });
 await page.setViewportSize({width:1440,height:960});await page.goto('http://127.0.0.1:18582/?app=projects&project='+id);
 await page.getByRole('heading',{name:project.title,exact:true}).waitFor();await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
 const kind=async name=>{await page.getByRole('button',{name:'Quelle hinzufügen',exact:true}).click();await page.locator('.lpn-add-kinds').getByRole('button',{name}).click();};
 await kind(/^Drive-Ordner/);await page.locator('.lpn-add-found').getByRole('button',{name:/Dauerhaft verknüpfte Unterlagen/}).click();
 await page.locator('.lpn-source-open',{hasText:'Dauerhaft verknüpfte Unterlagen'}).click();
 const folderDialog=page.getByRole('dialog',{name:'Verknüpfter Drive-Ordner',exact:true});await folderDialog.getByRole('button',{name:/Angebot.pptx/}).waitFor();
 await folderDialog.getByText('Der Ordner bleibt verknüpft, neue Dateien darin kommen als Quellen von selbst dazu. Lumen liest sie mit, außer du hast gezielt einzelne Quellen ausgewählt.',{exact:true}).waitFor();
 assert(!writes.some(w=>w.p.startsWith('/api/context/')),'folder metadata read contents');await page.screenshot({path:'output/playwright/project-parity/sources-folder-graphite-de-1440.png',fullPage:true});
 await folderDialog.getByRole('button',{name:'Schließen',exact:true}).click();
 await kind(/^Weblink/);await page.getByRole('textbox',{name:'Adresse der Webseite',exact:true}).fill('https://sources.test.invalid/reference');
 await page.screenshot({path:'output/playwright/project-parity/sources-editor-graphite-de-1440.png',fullPage:true});await page.locator('.lpn-add').getByRole('button',{name:'Hinzufügen',exact:true}).click();
 const link=page.locator('.lpn-source-open',{hasText:'sources.test.invalid/reference'});await link.waitFor();
 await page.evaluate(()=>{window.opened=[];window.open=(...args)=>{window.opened.push(args);return null;};});await link.click();
 const opened=await page.evaluate(()=>window.opened);assert(opened.length===1&&opened[0][0]==='https://sources.test.invalid/reference'&&opened[0][2]==='noopener,noreferrer','unsafe link');
 const matrix=[];
 for(const theme of ['graphite','atelier'])for(const lang of ['de','en'])for(const width of [390,1440]){
  await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);await page.getByLabel('Sprache / Language',{exact:true}).selectOption(lang);await page.setViewportSize({width,height:960});await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'horizontal overflow');
  const path=`output/playwright/project-parity/sources-${theme}-${lang}-${width}.png`;await page.screenshot({path,fullPage:true});matrix.push(path);
 }
 await page.getByLabel('Sprache / Language',{exact:true}).selectOption('de');
 await page.goto('http://127.0.0.1:18582/?app=conversations');
 await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
 const picker=page.locator('dialog.context-dialog'),pick=name=>picker.getByRole('button',{name,exact:true}).click();
 await pick('Angebot.pptx');await picker.getByText('Die Datei wird als Anhang verknüpft.',{exact:false}).waitFor();assert(await picker.getByRole('button',{name:'Image.iso',exact:true}).isDisabled(),'unsupported ISO selectable');
 await pick('Als Anhang hinzufügen');await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
 await pick('Gespräche');await pick('Frühere Auswertung');
 await picker.getByText('Earlier AI analysis: Auswertung',{exact:true}).waitFor();await pick('Als Anhang hinzufügen');
 await page.getByLabel('Sprache / Language',{exact:true}).selectOption('en');await page.evaluate(()=>document.documentElement.dataset.theme='atelier');await page.setViewportSize({width:390,height:960});await page.getByRole('button',{name:'Attach context',exact:true}).click();await picker.getByRole('button',{name:'Close context',exact:true}).waitFor();await page.screenshot({path:'output/playwright/project-parity/sources-picker-atelier-en-390.png',fullPage:true});await picker.getByRole('button',{name:'Close context',exact:true}).click();
 assert(writes.filter(w=>w.p.startsWith('/api/context/')).map(w=>w.p).join()==='/api/context/capability,/api/context/preview','unexpected content read');assert(!errors.length,errors.join('\n'));
 return {passed:true,matrix,writes,reads};
}
