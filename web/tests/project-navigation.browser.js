async page=>{
 const cases=[];
 for(const scenario of ["success","error","unmount"]){
 const origin=new URL(page.url()).origin;
 await page.unrouteAll({behavior:'wait'});
 const now='2026-10-19T10:00:00Z', ids=['10000000-0000-4000-8000-000000000001','10000000-0000-4000-8000-000000000002'];
 const projects=ids.map((id,i)=>({id,title:'Review '+(i?'B':'A'),notes:'Synthetic source preserved',revision:1,archived:false,role:'manager',updated:now}));
 const writes=[];let release;const held=new Promise(resolve=>release=resolve);
 await page.route('**/api/**',async route=>{
  const req=route.request(),p=new URL(req.url()).pathname,method=req.method();let data=[];
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')data={user:{id:'fixture',name:'Reviewer',email:'project-review@test.invalid',csrf:'fixture',admin:true},can_create:true};
  if(p==='/api/conversations')data={items:[],next:null};
  if(p==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(p==='/api/notifications')data={items:[],unread:0,next:null};
  if(p==='/api/sync-preferences')data={enabled:false,revision:1,profile:{}};
  if(p==='/api/project-collections')data={items:projects,next_offset:null};
  const project=projects.find(project=>p==='/api/project-collections/'+project.id);
  if(project){
   if(method==='PUT'){
    writes.push({p,body:req.postDataJSON()});await held;if(scenario==="error")return route.fulfill({status:409,json:{detail:"Previous A failed"}});Object.assign(project,req.postDataJSON(),{revision:2});data=project;
   }else data={project,links:[],next_offset:null};
  }
  const sourceProject=projects.find(v=>p==='/api/project-collections/'+v.id+'/question-sources');
  if(sourceProject)data={project:sourceProject,items:[],next_offset:null};
  if(p.startsWith('/api/project-collections/')&&p.endsWith('/conversations'))data={items:[],next_offset:null};
  return route.fulfill({json:data});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto(origin+'/?app=conversations');
 await page.locator('.panorama-menu').click();await page.getByRole('navigation',{name:'Alle Apps',exact:true}).getByRole('button',{name:'Projekte',exact:true}).click();
 const article=page.locator('article[aria-label="Projektinhalt"]');
 await page.getByRole('button',{name:'Review B',exact:true}).click();await article.getByRole('heading',{name:'Review B',exact:true}).waitFor();
 await page.getByRole('button',{name:'Alle Projekte',exact:true}).click();await page.getByRole('button',{name:'Review A',exact:true}).click();await article.getByRole('heading',{name:'Review A',exact:true}).waitFor();
 await article.locator('.lpn-project-menu > summary').click();await article.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
 const request=page.waitForRequest(req=>req.method()==='PUT'&&new URL(req.url()).pathname.endsWith(ids[0]));
 await page.getByRole('dialog',{name:'Lumen Projekte · Papierkorb',exact:true}).getByRole('button',{name:'In den Papierkorb',exact:true}).click();await request;
 await page.goBack();await page.goBack();
 await page.waitForFunction(()=>new URL(location.href).searchParams.get('project')==='10000000-0000-4000-8000-000000000002');
 await page.waitForFunction(()=>document.querySelector('article[aria-label="Projektinhalt"] h1')?.textContent==='Review B');
 const before={url:page.url(),heading:await article.locator('h1').textContent()};
 if(scenario==='unmount'){await page.goBack();await page.goBack();await page.waitForFunction(()=>new URL(location.href).searchParams.get('app')==='conversations');}
 const response=page.waitForResponse(result=>result.request().method()==='PUT'&&new URL(result.url()).pathname.endsWith(ids[0]));
 release();await response;await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 const after={url:page.url(),heading:scenario==='unmount'?null:await article.locator('h1').textContent()};
 if(scenario==='unmount'){if(new URL(after.url).searchParams.get('app')!=='conversations')throw Error('Late response navigated after unmount');}
 else if(new URL(after.url).searchParams.get('project')!==ids[1]||after.heading!=='Review B')throw Error('Late response changed project selection');
 if(await page.getByText('Previous A failed',{exact:true}).count())throw Error('Late error leaked into the next project');
 if(await page.locator('dialog[open]').count())throw Error('Old confirmation survived navigation');
 if(writes.length!==1||writes[0].body.revision!==1||!writes[0].p.endsWith(ids[0]))throw Error('Write intent changed');
 cases.push({scenario,before,after,writes});
 }
 return {passed:true,cases,synthetic:true,backend:'mocked'};
}
