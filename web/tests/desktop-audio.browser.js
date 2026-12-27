async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const editText=async name=>{if(!await page.getByRole('textbox',{name,exact:true}).count())await page.getByRole('button',{name:name==='Text'?'Korrigieren':'Text bearbeiten',exact:true}).click();return page.getByRole('textbox',{name,exact:true});};
  const user='30000000-0000-4000-8000-000000000001',fileId='40000000-0000-4000-8000-000000000001',diktatId='42000000-0000-4000-8000-000000000001';
  const spoken='[00:00] Erste Stelle.\n\n[00:01] Zweite Stelle mit vier Wörtern.\n\n[00:02] Dritte Stelle.',summary='## Besprechung\n\n| Thema | Ergebnis |\n| --- | --- |\n| Termin | Freitag bestätigt |\n\n- [x] Zusammenfassung bereit';
  const taskId='20000000-0000-4000-8000-000000000001',noteId='50000000-0000-4000-8000-000000000001';
  const wav=Buffer.alloc(44+96000);wav.write('RIFF');wav.writeUInt32LE(wav.length-8,4);wav.write('WAVEfmt ',8);
  wav.writeUInt32LE(16,16);wav.writeUInt16LE(1,20);wav.writeUInt16LE(1,22);wav.writeUInt32LE(16000,24);
  wav.writeUInt32LE(32000,28);wav.writeUInt16LE(2,32);wav.writeUInt16LE(16,34);wav.write('data',36);wav.writeUInt32LE(96000,40);
  const progress='Sprache wird auf deinem Server erkannt · 10 von 60 Minuten';
  let scriptPayload=null,processingLoads=0,taskFetchFailure=true,holdTask=true,nextResult=spoken;
  for(let i=0;i<48000;i++)wav.writeInt16LE(Math.round(Math.sin(i/17)*12000),44+i*2);
  let records=[],saves=0,archives=0,recordings=[],jobs=[],uploads=0,transcriptions=0,scripts=0,details=0,heldContent=null,holdContent=false;
  let task={id:taskId,title:'Lumen Besprechung',kind:'transcription',prompt:'Aufnahme zu Text machen',state:'queued',revision:1,can_write:true,actor_id:user,created:'2026-10-21T10:00:00Z',error:null,result:null,attachments:[]};
  // A script is an ordinary task the Studio asked for; its window may not read the changes of a run.
  const ordered=()=>({...task,kind:'assistant',engine_trace:{audio:'meeting'}});
  const calls=[],blocked=[],errors=[];
  page.setDefaultTimeout(15000);page.on('pageerror',error=>errors.push(error.message));
  await page.unroute('**/api/**');
  await page.route('**/api/**',route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();calls.push({path,method});
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:user,name:'Lumen Prüfung',email:'fixture@invalid.test',admin:false,csrf:'synthetic',device_kind:'desktop',desktop_app:'audio',capabilities:['audio']},can_create:true});
    if(path==='/api/media/records') {
      if(method==='GET')return send(records.filter(row=>row.archived===(url.searchParams.get('archived')==='true')).map(({id,title,mode,revision,archived})=>({id,title,mode,revision,archived})));
      if(method==='POST'){saves++;const payload=request.postDataJSON();const row={...payload,revision:1,archived:false};records.push(row);return send(row);}
    }
    if(path.startsWith('/api/media/records/')){
      const row=records.find(row=>path.split('/')[4]===row.id);
      if(!row)return route.fulfill({status:404,json:{detail:'Audio record not found'}});
      if(method==='PATCH'){archives++;Object.assign(row,request.postDataJSON(),{revision:row.revision+1});return send(row);}
      if(method==='PUT'){saves++;Object.assign(row,request.postDataJSON(),{revision:row.revision+1});return send(row);}
      return send(row);
    }
    if(path==='/api/media/library')return send(recordings);
    if(path==='/api/media/tasks')return send(jobs.map(({result,error,artifact_id,...summary})=>summary));
    if(path==='/api/media/processing'){processingLoads++;return send({transcription:{ready:true,model:'small-q5_1',local:true},generation:{model:'local/default',provider:'local'},models:[{id:'local/test',name:'Lumen Testmodell',provider:'local'}]});}
    if(path==='/api/speech/status')return send({ready:true});
    if(path==='/api/voice/status')return send({ready:true,resources:true});
    if(path==='/api/media/recordings'&&method==='POST'){
      assert(request.headers()['content-type']==='audio/wav','Upload must retain audio MIME');
      assert(request.headers()['x-lumen-csrf']==='synthetic','Upload lacks CSRF');
      assert(request.postDataBuffer().subarray(0,4).toString()==='RIFF','Upload is not raw WAV');
      // The uploaded recording, then one made with the microphone; nothing else is uploaded.
      const recording={id:[fileId,diktatId][uploads++],name:url.searchParams.get('name'),mime:'audio/wav',size:wav.length,sha256:'0'.repeat(64),version:1,created:'2026-10-21T10:00:00Z'};
      recordings.push(recording);return send(recording);
    }
    if(path.startsWith('/api/media/recordings/')){
      const recording=recordings.find(row=>row.id===path.split('/')[4]);
      if(!path.endsWith('/content'))return send(recording);
      if(holdContent){heldContent=route;holdContent=false;return;}
      return route.fulfill({contentType:'audio/wav',body:wav});
    }
    if(path==='/api/media/transcribe'){transcriptions++;assert(request.postDataJSON().file_id===fileId,'Recognition did not get the recording itself');task={...task,media_file:fileId};jobs=[task];return send(task);}
    if(path==='/api/media/script'){scripts++;scriptPayload=request.postDataJSON();return send(ordered());}
    if(path==='/api/tasks/'+taskId){details++;if(taskFetchFailure){taskFetchFailure=false;return route.fulfill({status:503,json:{detail:'Lumen Test · vorübergehend nicht erreichbar'}});}if(holdTask)return send(task.kind==='transcription'?{...task,state:'running',result:progress}:task);task={...task,state:'completed',revision:2,result:nextResult};jobs=[task];return send(scripts?ordered():task);}
    if(path==='/api/tasks/'+taskId+'/events')return send([{id:1,kind:'task.created',created:task.created,payload:{}}]);
    if(path==='/api/tasks/'+taskId+'/tools')return send([]);
    if(path==='/api/tasks/'+taskId+'/sources')return send({items:[],unavailable:0});
    if(path==='/api/tasks/'+taskId+'/history')return send([]);
    if(path==='/api/context/sources')return send({items:[],next_offset:null});
    if(path==='/api/desktop/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unexpected route in Audio app'}});
  });
  await page.evaluate(()=>localStorage.setItem('lumen-language','de'));
  await page.goto(origin+'/?app=media&presentation=desktop');
  const upload=page.getByLabel('Aufnahme hochladen',{exact:true});await upload.waitFor();
  await page.waitForFunction(()=>typeof window.__lumenImportAudio==='function');
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).first().waitFor({state:'visible'});
  await upload.setInputFiles({name:'Lumen Aufnahme.wav',mimeType:'audio/wav',buffer:wav});
  const select=page.getByRole('button',{name:/Lumen Aufnahme/});await select.click();
  await page.getByLabel('Aufnahme abspielen',{exact:true}).waitFor({state:'attached'});
  await page.getByRole('button',{name:'Wiedergabe starten',exact:true}).waitFor();
  assert(processingLoads===0,'Library load blocked on provider discovery');
  await page.evaluate(()=>document.documentElement.dataset.theme='glass');
  await page.setViewportSize({width:1440,height:1000});
  await page.waitForFunction(()=>document.querySelectorAll('.audio-waveform>span').length===64);
  await page.getByRole('button',{name:'Wiedergabe starten',exact:true}).click();
  await page.getByRole('button',{name:'Wiedergabe pausieren',exact:true}).click();
  await page.screenshot({path:'output/playwright/audio-studio/meeting-player-glass-1440.png',fullPage:true,animations:'disabled'});
  // From sound to text: the steps show the real task, the finished text is saved with the recording,
  // and no copy for speech recognition is made.
  assert(await page.getByRole('tab').count()===0,'A recording still has tabs');
  await page.getByText('Nur Ton, noch kein Text',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Zu Text machen',exact:true}).click();
  const steps=page.getByRole('list',{name:'Von der Aufnahme zum Text',exact:true});
  await steps.getByText('Ton gespeichert',{exact:true}).waitFor();
  await steps.getByText(progress,{exact:true}).waitFor();
  for(const width of [390,1440]){await page.setViewportSize({width,height:1000});
    assert(await page.locator('main').evaluate(node=>node.scrollWidth<=node.clientWidth),'The running step clips at '+width);
    await page.screenshot({path:'output/playwright/audio-studio/long-running-'+width+'.png',fullPage:true,animations:'disabled'});}
  assert(await steps.locator('[aria-current=step]').innerText().then(value=>value.includes('Wird zu Text')),'Running step is not marked');
  assert(!/Stimmen/.test(await page.locator('main').innerText()),'A step for voices is promised');
  holdTask=false;
  await page.getByText('Zweite Stelle mit vier Wörtern.',{exact:true}).waitFor();
  for(let i=0;!records.length&&i<50;i++)await page.waitForTimeout(20);
  assert(saves===1&&records[0].recording===fileId&&records[0].title==='Lumen Aufnahme'&&records[0].text===spoken,'Finished text was not saved with its recording');
  await page.getByRole('button',{name:'Lumen Aufnahme Aufnahme mit Text',exact:false}).waitFor();
  assert(recordings.length===1&&await page.locator('.audio-library-item').count()===1,'A copy was uploaded or the bare recording is a row of its own');
  nextResult=summary;
  const field=page.getByRole('textbox',{name:'Titel der Aufnahme',exact:true});
  assert(await field.inputValue()==='Lumen Aufnahme','Title of the recording is not its name');
  await field.fill('Mein bestehender Entwurf');
  await page.evaluate(()=>window.confirm=()=>false);
  assert(await page.evaluate(()=>window.__lumenImportAudio({mode:'radio',text:'Nicht übernehmen',attachments:[]}))===false,'Rejected import was accepted');
  assert(await field.inputValue()==='Mein bestehender Entwurf','Rejected import erased the draft');
  assert(await page.evaluate(()=>window.__lumenAudioMode('invalid'))===false,'Invalid mode accepted');
  assert(await page.evaluate(()=>window.__lumenImportAudio({mode:'radio',text:'',attachments:[],path:'/home/private'}))===false,'Local path accepted');
  await page.evaluate(()=>window.confirm=()=>true);
  assert(await page.evaluate(noteId=>window.__lumenImportAudio({mode:'radio',text:'Mein Hörstück',attachments:[{id:noteId,kind:'note',revision:1,mode:'reference',title:'Lumen Quelle'}]}),noteId)===true,'Valid draft import failed');
  const radio=await editText('Quelltext');assert(await radio.inputValue()==='Mein Hörstück','Imported text missing');
  await page.getByRole('tab',{name:/Quellen/}).click();
  assert(await page.getByText('Lumen Quelle',{exact:true}).isVisible(),'Imported source title missing');
  await page.getByRole('tab',{name:'Skript',exact:true}).click();await editText('Quelltext');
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
  for(let i=0;records.length<2&&i<50;i++)await page.waitForTimeout(20);
  assert(records.length===2&&saves===2,'Record was not persisted exactly once');
  const story=records[1];
  assert(await page.getByRole('button',{name:'Speichern',exact:true}).isDisabled(),'Saved record is still dirty');
  await page.getByRole('button',{name:'In Papierkorb verschieben: Lumen Hörstück',exact:true}).click();
  await page.getByRole('button',{name:'Papierkorb',exact:true}).click();
  await page.getByRole('button',{name:'Wiederherstellen: Lumen Hörstück',exact:true}).click();
  await page.getByRole('button',{name:'Zur Bibliothek',exact:true}).click();
  await page.getByRole('button',{name:'Lumen Hörstück Hörstück',exact:true}).waitFor();
  assert(archives===2,'Trash/restore was not persisted');
  await page.goto(origin+'/?app=media&record='+story.id+'&presentation=desktop');
  await editText('Quelltext');
  for(let i=0;await page.getByRole('textbox',{name:'Quelltext',exact:true}).inputValue()!==savedText&&i<50;i++)await page.waitForTimeout(20);
  assert(await page.getByRole('textbox',{name:'Quelltext',exact:true}).inputValue()===savedText,'Reopen lost blank lines or content');
  assert(await page.getByRole('textbox',{name:'Audio-Titel',exact:true}).inputValue()==='Lumen Hörstück','Reopen lost the title');
  assert(scripts===0,'Saving/reopening submitted AI work');
  // The voice reads at most 18,000 characters: above that the button stays off and says why.
  await page.locator('.audio-voice summary').click();
  const speak=page.getByRole('button',{name:'Text vertonen',exact:true}),limit=page.getByText('Vertonen geht bis 18.000 Zeichen.',{exact:true});
  const source=await editText('Quelltext');
  await source.fill('a'.repeat(18000));
  assert(await speak.isEnabled()&&!await limit.count(),'18,000 characters can be spoken');
  await source.fill('a'.repeat(18001));
  assert(await speak.isDisabled()&&await limit.count()===1,'A text too long for the voice is not said to be');
  for(const width of [390,1440]){
    await page.setViewportSize({width,height:1000});await limit.scrollIntoViewIfNeeded();
    assert(await page.locator('main').evaluate(node=>node.scrollWidth<=node.clientWidth),'The limit clips at '+width);
    await page.screenshot({path:'output/playwright/audio-studio/voice-limit-'+width+'.png',animations:'disabled'});
  }
  await source.fill(savedText);
  const long={id:'60000000-0000-4000-8000-000000000001',title:'Lumen '+ 'a'.repeat(190),mode:'radio',revision:1,archived:false};records.push(long);
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).first().click();
  await page.getByRole('button',{name:long.title+' Hörstück',exact:true}).waitFor();
  await page.getByRole('button',{name:'Fertig',exact:true}).click();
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
  const lecture={id:'80000000-0000-4000-8000-000000000001',title:'Lumen Vorlesung',mode:'meeting',revision:1,archived:false,text:'[00:00] Begrüssung.\n\n[105:07] '+'Wort '.repeat(5000),attachments:[],recording:null};
  records.push(lecture);
  await page.goto(origin+'/?app=media&record='+lecture.id+'&presentation=desktop');
  await page.getByRole('button',{name:'Abspielen ab 105:07',exact:true}).waitFor({state:'attached'});
  await page.getByRole('button',{name:'Korrigieren',exact:true}).click();
  const last=page.getByRole('textbox',{name:'Stelle 105:07',exact:true});
  await last.press('Control+End');await last.pressSequentially('Ende');
  assert((await last.inputValue()).endsWith('Ende'),'A long text cannot be corrected');
  records.pop();
  await page.goto(origin+'/?app=media&record='+late.id+'&presentation=desktop');
  await page.waitForFunction(title=>document.querySelector('[aria-label="Audio-Titel"]')?.value===title,late.title);
  assert(await page.getByRole('button',{name:'In Papierkorb verschieben: '+late.title,exact:true}).count()===1,'Native record missing from contents after direct capture');
  await page.getByRole('button',{name:'Neuer Inhalt',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('[aria-label="Audio-Titel"]')?.value);
  assert(await page.evaluate(id=>window.__lumenOpenReference({app:'media',id}),late.id)===true,'Same-ID native reference rejected');
  await page.waitForFunction(title=>document.querySelector('[aria-label="Audio-Titel"]')?.value===title,late.title);
  await page.getByRole('button',{name:'Verarbeitung',exact:true}).click();
  await page.getByRole('combobox',{name:'Text-Modell',exact:true}).selectOption('local/test');
  await page.getByRole('button',{name:'Fertig',exact:true}).click();
  await page.getByRole('textbox',{name:'Mit Lumen nacharbeiten',exact:true}).fill('Formuliere drei klare nächste Schritte.');
  await page.evaluate(()=>window.confirm=()=>false);
  assert(await page.evaluate(()=>window.__lumenImportAudio({mode:'radio',text:'Nicht übernehmen',attachments:[]}))===false,'Unsent instruction was not protected');
  await page.evaluate(()=>window.confirm=()=>true);
  await page.getByRole('button',{name:'Auftrag an Lumen senden',exact:true}).click();
  await page.getByRole('tab',{name:'Ergebnis',exact:true}).waitFor();
  await page.getByRole('tabpanel').getByRole('heading',{name:'Besprechung',exact:true}).waitFor();
  await page.getByRole('button',{name:'Details',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:task.title,exact:true});await dialog.waitFor();
  await dialog.getByRole('heading',{name:'Besprechung',exact:true}).waitFor();
  assert(new URL(page.url()).searchParams.get('app')==='media','Result navigated outside Audio');
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).first().click();
  await page.getByRole('tabpanel').getByRole('heading',{name:'Besprechung',exact:true}).waitFor();
  assert(scripts===1&&scriptPayload.model==='local/test'&&scriptPayload.instruction==='Formuliere drei klare nächste Schritte.','Model/instruction choice not forwarded');
  await page.getByRole('searchbox',{name:'Audio-Bibliothek durchsuchen',exact:true}).fill('KeineAufnahmeMitDiesemTitel');
  await page.getByText('Keine Treffer.',{exact:true}).waitFor();
  await page.getByRole('searchbox',{name:'Audio-Bibliothek durchsuchen',exact:true}).fill('');
  await page.waitForFunction(()=>document.querySelector('.audio-refresh')?.disabled===false);
  assert(await page.evaluate(([fileId,text])=>window.__lumenImportAudio({mode:'meeting',text,attachments:[],recording:fileId}),[fileId,spoken])===true,'Timestamp recording import failed');
  const refined=scriptPayload;
  // A click on the text plays that Stelle and the mark follows; the time button stays the keyboard way.
  await page.getByText('Klick auf eine Stelle spielt sie ab.',{exact:true}).waitFor();
  await page.getByText('Zweite Stelle mit vier Wörtern.',{exact:true}).click();
  await page.waitForFunction(()=>{const audio=document.querySelector('audio.audio-native');return !audio.paused&&audio.currentTime>=1;});
  await page.waitForFunction(()=>document.querySelector('.audio-transcript-segment.current')?.textContent.includes('Zweite Stelle')&&document.querySelector('.audio-transcript-segment.current .spoken'));
  await page.evaluate(()=>document.querySelector('audio.audio-native').pause());
  await page.evaluate(()=>document.documentElement.dataset.theme='graphite');await page.setViewportSize({width:1440,height:1000});
  await page.screenshot({path:'output/playwright/audio-studio/text-running-mark-graphite-1440.png',fullPage:true,animations:'disabled'});
  // The player stays on top while the text scrolls.
  await page.setViewportSize({width:1440,height:420});
  const stuck=await page.evaluate(()=>{scrollTo(0,document.documentElement.scrollHeight);return {scrolled:scrollY,top:document.querySelector('.audio-player').getBoundingClientRect().top};});
  assert(stuck.scrolled>200&&stuck.top>=0&&stuck.top<120,'Player scrolled away: '+JSON.stringify(stuck));
  await page.evaluate(()=>scrollTo(0,0));await page.setViewportSize({width:1440,height:1000});
  await page.getByRole('button',{name:'Abspielen ab 00:02',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('audio.audio-native').currentTime>=2);
  await page.evaluate(()=>document.querySelector('audio.audio-native').pause());
  assert(!/transkri/i.test(await page.locator('main').innerText()),'Old word for the text is still shown');
  // Correcting one Stelle keeps its time mark, the other Stellen and the blank lines between them.
  await page.getByRole('button',{name:'Korrigieren',exact:true}).click();
  const place=page.getByRole('textbox',{name:'Stelle 00:01',exact:true});
  await place.fill('Zweite Stelle, korrigiert');await place.pressSequentially(' und ergänzt');
  await page.getByRole('button',{name:'Fertig',exact:true}).click();
  await page.getByText('Zweite Stelle, korrigiert und ergänzt',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Zusammenfassen',exact:true}).click();
  for(let i=0;scripts<2&&i<50;i++)await page.waitForTimeout(20);
  assert(scriptPayload.text==='[00:00] Erste Stelle.\n\n[00:01] Zweite Stelle, korrigiert und ergänzt\n\n[00:02] Dritte Stelle.','Correction changed marks or other Stellen: '+JSON.stringify(scriptPayload.text));
  assert(uploads===1&&transcriptions===1&&details>=1,'Missing or repeated upload/transcription/poll');
  // Recording: the microphone opens after the click on the big button, nothing leaves the browser before a save
  // button, and "Nur speichern" makes no text.
  await page.evaluate(()=>{navigator.mediaDevices.getUserMedia=async()=>{window.__micAsked=true;const context=new AudioContext(),tone=context.createOscillator(),out=context.createMediaStreamDestination();tone.connect(out);tone.start();return out.stream;};});
  await page.getByRole('button',{name:'Aufnehmen',exact:true}).click();
  const recorder=page.getByRole('dialog');await page.getByRole('dialog',{name:'Neue Aufnahme',exact:true}).waitFor();
  assert(!await page.evaluate(()=>window.__micAsked),'Microphone opened before the click');
  await recorder.getByRole('button',{name:'Aufnahme starten',exact:true}).click();
  await page.getByRole('dialog',{name:'Lumen nimmt auf',exact:true}).waitFor();
  await page.waitForFunction(()=>/0:0[1-9]/.test(document.querySelector('.recorder-time')?.textContent||''));
  await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
  await page.screenshot({path:'output/playwright/audio-studio/recording-graphite-1440.png',animations:'disabled'});
  await recorder.getByRole('button',{name:'Stoppen',exact:true}).click();
  await page.getByRole('dialog',{name:/^Aufnahme fertig: 0:0\d Min\.$/}).waitFor();
  assert(uploads===1,'Sound left the browser before saving');
  for(const name of ['Verwerfen','Nur speichern','Speichern und zu Text machen'])await recorder.getByRole('button',{name,exact:true}).waitFor();
  await recorder.getByRole('textbox',{name:'Titel der Aufnahme',exact:true}).fill('Lumen Diktat');
  await recorder.getByRole('button',{name:'Nur speichern',exact:true}).click();
  await recorder.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'Zu Text machen',exact:true}).waitFor();
  assert(uploads===2&&recordings[1].name==='Lumen Diktat.wav'&&transcriptions===1,'Saving only did not store exactly the sound');
  assert(await page.getByRole('textbox',{name:'Titel der Aufnahme',exact:true}).inputValue()==='Lumen Diktat','Saved recording is not open');
  await page.getByLabel('Aufnahme abspielen',{exact:true}).waitFor({state:'attached'});
  assert(await page.evaluate(()=>document.querySelector('audio.audio-native').paused),'A newly opened recording plays by itself');
  await page.getByRole('button',{name:/Lumen Diktat Nur Ton, noch kein Text/}).waitFor();
  // The Audio Studio's own desktop app session has no Notes or Projects right; voices and chapters do not exist.
  for(const name of ['Notiz','Projekt','Stimmen','Kapitel'])assert(!await page.getByRole('button',{name:new RegExp(name)}).count(),'A button promises '+name);
  // On a phone the list and the recording take turns.
  await page.evaluate(()=>document.documentElement.dataset.theme='atelier');await page.setViewportSize({width:390,height:844});
  assert(await page.locator('.audio-library').isHidden()&&await page.locator('main').evaluate(node=>node.scrollWidth<=node.clientWidth),'Recording does not fit a phone');
  await page.screenshot({path:'output/playwright/audio-studio/recording-atelier-390.png',fullPage:true,animations:'disabled'});
  await page.getByRole('button',{name:'Zur Liste',exact:true}).click();
  await page.getByRole('button',{name:'Aufnehmen',exact:true}).waitFor();
  assert(await page.locator('.audio-editor').isHidden(),'List and recording are both shown on a phone');
  assert(!blocked.length,JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
  return {passed:true,apiMocked:true,processingLoads,modelForwarded:refined.model,instructionForwarded:!!refined.instruction,rawUploads:uploads,transcriptions,resultWithinAudio:true,draftHooksWithoutAutosubmit:true,preservedLateDraft:true,persistedReopen:true,trashRestore:true,images,calls};
}
