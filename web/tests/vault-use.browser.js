async (page) => {
 await page.setViewportSize({width:1120,height:1060});
 const checks=[],assert=(v,m)=>{if(!v)throw Error(m)},base='http://127.0.0.1:18684';
 const status=()=>page.evaluate(()=>window.useFixture.status());
 const patch=value=>page.evaluate(value=>window.useFixture.patch(value),value);
 const fresh=async(query='')=>{await page.goto(base+'/tests/vault-use.html'+query);await page.getByRole('heading',{name:'Lumen Vault Werkzeugtest',exact:true}).waitFor();};
 for(const theme of ['glass','graphite','atelier','midnight']) {
   await fresh();await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
   const s=await status();assert(s.versions===0&&s.loads===0&&s.secretReads===0,'blocked target touched vault');
   assert(await page.getByRole('button',{name:'Dieses Dienstziel zulassen',exact:true}).isDisabled(),'HTTP grant without explicit consent');
   await page.waitForFunction(()=>{const el=[...document.querySelectorAll('dialog button')].find(el=>el.textContent==='Später');return el&&getComputedStyle(el).color===getComputedStyle(el.closest('dialog')).color;});
   await page.evaluate(()=>document.fonts.ready);
   assert(await page.getByRole('button',{name:'Später',exact:true}).evaluate(el=>getComputedStyle(el).color===getComputedStyle(el.closest('dialog')).color),'theme action text contrast');
   await page.screenshot({path:'ARTIFACT_ROOT/ui-blocked-'+theme+'.png',fullPage:true});
   checks.push(theme+': exact plan visible before vault/FaceID; HTTP explicit target checkbox');
 }
 await page.getByRole('checkbox').check();await page.getByRole('button',{name:'Dieses Dienstziel zulassen',exact:true}).click();
 await page.getByRole('textbox',{name:'Masterpassphrase',exact:true}).waitFor();
 let s=await status();assert(s.origins===1&&s.approve===0&&s.loads===0,'target approval unlocked/executed action');
 checks.push('one exact origin approval; vault remains locked; no action execution');
 await fresh();await patch({can_approve_target:false});
 await page.getByText('Eine gekoppelte App erhält dadurch keine Verwaltungsrechte.',{exact:false}).waitFor();
 assert(await page.getByRole('button',{name:'Dieses Dienstziel zulassen',exact:true}).count()===0,'revoked admin CTA survived');
 checks.push('visible pending request refreshes current target/admin metadata');
 for(const changed of [{target_approval_required:true},{expired:true},{state:'declined'},{entry_id:'changed'}]) {
   await fresh('?mode=assistant&ready=1');await page.getByRole('checkbox').check();await patch(changed);
   await page.getByRole('button',{name:'Diesen Ablauf einmal erlauben',exact:true}).click();
   await page.getByRole('alert').waitFor();s=await status();assert(s.secretReads===0&&s.approve===0,'stale request leaked credentials');
   checks.push('fresh authorization before credentials: '+Object.keys(changed)[0]);
 }
 await fresh('?mode=assistant&ready=1');await page.getByRole('checkbox').check();
 await page.getByRole('button',{name:'Diesen Ablauf einmal erlauben',exact:true}).click();
 await page.waitForFunction(()=>window.useFixture.status().approve===1);
 s=await status();assert(s.secretReads===1&&s.cleared===true&&s.delays===null,'credentials not once/cleared');checks.push('one explicit plan approval; temporary credential fields cleared');
 await fresh('?mode=assistant&ready=1&delay=1');const wait=page.getByText('Vor diesem Schritt warten:',{exact:false});await wait.waitFor();
 assert(await wait.count()===1,'wait not shown exactly once');await page.getByRole('checkbox').check();
 await page.getByRole('button',{name:'Diesen Ablauf einmal erlauben',exact:true}).click();
 await page.waitForFunction(()=>window.useFixture.status().approve===1);
 s=await status();assert(JSON.stringify(s.delays)==='[0,1500]','approval did not acknowledge the shown waits');checks.push('timed plan shows each wait and acknowledges exactly it');
 await fresh('?mode=native&ready=1');await page.getByRole('button',{name:'Mit Face ID oder Touch ID entsperren',exact:true}).waitFor();await patch({target_approval_required:true});
 await page.getByRole('button',{name:'Mit Face ID oder Touch ID entsperren',exact:true}).click();await page.getByRole('alert').waitFor();
 s=await status();assert(s.loads===0&&s.approve===0,'revoked target invoked FaceID');checks.push('fresh target gate before native FaceID load');
 await fresh('?mode=native&ready=1');await page.getByRole('button',{name:'Mit Face ID oder Touch ID entsperren',exact:true}).click();
 await page.getByText('Im Browser entsperrt',{exact:true}).waitFor();s=await status();assert(s.loads===1&&s.approve===0,'FaceID executed action');
 await page.getByRole('checkbox').check();await page.getByRole('button',{name:'Diesen Ablauf einmal erlauben',exact:true}).click();
 await page.waitForFunction(()=>window.useFixture.status().approve===1);checks.push('native bridge unlock then separate explicit exact plan approval');
 await fresh('?flow=1');
 await page.getByText('Formulardaten: application/x-www-form-urlencoded',{exact:true}).waitFor();
 assert(await page.locator('code').filter({hasText:'flow ← /flow_id'}).count()===1,'capture reference not reviewable');
 assert(await page.locator('code').filter({hasText:'/session/{flow}'}).count()===1,'symbolic path not reviewable');
 checks.push('generic response references and form encoding visible in exact plan');
 await fresh('?mode=native');await page.setViewportSize({width:390,height:844});
 assert(await page.getByRole('button',{name:'Dieses Dienstziel zulassen',exact:true}).count()===0,'mobile admin privilege');
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'390px horizontal overflow');
 await page.screenshot({path:'ARTIFACT_ROOT/ui-narrow.png',fullPage:true});checks.push('paired mobile prerequisite at390px, no admin grant/overflow');
 // Exercise the actual mobile entry point and strict query selection, not only a component harness.
 let useReads=0,declines=0;
 const id='f10a2026-1022-4000-8000-000000000029',owner='f10a2026-1022-4000-8000-000000000001';
 await page.route('**/api/**',async route=>{
   const path=new URL(route.request().url()).pathname;
   let body;
   if(path==='/api/me')body={user:{id:owner,name:'Lumen Test',email:'test@synthetic.invalid',csrf:'synthetic',admin:false},can_create:false};
   else if(path==='/api/vault/assistant/requests/'+id){useReads++;body={id,scope:'personal',version_id:'f10a2026-1022-4000-8000-000000000002',entry_id:'test',title:'Lumen Vault Werkzeugtest',origin:'http://synthetic-service.invalid:8123',action:{kind:'http',requests:[{method:'GET',path:'/status',body:null}]},reason:'Synthetische Prüfung',state:declines?'declined':'pending',expired:false,target_approval_required:true,can_approve_target:false};}
   else if(path==='/api/vault/assistant/requests/'+id+'/decline'){declines++;body={ok:true};}
   else throw Error('unexpected mobile API '+path);
   await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
 });
 await page.goto(base+'/mobile-vault.html?vault_request='+id);await page.getByRole('heading',{name:'Lumen Vault Werkzeugtest',exact:true}).waitFor();
 for(const theme of ['glass','graphite','atelier','midnight']) {
   await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
   await page.waitForFunction(()=>{const el=document.querySelector('.mobile-vault-request button.secondary');return el&&getComputedStyle(el).color===getComputedStyle(document.querySelector('main')).color;});
   assert(await page.locator('.mobile-vault-request h1').evaluate(el=>getComputedStyle(el).fontSize==='26px'),'mobile request title too large');
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'actual mobile request overflow');
   await page.screenshot({path:'ARTIFACT_ROOT/ui-mobile-'+theme+'.png',fullPage:true});
 }
 checks.push('actual mobile request compact26px heading and no overflow in four Panorama themes');
 await page.getByRole('button',{name:'Ablehnen',exact:true}).click();await page.getByText('Diese Anfrage ist nicht mehr offen.',{exact:true}).waitFor();
 assert(declines===1,'mobile cannot decline blocked target');checks.push('actual mobile page opens exact authorized use and declines blocked intent');
 for(const suffix of ['?vault_request=invalid','?vault_request='+id+'&vault_request='+id,'?vault_request='+id+'&other=1','?vault_request='+id+'#fragment']) {
   const before=useReads;await page.goto(base+'/mobile-vault.html'+suffix);await page.getByText('Diese Anfrage ist nicht gültig.',{exact:true}).waitFor();assert(useReads===before,'invalid query fetched a vault request');
 }
 checks.push('mobile rejects invalid/duplicate/extra/fragment request selection');
 await page.unroute('**/api/**');
 return checks;
}
