async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  await page.goto('about:blank'); await page.unrouteAll({behavior:'wait'});
  const errors=[],writes=[], owner={id:'owner',name:'Anita Beispiel'},recipient={id:'reader',name:'Sam Beispiel',email:'sam@test.invalid'};
  page.on('pageerror',e=>errors.push(e.message));page.on('console',e=>{if(e.type()==='error'&&!(e.text().includes('409 (Conflict)')&&e.location().url.startsWith(origin+'/api/drive/shares/')))errors.push(e.text());});
  const assert=(ok,text)=>{if(!ok)throw Error(text);};
  const uuid=n=>'00000000-0000-4000-8000-'+String(n).padStart(12,'0');
  const now='2026-10-23T08:00:00Z',folder={id:uuid(1),name:'Gemeinsame Planung',parent_id:null,revision:1,trashed:false,count:1};
  const file={id:uuid(2),family:uuid(2),name:'Anforderungen.pdf',mime:'application/pdf',size:400,version:1,revision:1,current:true,trashed:false,folder_id:folder.id,created:now,updated:now};
  const grants=new Map();let receiver=false, stale=false,serial=10;
  await page.route('**/api/**',route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p.startsWith('/api/drive/shares/')) {
      const parts=p.split('/'),key=parts[4]+':'+parts[5],rows=grants.get(key)||[];
      if(req.method()==='GET')return route.fulfill({json:{owner,can_manage:!receiver,revision:1,members:rows,inherited:[]}});
      assert(!receiver,'recipient cannot write shares');writes.push(p);
      assert(req.headers()['x-lumen-csrf']==='fixture','sharing uses CSRF');
      if(stale){stale=false;return route.fulfill({status:409,json:{detail:'Freigabe inzwischen geändert. Bitte neu laden.'}});}
      if(req.method()==='POST') {
        const body=req.postDataJSON();assert(Object.keys(body).filter(k=>k!=='share_id').sort().join(',')==='email,revision,role'&&body.revision===1&&['reader','editor'].includes(body.role),'exact selected target and revision');
        if(body.email!==recipient.email)return route.fulfill({status:400,json:{detail:'Aktives anderes Lumen-Konto auf diesem Server erforderlich.'}});
        const old=rows.find(r=>r.recipient.id===recipient.id);if(old)assert(body.share_id===old.id,'current grant identity for role change');const grant={id:uuid(serial++),recipient,role:body.role,created:now};grants.set(key,[grant]);return route.fulfill({json:grant});
      }
      assert(req.method()==='DELETE'&&new URL(req.url()).searchParams.get('revision')==='1','revision-bound removal');
      grants.set(key,rows.filter(row=>row.id!==parts[6]));return route.fulfill({json:{ok:true}});
    }
    assert(req.method()==='GET','no unrelated fixture writes');
    if(p==='/api/me')return route.fulfill({json:{user:{...(receiver?recipient:owner),email:'fixture@test.invalid',csrf:'fixture',admin:false},can_create:true}});
    if(p==='/api/drive/browse')return route.fulfill({json:{items:[{...file,can_write:!receiver,shared_with_me:receiver}],folders:[{...folder,can_write:!receiver,shared_with_me:receiver}],next_offset:null,matches:[]}});
    if(p==='/api/files-storage')return route.fulfill({json:{used:400,files:400,application:0,limit:10000}});
    if(p==='/api/photos/settings')return route.fulfill({json:{supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[],can_create:true}});
    if(p==='/api/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
    if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(p==='/api/notifications')return route.fulfill({json:{items:[],unread:0,next:null}});
    if(p==='/api/conversations')return route.fulfill({json:{items:[],next:null}});
    if(p==='/api/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{}}});
    if(p==='/api/persona')return route.fulfill({json:{presets:[],profile:{}}});
    if(p==='/api/files/'+file.id)return route.fulfill({json:{...file,can_write:!receiver}});
    if(p.endsWith('/versions'))return route.fulfill({json:[file]});
    return route.fulfill({json:[]});
  });
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=files');
  const drive=page.getByRole('region',{name:'Lumen Drive',exact:true});
  await drive.getByRole('navigation',{name:'Ordner',exact:true}).getByRole('button',{name:folder.name,exact:true}).click();
  const opener=drive.getByRole('button',{name:'Ordner teilen',exact:true});await opener.click();
  const share=page.getByRole('dialog',{name:'Ordner teilen',exact:true});await share.getByText(owner.name,{exact:true}).waitFor();
  await share.getByRole('textbox',{name:'Person hinzufügen',exact:true}).fill(recipient.email);
  await share.getByRole('button',{name:'Freigeben',exact:true}).click();await share.getByText(recipient.email,{exact:true}).waitFor();
  assert(await share.getByText('Ansehen und herunterladen',{exact:true}).count()===1,'clear read-only permission');
  const right=share.getByRole('combobox',{name:'Zugriffsrecht: '+recipient.name,exact:true});
  await right.selectOption('editor');await share.getByText('Bearbeiten',{exact:true}).filter({visible:true}).first().waitFor();
  assert(await right.inputValue()==='editor','editor selected');
  await right.selectOption('reader');await share.getByText('Ansehen und herunterladen',{exact:true}).waitFor();
  await page.evaluate(()=>document.fonts.ready);
  for(const theme of ['glass','graphite','atelier','midnight']) {
    await page.evaluate(theme=>{document.documentElement.dataset.theme=theme;},theme);
    await page.evaluate(async()=>{await Promise.race([new Promise(r=>setTimeout(r,2000)), Promise.all(document.getAnimations().filter(a=>a.effect?.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))]);});
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:width<=390?844:1000});
      assert(await share.evaluate(e=>{const r=e.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth+1;}),'dialog bounds at '+width);
      await page.screenshot({path:'output/playwright/drive-sharing-'+theme+'-'+width+'.png'});
    }
  }
  await page.setViewportSize({width:1440,height:1000});
  stale=true;await share.getByRole('button',{name:'Freigabe entfernen: '+recipient.name,exact:true}).click();
  await share.getByRole('alert').waitFor();assert(await share.getByText(recipient.email,{exact:true}).count()===1,'conflict keeps current grant visible');
  await share.getByRole('button',{name:'Freigabe entfernen: '+recipient.name,exact:true}).click();await share.getByText(recipient.email,{exact:true}).waitFor({state:'hidden'});
  await page.keyboard.press('Escape');await share.waitFor({state:'hidden'});
  assert(await opener.evaluate(e=>e===document.activeElement),'native dialog returns focus');
  receiver=true;await page.goto(origin+'/?app=files');await drive.getByRole('button',{name:'Mit mir geteilt',exact:true}).click();
  await drive.getByRole('button',{name:/^Anforderungen.pdf/}).waitFor();
  assert(await drive.getByRole('button',{name:'Hochladen',exact:true}).isDisabled(),'shared root is read-only');
  await page.goto(origin+'/?app=files&folder='+folder.id);
  await drive.getByRole('button',{name:'Ordner teilen',exact:true}).click();await share.getByText(owner.name,{exact:true}).waitFor();
  assert(await share.getByRole('textbox').count()===0&&!await share.getByRole('button',{name:'Freigeben',exact:true}).count(),'recipient can view access without resharing');
  await share.getByText('Nur der Eigentümer kann Freigaben ändern.',{exact:true}).waitFor();
  await share.getByRole('button',{name:'Schließen',exact:true}).click();
  assert(!errors.length,'no browser errors: '+errors.join(';'));
  return {passed:true,themes:4,widths:[320,390,1440],ownerAndRecipient:true,csrf:true,editorChoice:true,conflicts:true,focus:true,folderLink:true,writes:writes.length,errors};
}
