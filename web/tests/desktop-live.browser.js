async page => {
 const origin=new URL(page.url()).origin,calls=[],errors=[];
 await page.goto('about:blank');await page.unrouteAll({behavior:'wait'});
 page.on('pageerror',error=>errors.push(error.message));
 await page.addInitScript(()=>{
  localStorage.setItem('lumen-language','de');window.__desktopStreams=[];
  window.EventSource=class extends EventTarget{constructor(url){super();this.url=url;window.__desktopStreams.push(this);}close(){this.closed=true;}emit(name,data){if(!this.closed)this.dispatchEvent(new MessageEvent(name,{data:JSON.stringify(data)}));}};
 });
 await page.route('**/api/**',route=>{
  const p=new URL(route.request().url()).pathname;calls.push(p);
  if(p==='/api/me')return route.fulfill({json:{user:{id:'desktop-fixture',name:'Test',email:'desktop@test.invalid',admin:false,csrf:'fixture',device_kind:'desktop',desktop_app:'notes',capabilities:['notes']},can_create:true}});
  return route.fulfill({json:[]});
 });
 await page.goto(origin+'/?app=note&presentation=desktop');
 await page.getByRole('textbox',{name:'Notizen finden',exact:true}).waitFor();
 const emit=(name,data)=>page.evaluate(({name,data})=>window.__desktopStreams.at(-1).emit(name,data),{name,data});
 await emit('ready',{areas:['notes']});await emit('reset',{areas:['notes'],id:0,reason:'initial'});
 await page.waitForTimeout(300);const before=calls.length;
 await page.waitForTimeout(5500);
 if(calls.length!==before)throw Error('Connected Desktop Notes still polls: '+calls.slice(before).join(','));
 await emit('invalidate',{id:1,area:'notes',kind:'document.changed'});
 await page.waitForTimeout(300);
 if(!calls.slice(before).includes('/api/documents'))throw Error('Document event failed to refresh Notes');
 if(!await page.evaluate(()=>window.__desktopStreams.every(s=>s.url==='/api/desktop/events/stream')))throw Error('Desktop used an unbound event route');
 await emit('revoked',{});
 await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 if(await page.getByRole('textbox',{name:'Notizen finden',exact:true}).count())throw Error('Revoked Notes remained visible');
 if(errors.length)throw Error(errors.join('\n'));
 return {passed:true,idleCalls:0,documentInvalidation:true,appScopedStream:true,revocationPurges:true};
}
