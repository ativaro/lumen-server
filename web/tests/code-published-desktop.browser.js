async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
 const assert=(v,m)=>{if(!v)throw Error(m);};
 const id='10000000-0000-4000-8000-000000000092',code='10000000-0000-4000-8000-000000000093';
 const errors=[],writes=[];page.on('pageerror',e=>errors.push(e.message));
 let entry={id,kind:'app',title:'Meine veröffentlichte Test-App',description:'Private App',definition:{code_entry:code,html:'<!doctype html><p>Test-App</p>'},project_id:null,revision:1,favorite:false,archived:false,last_task:null};
 await page.route('**/api/**',route=>{
  const req=route.request(),path=new URL(req.url()).pathname;
  if(req.method()!=='GET')writes.push(path);
  if(path.endsWith('/sources'))return route.fulfill({status:409,json:{detail:'Bitte zuerst Code-Projektdateien bereitstellen.'}});
  if(path.endsWith('/document'))return route.fulfill({contentType:'text/html',body:'<!doctype html><p>Private App-Vorschau</p>'});
  return route.fulfill({json:path==='/api/code-library/'+id?entry:path==='/api/code-library'?{items:[entry],next:null}:path==='/api/code-library/'+code?{...entry,id:code,kind:'code',definition:{prompt:'Test'}}:{items:[],next:null}});
 });
 await page.goto(origin+'/tests/code-wiring.html?app=code&presentation=desktop');
 await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByRole('button',{name:'Mit OpenCode bearbeiten',exact:true}).waitFor({timeout:5000});
 assert(await page.locator('.cs-private-app').isVisible(),'Published app must be usable inside Desktop');
 assert(await page.getByText('Deine private App · v1',{exact:true}).isVisible(),'Private publication missing');
 await page.getByRole('button',{name:'Mit OpenCode bearbeiten',exact:true}).click();
 await page.getByRole('region',{name:'Anwendung entwickeln',exact:true}).waitFor();
 assert(await page.locator('.cs-private-app').count()===0,'Edit must return to the Code project');
 assert(!writes.length,'Opening an app and its Code entry must only read');
 entry={...entry,definition:{html:'<!doctype html><p>Legacy</p>'}};
 await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByText('Diese Ausführungsart ist in diesem Desktopfenster noch nicht verfügbar.',{exact:true}).waitFor();
 assert(await page.getByRole('button',{name:'Mit OpenCode bearbeiten',exact:true}).count()===0,'Legacy editor boundary changed');
 assert(!errors.length,errors.join(';'));
 return {passed:true,realReact:true,syntheticAPI:true,desktopPublishedApp:true,returnToCode:true,legacyDesktopBoundaryPreserved:true,writes,errors};
}
