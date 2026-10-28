async page => {
 const assert=(value,message)=>{if(!value)throw Error(message)};
 page.setDefaultTimeout(8000);
 const cases=[];
 for(const scenario of ['success','error','unmount']){
  await page.unrouteAll({behavior:'wait'});
  const first='30000000-0000-4000-8000-000000000001',second='30000000-0000-4000-8000-000000000002';
  const errors=[],writes=[];let release,settled,started;
  const requestStarted=new Promise(resolve=>started=resolve);
  const pending=new Promise(resolve=>settled=resolve);
  const source=id=>({id,kind:'note',revision:1,mode:'reference',title:id===first?'Delayed source A':'Current source B',supported:true,reason:''});
  const errorListener=error=>errors.push(error.message);page.on('pageerror',errorListener);
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
   const request=route.request(),path=new URL(request.url()).pathname;let data=[];
   if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
   if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'context-navigation@test.invalid',csrf:'fixture',admin:true},can_create:true};
   if(path==='/api/conversations')data={items:[],next:null};
   if(path==='/api/project-collections')data={items:[],next_offset:null};
   if(path==='/api/context/sources')data={items:[source(first),source(second)],next_offset:null};
   if(request.method()!=='GET')writes.push({path,body:request.postDataJSON()});
   if(path==='/api/context/preview'){
    const ref=request.postDataJSON();
    if(ref.id===first){
     await new Promise(resolve=>{release=async()=>{
      try{await route.fulfill(scenario==='error'?{status:409,json:{detail:'OLD A ERROR MUST NOT APPEAR'}}:{json:{...ref,title:'Delayed source A',text:'OLD A TEXT MUST NOT APPEAR'}});}
      finally{resolve();settled();}
     };started();});
     return;
    }
    data={...ref,title:'Current source B',text:'CURRENT B TEXT'};
   }
   await route.fulfill({json:data});
  });
  await page.goto('http://127.0.0.1:18582/?app=projects');
  await page.getByRole('heading',{name:'Lumen Projekte',exact:true}).waitFor();
  await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Gespräche',exact:true}).click();
  const open=()=>page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
  const picker=page.locator('dialog.context-dialog');
  const select=title=>picker.getByRole('button',{name:title,exact:true});
  await open();await picker.getByRole('button',{name:'Lumen Notes',exact:true}).click();await select('Delayed source A').click();
  await requestStarted;
  await select('Delayed source A').waitFor();
  assert(await select('Delayed source A').isDisabled(),'In-flight selection must be disabled until cancelled');
  if(scenario==='unmount'){
   await page.goBack();await page.getByRole('heading',{name:'Lumen Projekte',exact:true}).waitFor();
   await release();await pending;
   await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Gespräche',exact:true}).click();
   await open();
  }else{
   await picker.getByRole('button',{name:'Kontext schließen',exact:true}).click();await picker.waitFor({state:'hidden'});await open();
  }
  await select('Current source B').click();await picker.getByText('CURRENT B TEXT',{exact:true}).waitFor();
  if(scenario!=='unmount'){await release();await pending;}
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert(await picker.getByText('CURRENT B TEXT',{exact:true}).isVisible(),'Current preview replaced by a late response');
  assert(await picker.getByText('OLD A TEXT MUST NOT APPEAR',{exact:true}).count()===0,'Old preview leaked');
  assert(await picker.getByText('OLD A ERROR MUST NOT APPEAR',{exact:true}).count()===0,'Old error leaked');
  assert(writes.length===2&&writes.every(write=>write.path==='/api/context/preview'),'Unexpected write or source submission');
  assert(!errors.length,errors.join('\n'));
  cases.push({scenario,preview_ids:writes.map(write=>write.body.id),current:'CURRENT B TEXT',late_response_ignored:true});
  await picker.getByRole('button',{name:'Kontext schließen',exact:true}).click();page.off('pageerror',errorListener);
 }
 return {passed:true,cases,synthetic:true,backend:'mocked'};
}
