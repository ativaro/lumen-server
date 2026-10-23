async page => {
 const assert=(value,message)=>{if(!value)throw Error(message);};
 const origin=new URL(page.url()).origin,calls=[],errors=[];
 let status=200;
 const profile={user:{id:'mobile-status-fixture',name:'Test',email:'mobile-status@test.invalid',admin:false,csrf:'fixture',device_kind:'mobile',capabilities:['household']},can_create:false};
 page.setDefaultTimeout(12000);page.on('pageerror',e=>errors.push(e.message));
 await page.addInitScript(()=>{
  localStorage.setItem('lumen-language','de');
  window.__mobileStreams=[];
  window.EventSource=class extends EventTarget {
   constructor(url){super();this.url=url;this.closed=false;window.__mobileStreams.push(this);}
   close(){this.closed=true;}
   emit(name,data={}){if(!this.closed)this.dispatchEvent(new MessageEvent(name,{data:JSON.stringify(data)}));}
   fail(){if(!this.closed)this.onerror?.(new Event('error'));}
  };
 });
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname;calls.push(path);
  if(path==='/api/me')return route.fulfill({status,json:status===200?profile:{detail:'Sitzung nicht verfügbar.'}});
  if(path==='/api/household')return route.fulfill({json:[]});
  return route.fulfill({status:403,json:{detail:'Für dieses mobile Gerät nicht freigegeben.'}});
 });
 const footer=page.locator('.statusbar');
 const emit=async(name,data={})=>page.evaluate(({name,data})=>window.__mobileStreams.at(-1).emit(name,data),{name,data});
 const isolated=async()=>{
  assert(!calls.some(path=>['/api/tasks','/api/health','/api/events/stream','/api/sync-preferences'].includes(path)),'Mobile view requested a global or unrelated endpoint');
  assert(await page.evaluate(()=>window.__mobileStreams.every(s=>s.url==='/api/mobile/events/stream')),'Wrong mobile event route');
 };
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await footer.getByText('Live-Aktualisierung wird verbunden …',{exact:true}).waitFor();
 await emit('ready',{cursor:0,areas:['household']});await emit('reset',{id:0,reason:'initial',areas:['household']});
 await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();await isolated();
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:'output/playwright/mobile-web-status/connected.png',fullPage:true});
 // HTTP failure stays visible; a healthy event channel must not hide it.
 status=503;
 await footer.getByText('Verbindung unterbrochen',{exact:true}).waitFor();
 status=200;await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
 // A good HTTP poll must not hide a broken event transport either.
 await page.evaluate(()=>window.__mobileStreams.at(-1).fail());
 await footer.getByText('Live-Aktualisierung unterbrochen',{exact:true}).waitFor();
 await page.waitForTimeout(4500);
 assert(await footer.getByText('Live-Aktualisierung unterbrochen',{exact:true}).isVisible(),'HTTP polling hid a live-channel failure');
 await page.screenshot({path:'output/playwright/mobile-web-status/live-interrupted.png',fullPage:true});
 await emit('ready',{cursor:4,areas:['household']});
 await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
 await emit('permissions',{reason:'changed'});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).count()===0,'Permission change retained protected content');
 assert(await page.locator('input[type=password]').count()===0,'Restricted WebView offered unrestricted login');
 assert(await page.evaluate(()=>window.__mobileStreams.at(-1).closed),'Revoked stream remained open');
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('ready');status=401;
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.locator('input[type=password]').count()===0,'Expired mobile session offered unrestricted login');
 await isolated();status=200;
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('revoked');await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.evaluate(()=>window.__mobileStreams.at(-1).closed),'Revoked session retained its stream');
 // Ordinary browser sessions retain the existing global status flow.
 calls.length=0;await page.goto(origin+'/?app=household');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await page.waitForRequest(request=>new URL(request.url()).pathname==='/api/health').catch(()=>{});
 assert(calls.includes('/api/health')&&calls.includes('/api/tasks'),'Normal browser status flow changed');
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,apiMocked:true,mobileRouteOnly:true,http503Visible:true,httpRecovery:true,liveErrorVisibleAcrossPoll:true,permissionPurge:true,expiredSessionBlocked:true,revokedSessionBlocked:true,normalBrowserUnchanged:true,screenshots:['output/playwright/mobile-web-status/connected.png','output/playwright/mobile-web-status/live-interrupted.png']};
}
