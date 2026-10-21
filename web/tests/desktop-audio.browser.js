async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const user='30000000-0000-4000-8000-000000000001',fileId='40000000-0000-4000-8000-000000000001';
  const taskId='20000000-0000-4000-8000-000000000001',noteId='50000000-0000-4000-8000-000000000001';
  const wav=Buffer.alloc(44+32000);wav.write('RIFF');wav.writeUInt32LE(wav.length-8,4);wav.write('WAVEfmt ',8);
  wav.writeUInt32LE(16,16);wav.writeUInt16LE(1,20);wav.writeUInt16LE(1,22);wav.writeUInt32LE(16000,24);
  wav.writeUInt32LE(32000,28);wav.writeUInt16LE(2,32);wav.writeUInt16LE(16,34);wav.write('data',36);wav.writeUInt32LE(32000,40);
  let records=[],saves=0,archives=0,recordings=[],jobs=[],uploads=0,transcriptions=0,scripts=0,details=0,heldContent=null,holdContent=false;
  let task={id:taskId,title:'Lumen Besprechung',kind:'transcription',prompt:'Aufnahme transkribieren',state:'queued',revision:1,can_write:true,actor_id:user,created:'2026-10-21T10:00:00Z',error:null,result:null,attachments:[]};
  const calls=[],blocked=[],errors=[];
  page.setDefaultTimeout(15000);page.on('pageerror',error=>errors.push(error.message));
  await page.unroute('**/api/**');
  await page.route('**/api/**',route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();calls.push({path,method});
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:user,name:'Lumen Prüfung',email:'fixture@invalid.test',admin:false,csrf:'synthetic',desktop_app:'audio'},can_create:true});
    if(path==='/api/media/records') {
      if(method==='GET')return send(records.filter(row=>row.archived===(url.searchParams.get('archived')==='true')));
      if(method==='POST'){saves++;const payload=request.postDataJSON();const row={...payload,revision:1,archived:false};records=[row];return send(row);}
    }
    if(path.startsWith('/api/media/records/')){
      const row=records.find(row=>path.split('/')[4]===row.id);
      if(!row)return route.fulfill({status:404,json:{detail:'Audio record not found'}});
      if(method==='PATCH'){archives++;Object.assign(row,request.postDataJSON(),{revision:row.revision+1});return send(row);}
      if(method==='PUT'){saves++;Object.assign(row,request.postDataJSON(),{revision:row.revision+1});return send(row);}
      return send(row);
    }
    if(path==='/api/media/library')return send(url.searchParams.has('name')?[]:recordings);
    if(path==='/api/media/tasks')return send(jobs);
    if(path==='/api/speech/status')return send({ready:true});
    if(path==='/api/voice/status')return send({ready:true,resources:true});
    if(path==='/api/media/recordings'&&method==='POST'){
      assert(request.headers()['content-type']==='audio/wav','Upload must retain audio MIME');
      assert(request.headers()['x-lumen-csrf']==='synthetic','Upload lacks CSRF');
      assert(request.postDataBuffer().subarray(0,4).toString()==='RIFF','Upload is not raw WAV');
      uploads++;const recording={id:fileId,name:url.searchParams.get('name'),mime:'audio/wav',size:wav.length,sha256:'0'.repeat(64),version:1};
      recordings=[recording];return send(recording);
    }
    if(path==='/api/media/recordings/'+fileId)return send({id:fileId,name:'Lumen Aufnahme.wav',mime:'audio/wav',size:wav.length});
    if(path==='/api/media/recordings/'+fileId+'/content'){
      if(holdContent){heldContent=route;holdContent=false;return;}
      return route.fulfill({contentType:'audio/wav',body:wav});
    }
    if(path==='/api/media/transcribe'){transcriptions++;jobs=[task];return send(task);}
    if(path==='/api/media/script'){scripts++;return send(task);}
    if(path==='/api/tasks/'+taskId){details++;task={...task,state:'completed',revision:2,result:'## Besprechung\n\n| Thema | Ergebnis |\n| --- | --- |\n| Termin | Freitag bestätigt |\n\n- [x] Zusammenfassung bereit'};jobs=[task];return send(task);}
    if(path==='/api/tasks/'+taskId+'/events')return send([{id:1,kind:'task.created',created:task.created,payload:{}}]);
    if(path==='/api/tasks/'+taskId+'/tools')return send([]);
    if(path==='/api/tasks/'+taskId+'/sources')return send({items:[],unavailable:0});
    if(path==='/api/tasks/'+taskId+'/history')return send([]);
    if(path==='/api/context/sources')return send({items:[],next_offset:null});
    blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unexpected route in Audio app'}});
  });
  await page.goto(origin+'/?app=media&presentation=desktop');
  const upload=page.getByLabel('Aufnahme hochladen',{exact:true});await upload.waitFor();
  await page.waitForFunction(()=>typeof window.__lumenImportAudio==='function');
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).first().waitFor({state:'visible'});
  await upload.setInputFiles({name:'Lumen Aufnahme.wav',mimeType:'audio/wav',buffer:wav});
  const select=page.getByRole('button',{name:/Lumen Aufnahme.wav/});await select.click();
  await page.getByLabel('Aufnahme abspielen',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Lokal transkribieren',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:task.title,exact:true});await dialog.waitFor();
  await dialog.getByRole('heading',{name:'Besprechung',exact:true}).waitFor();
  assert(new URL(page.url()).searchParams.get('app')==='media','Result navigated outside Audio');
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  const field=page.getByRole('textbox',{name:'Transkript',exact:true});await field.fill('Mein bestehender Entwurf');
  await page.evaluate(()=>window.confirm=()=>false);
  assert(await page.evaluate(()=>window.__lumenImportAudio({mode:'radio',text:'Nicht übernehmen',attachments:[]}))===false,'Rejected import was accepted');
  assert(await field.inputValue()==='Mein bestehender Entwurf','Rejected import erased the draft');
  assert(await page.evaluate(()=>window.__lumenAudioMode('invalid'))===false,'Invalid mode accepted');
  assert(await page.evaluate(()=>window.__lumenImportAudio({mode:'radio',text:'',attachments:[],path:'/home/private'}))===false,'Local path accepted');
  await page.evaluate(()=>window.confirm=()=>true);
  assert(await page.evaluate(noteId=>window.__lumenImportAudio({mode:'radio',text:'Mein Hörstück',attachments:[{id:noteId,kind:'note',revision:1,mode:'reference',title:'Lumen Quelle'}]}),noteId)===true,'Valid draft import failed');
  const radio=page.getByRole('textbox',{name:'Quelltext',exact:true});assert(await radio.inputValue()==='Mein Hörstück','Imported text missing');
  assert(await page.getByText('Lumen Quelle',{exact:true}).isVisible(),'Imported source title missing');
  assert(scripts===0,'Native draft hook submitted a model job');
  await page.evaluate(()=>window.confirm=()=>true);holdContent=true;
  const pending=page.evaluate(fileId=>window.__lumenImportAudio({mode:'meeting',text:'Überholter Import',attachments:[],recording:fileId}),fileId);
  for(let i=0;!heldContent&&i<50;i++)await page.waitForTimeout(20);
  assert(heldContent,'Expected delayed recording response');
  await radio.fill('Währenddessen weitergeschrieben');
  await heldContent.fulfill({contentType:'audio/wav',body:wav});
  assert(await pending===false,'Late recording import overwrote a newer draft');
  assert(await radio.inputValue()==='Währenddessen weitergeschrieben','Newer draft was lost');
  const savedText='test\n\n\n\n\ntest1';
  await radio.fill(savedText);await page.getByRole('textbox',{name:'Audio-Titel',exact:true}).fill('Lumen Hörstück');
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  for(let i=0;!records.length&&i<50;i++)await page.waitForTimeout(20);
  assert(records.length===1&&saves===1,'Record was not persisted exactly once');
  assert(await page.getByRole('button',{name:'Speichern',exact:true}).isDisabled(),'Saved record is still dirty');
  await page.getByRole('button',{name:'In Papierkorb verschieben: Lumen Hörstück',exact:true}).click();
  await page.getByRole('button',{name:'Papierkorb',exact:true}).click();
  await page.getByRole('button',{name:'Wiederherstellen: Lumen Hörstück',exact:true}).click();
  await page.getByRole('button',{name:'Zurück',exact:true}).click();
  await page.getByRole('button',{name:'Lumen Hörstück',exact:true}).waitFor();
  assert(archives===2,'Trash/restore was not persisted');
  await page.goto(origin+'/?app=media&record='+records[0].id+'&presentation=desktop');
  await page.getByRole('textbox',{name:'Quelltext',exact:true}).waitFor();
  for(let i=0;await page.getByRole('textbox',{name:'Quelltext',exact:true}).inputValue()!==savedText&&i<50;i++)await page.waitForTimeout(20);
  assert(await page.getByRole('textbox',{name:'Quelltext',exact:true}).inputValue()===savedText,'Reopen lost blank lines or content');
  assert(await page.getByRole('textbox',{name:'Audio-Titel',exact:true}).inputValue()==='Lumen Hörstück','Reopen lost the title');
  assert(scripts===0,'Saving/reopening submitted AI work');
  records.push({id:'60000000-0000-4000-8000-000000000001',title:'Lumen '+ 'a'.repeat(190),mode:'meeting',revision:1,archived:false});
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).first().click();
  await page.getByRole('button',{name:records[1].title,exact:true}).waitFor();
  const images=[];
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [390,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    assert(await page.locator('main').evaluate(node=>node.scrollWidth<=node.clientWidth),'Audio contents clip at '+theme+'/'+width);
    const path='output/playwright/audio-studio/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
  }
  const late={id:'70000000-0000-4000-8000-000000000001',title:'Lumen Neu übernommen',mode:'radio',revision:1,archived:false,text:'Eigener neuer Inhalt',attachments:[],recording:null};
  records.push(late);
  await page.route('**/api/media/records?archived=false',route=>route.fulfill({json:[]}));
  await page.goto(origin+'/?app=media&record='+late.id+'&presentation=desktop');
  await page.waitForFunction(title=>document.querySelector('[aria-label="Audio-Titel"]')?.value===title,late.title);
  assert(await page.getByRole('button',{name:'In Papierkorb verschieben: '+late.title,exact:true}).count()===1,'Native record missing from contents after direct capture');
  await page.getByRole('button',{name:'Neuer Inhalt',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('[aria-label="Audio-Titel"]')?.value);
  assert(await page.evaluate(id=>window.__lumenOpenReference({app:'media',id}),late.id)===true,'Same-ID native reference rejected');
  await page.waitForFunction(title=>document.querySelector('[aria-label="Audio-Titel"]')?.value===title,late.title);
  assert(uploads===2&&transcriptions===1&&details>=1,'Missing or repeated upload/transcription/poll');
  assert(!blocked.length,JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
  return {passed:true,apiMocked:true,rawUploads:uploads,transcriptions,resultWithinAudio:true,draftHooksWithoutAutosubmit:true,preservedLateDraft:true,persistedReopen:true,trashRestore:true,images,calls};
}
