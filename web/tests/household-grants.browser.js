async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(ok,message)=>{if(!ok)throw Error(message);};
  const errors=[],calls=[],writes=[];
  const file={id:'20000000-0000-4000-8000-000000000001',name:'Lumen Garantie.pdf',version:7};
  const available={id:'20000000-0000-4000-8000-000000000002',name:'Lumen neuer Beleg.pdf',version:3};
  const plain={id:'10000000-0000-4000-8000-000000000001',can_write:true,kind:'device',title:'Lumen Testgerät',provider:'',reference:'',starts:null,due:null,remind_days:30,notes:'',file_ids:[],linked_files:[],archived:false,revision:1};
  const linked={...plain,id:'10000000-0000-4000-8000-000000000002',title:'Lumen Gerät mit Beleg',due:'2027-06-30',file_ids:[file.id],linked_files:[file]};
  let device=true,areas=['household'],fileStatus=200,records=[plain,linked],holdFiles=false,releaseFiles;
  const profile=()=>({user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'fixture@example.test',admin:false,csrf:'synthetic',...(device?{device_kind:'mobile',capabilities:areas}:{})},can_create:true});
  page.setDefaultTimeout(12000);
  page.on('pageerror',error=>errors.push(error.message));
  page.on('dialog',dialog=>dialog.accept());
  await page.addInitScript(()=>{
    localStorage.setItem('lumen-language','de');
    window.__householdStreams=[];
    window.EventSource=class extends EventTarget{
      constructor(url){super();this.url=url;this.closed=false;window.__householdStreams.push(this);}
      close(){this.closed=true;}
      emit(name,data={}){if(!this.closed)this.dispatchEvent(new MessageEvent(name,{data:JSON.stringify(data)}));}
    };
  });
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    calls.push({path,method});
    const send=json=>route.fulfill({json}).catch(()=>{});
    if(path==='/api/me')return send(profile());
    if(path==='/api/household'&&method==='GET')return send(records);
    if(path.startsWith('/api/household/')&&method==='PUT'){
      const value=request.postDataJSON();writes.push(value);
      if(value.file_ids.length&&!areas.includes('artifacts')&&device)return route.fulfill({status:403,json:{detail:'Diese Gerätefähigkeit ist nicht freigegeben.'}});
      const row={...records.find(r=>r.id===value.id),...value,revision:value.revision+1};records=records.map(r=>r.id===row.id?row:r);return send(row);
    }
    if(path==='/api/files'){
      let finished;
      if(holdFiles){
        holdFiles=false;
        const completed=new Promise(resolve=>finished=resolve);
        await new Promise(resolve=>releaseFiles=async()=>{resolve();await completed;});
      }
      try{return await route.fulfill({status:fileStatus,json:fileStatus===200?[available]:{detail:'Für dieses mobile Gerät nicht freigegeben.'}}).catch(()=>{});}
      finally{finished?.();}
    }
    if(path==='/api/files/'+file.id+'/content')return route.fulfill({status:403,json:{detail:'Diese Gerätefähigkeit ist nicht freigegeben.'}});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'graphite'},enabled:false,revision:0});
    if(path==='/api/notifications/preferences')return send({proactive_push:false,revision:0});
    if(path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/project-collections')return send({items:[],next_offset:null});
    return send([]);
  });
  const title=page.getByRole('heading',{name:'Alles Wichtige für dein Zuhause.',exact:true});
  const chooser=()=>page.getByRole('listbox',{name:'Belege aus Drive auswählen',exact:true});
  const select=async label=>{await page.getByRole('button',{name:label,exact:false}).click();await page.getByRole('textbox',{name:'Titel',exact:true}).waitFor();};
  const filesCount=()=>calls.filter(c=>c.path==='/api/files').length;
  // Actual App profile wiring: household alone never reads or selects Drive files.
  await page.goto(origin+'/?app=household&presentation=mobile');await title.waitFor();
  // A due date in the list stands as the person writes dates, not as it is stored.
  const due=page.locator('.household-due').first();await due.waitFor();
  assert((await due.innerText()).includes('30.06.2027')&&!(await due.innerText()).includes('2027-06-30'),'Stored date in the list: '+await due.innerText());
  await page.getByText('Belege und Fristen bleiben in deinem persönlichen Haushalt. An ein Datum unter „Frist / Termin“ erinnert dich Lumen einmal, so viele Tage vorher, wie bei „Vorlauf in Tagen“ steht. Ist dieser Tag schon vorbei, erinnert dich Lumen am Datum selbst.',{exact:true}).waitFor();
  assert(await page.getByText(/bleiben in diesem Projekt/).count()===0,'Household copy still claims project ownership');
  await select('Lumen Testgerät');
  assert(filesCount()===0,'Household-only view requested Drive');
  assert(await chooser().count()===0,'Household-only view offered file selection');
  assert(await page.getByRole('alert').count()===0,'Household-only initial view shows an unrelated Drive error');
  await page.getByRole('textbox',{name:'Notizen',exact:true}).fill('Lumen ohne Beleg geändert');
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByRole('button',{name:'Speichern',exact:true}).waitFor({state:'visible'});
  await page.waitForFunction(()=>document.querySelector('.household-detail button.primary')?.disabled);
  assert(writes.at(-1).file_ids.length===0,'Plain entry gained a file reference');
  await select('Lumen Gerät mit Beleg');
  await page.getByRole('link',{name:file.name,exact:true}).waitFor();
  await page.getByRole('textbox',{name:'Notizen',exact:true}).fill('Lumen vorhandenen Beleg erhalten');
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'Diese Gerätefähigkeit ist nicht freigegeben.'}).waitFor();
  assert(JSON.stringify(writes.at(-1).file_ids)===JSON.stringify([file.id]),'Save discarded existing file IDs to bypass denied permission');
  assert(await page.getByRole('link',{name:file.name,exact:true}).isVisible(),'Failed save discarded existing linked metadata');
  const denied=await page.evaluate(async id=>(await fetch('/api/files/'+id+'/content')).status,file.id);
  assert(denied===403,'Protected file download was bypassed');
  areas=['household','artifacts'];const beforeArtifacts=filesCount();
  await page.goto(origin+'/?app=household&presentation=mobile');await title.waitFor();await select('Lumen Gerät mit Beleg');
  assert(filesCount()===beforeArtifacts&&await chooser().count()===0,'Artifacts permission incorrectly authorized the Drive catalogue');
  // Revocation purges the mounted restricted App even with a delayed files reply.
  areas=['household','drive'];holdFiles=true;
  const pendingFiles=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/files');
  await page.goto(origin+'/?app=household&presentation=mobile');await pendingFiles;await title.waitFor();
  await page.evaluate(()=>window.__householdStreams.at(-1).emit('permissions'));
  await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();await releaseFiles();
  assert(await page.locator('.household-columns').count()===0,'Revoked session retained household content');
  // With Drive, linked versions and the existing selection path remain available.
  await page.goto(origin+'/?app=household&presentation=mobile');await title.waitFor();await select('Lumen Gerät mit Beleg');
  await chooser().waitFor();await chooser().getByRole('option',{name:available.name+' · v3',exact:true}).waitFor();
  assert(await chooser().inputValue()===file.id,'Existing file selection changed');
  assert(await chooser().getByRole('option',{name:file.name+' · v7',exact:true}).isVisible(),'Existing linked version changed');
  // Claimed permission is not a substitute for an authorized response.
  fileStatus=403;await page.goto(origin+'/?app=household&presentation=mobile');await title.waitFor();
  await page.getByRole('alert').filter({hasText:'Für dieses mobile Gerät nicht freigegeben.'}).waitFor();fileStatus=200;
  // Ordinary browsers carry no device capability restriction.
  device=false;const beforeBrowser=filesCount();await page.goto(origin+'/?app=household');await title.waitFor();await select('Lumen Testgerät');
  await chooser().waitFor();await chooser().getByRole('option',{name:available.name+' · v3',exact:true}).waitFor();
  assert(filesCount()>beforeBrowser,'Unrestricted browser lost the existing files path');
  // Component-level prop changes must not be blocked by another pending load.
  holdFiles=true;const inFlight=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/files');
  await page.goto(origin+'/tests/household-grants.html');await inFlight;await select('Lumen Gerät mit Beleg');
  await page.getByRole('textbox',{name:'Notizen',exact:true}).fill('Lumen Entwurf bleibt erhalten');
  await page.evaluate(()=>window.householdFixture.files(false));await chooser().waitFor({state:'detached'});await releaseFiles();
  assert(await page.getByRole('textbox',{name:'Notizen',exact:true}).inputValue()==='Lumen Entwurf bleibt erhalten','Capability change discarded the draft');
  assert(await page.getByRole('link',{name:file.name,exact:true}).isVisible(),'Capability change removed the saved linked file');
  assert(await page.getByRole('alert').count()===0,'Aborted read became a visible error');
  const beforeGrant=filesCount();await page.evaluate(()=>window.householdFixture.files(true));
  await chooser().getByRole('option',{name:available.name+' · v3',exact:true}).waitFor();
  assert(filesCount()===beforeGrant+1,'Regranted Drive did not start a fresh read');
  assert(await chooser().inputValue()===file.id,'Grant transition discarded selected file IDs');
  await page.evaluate(()=>window.householdFixture.files(false));await chooser().waitFor({state:'detached'});
  holdFiles=true;const unmountRead=page.waitForRequest(r=>new URL(r.url()).pathname==='/api/files');
  await page.evaluate(()=>window.householdFixture.files(true));await unmountRead;
  await page.evaluate(()=>window.householdFixture.unmount());await title.waitFor({state:'detached'});await releaseFiles();
  assert(errors.length===0,errors.join('\n'));
  return {passed:true,apiMocked:true,householdOnlyNoFiles:true,plainSave:true,linkedSave403PreservesIds:true,protectedDownload403:true,driveSelectorAndVersions:true,unrestrictedBrowser:true,files403Visible:true,revocationPurges:true,lateFilesAborted:true,draftPreservedAcrossGrants:true,regrantFetchesFresh:true,unmountAborts:true,errors};
}
