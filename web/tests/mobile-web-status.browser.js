async page => {
 const assert=(value,message)=>{if(!value)throw Error(message);};
 const origin=new URL(page.url()).origin,calls=[],errors=[];
 let status=200,areas=['household'],holdMe=false,releaseMe;
 const profile=()=>({user:{id:'mobile-status-fixture',name:'Test',email:'mobile-status@test.invalid',admin:false,csrf:'fixture',device_kind:'mobile',capabilities:areas},can_create:false});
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
  if(path==='/api/me'){
   if(holdMe){holdMe=false;await new Promise(resolve=>releaseMe=resolve);}
   return route.fulfill({status,json:status===200?profile():{detail:'Sitzung nicht verfügbar.'}});
  }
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
 await page.evaluate(()=>document.fonts.ready);
 assert(await page.evaluate(()=>[...document.fonts].some(font=>font.family.replaceAll('"','')==='DM Sans'&&font.weight==='400'&&font.status==='loaded')),'Production font did not load');
 await page.screenshot({path:'output/playwright/mobile-web-status/connected.png',fullPage:true});
 // HTTP failure stays visible; a healthy event channel must not hide it.
 await page.waitForTimeout(300);const idleCalls=calls.length;await page.waitForTimeout(4500);assert(calls.length===idleCalls,'Connected idle mobile view still polls: '+calls.slice(idleCalls).join(','));
 status=503;await emit('reset',{id:1,reason:'changed',areas:['household']});
 await footer.getByText('Verbindung unterbrochen',{exact:true}).waitFor();
 status=200;await emit('reset',{id:2,reason:'changed',areas:['household']});await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
 // A good HTTP poll must not hide a broken event transport either.
 await page.evaluate(()=>window.__mobileStreams.at(-1).fail());
 await footer.getByText('Live-Aktualisierung unterbrochen',{exact:true}).waitFor();
 await page.waitForTimeout(4500);
 assert(await footer.getByText('Live-Aktualisierung unterbrochen',{exact:true}).isVisible(),'HTTP polling hid a live-channel failure');
 await page.screenshot({path:'output/playwright/mobile-web-status/live-interrupted.png',fullPage:true});
 await emit('ready',{cursor:4,areas:['household']});
 await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
 // A reconnect's ready frame can be the only notice of offline grant changes.
 await page.evaluate(()=>window.__mobileStreams.at(-1).fail());
 await emit('ready',{cursor:4,areas:[]});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).count()===0,'Reconnect retained protected content after lost grants');
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('ready',{areas:['household']});
 await footer.getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
 // An old successful response cannot resurrect a revoked view.
 holdMe=true;
 const pendingMe=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/me');
 await emit('ready',{areas:['household']});await pendingMe;
 await emit('permissions',{reason:'changed'});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 releaseMe();await page.waitForTimeout(350);
 assert(await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).count()===0,'Permission change retained protected content');
 assert(await page.locator('input[type=password]').count()===0,'Restricted WebView offered unrestricted login');
 assert(await page.evaluate(()=>window.__mobileStreams.at(-1).closed),'Revoked stream remained open');
 assert(await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).isVisible(),'Late profile response reopened protected content');
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('ready',{areas:['household']});areas=[];await emit('reset',{id:5,areas:[]});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();areas=['household'];
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('ready',{areas:['household']});status=401;await emit('reset',{id:6,areas:['household']});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.locator('input[type=password]').count()===0,'Expired mobile session offered unrestricted login');
 await isolated();status=200;
 await page.goto(origin+'/?app=household&presentation=mobile');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await emit('revoked');await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.evaluate(()=>window.__mobileStreams.at(-1).closed),'Revoked session retained its stream');
 // Ordinary browser sessions retain the existing global status flow.
 calls.length=0;const globalHealth=page.waitForRequest(request=>new URL(request.url()).pathname==='/api/health');
 await page.goto(origin+'/?app=household');
 await page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true}).waitFor();
 await globalHealth;
 assert(calls.includes('/api/health')&&calls.includes('/api/me'),'Normal browser status flow changed');
 assert(!calls.includes('/api/tasks'),'Household loaded an unrelated task list');
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,apiMocked:true,mobileRouteOnly:true,http503Visible:true,httpRecovery:true,liveErrorVisibleAcrossPoll:true,reconnectGrantLossPurges:true,resetGrantLossPurges:true,lateProfileCannotReopen:true,permissionPurge:true,expiredSessionBlocked:true,revokedSessionBlocked:true,normalBrowserUnchanged:true,productionFont:true,screenshots:['output/playwright/mobile-web-status/connected.png','output/playwright/mobile-web-status/live-interrupted.png']};
}
