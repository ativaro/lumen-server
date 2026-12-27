async page => {
  // A file on its way can be called off (chat-upload): while its bubble shows how far it is, "Abbrechen" stands under it; it
  // takes the bubble away, tells the server to forget the part that is there, sends nothing, and what was written after it goes
  // at once; a message that is only on its way (no file) has no such button; a file sent again afterwards goes through. Mocked
  // API (the upload of the Drive is held on purpose), no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),ben=person(2,'Ben');
  const names={[anna.id]:anna.name,[ben.id]:ben.name};
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const kitchen='60000000-0000-4000-8000-000000000001';
  const head={id:kitchen,kind:'group',name:'Küche',icon:'house',muted:false,members:[anna,ben].map(member)};
  const garden={...head,id:'60000000-0000-4000-8000-000000000002',name:'Garten',unread:0,last:null};
  const now=Date.now(),at=seq=>new Date(now-(30-seq)*60000).toISOString();
  const messages=[{id:'70000000-0000-4000-8000-000000000001',seq:1,sender:ben.id,text:'Wer bringt das Brot mit?',note:null,about:null,created:at(1)}];
  const mib=1024*1024,chunk=4*mib;
  const gone='Speicherziel nicht erreichbar oder nicht beschreibbar. Verbindung und Berechtigungen prüfen.';
  // What the page asked of the Drive and of the chat.
  const seen={begun:[],puts:[],deleted:[],finished:[],posted:[]},sizes={};
  let hold=true,count=0,release=[],busy=0,lost=0,hang=0,looked=0,plain=0,down='';
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/me')return send({user:anna,can_create:true});
    if(path==='/api/chats'&&method==='GET')return send({chats:[{...head,unread:0,last:messages.at(-1)},garden],names});
    if(path==='/api/chats/'+garden.id)return send({...garden,admin:false,messages:[],reactions:[],links:[],names,pins:[],runs:[]});
    if(path==='/api/chats/'+kitchen&&method==='GET')return send({...head,admin:false,messages,reactions:[],links:[],names,pins:[],older:false,more:false,runs:[]});
    if(path==='/api/chats/'+kitchen+'/messages'&&method==='POST'){
      const body=request.postDataJSON();seen.posted.push(body);
      return send({seq:100+seen.posted.length});
    }
    if(path.startsWith('/api/chats/'+kitchen+'/')&&['/read','/typing'].some(end=>path.endsWith(end)))return send({});
    // A device that may send a file and not look into Drive: the page never asks what is there.
    if(path==='/api/files'&&method==='GET'){looked++;return route.fulfill({status:403,json:{detail:'Dieser Zugriff ist für diese Sitzung nicht freigegeben.'}});}
    const drive=path.match(/^\/api\/drive\/uploads\/([0-9a-f-]{36})(\/finish)?$/);
    if(drive){
      const [,id,finish]=drive;
      // The file is saved, only the answer does not come.
      if(finish&&lost){lost--;return route.abort('failed');}
      // Saved too, and the page is gone before it hears anything, not even that no answer came.
      if(finish&&hang){hang--;return new Promise(done=>release.push(()=>done(route.abort('failed').catch(()=>{}))));}
      // The storage target is away: the server says so, or a gateway answers in its place.
      if(finish&&down==='silent')return new Promise(done=>release.push(()=>done(route.abort())));
      if(finish&&(down==='server'||down==='gateway'))return route.fulfill(down==='server'?{status:503,json:{detail:gone}}:{status:503,contentType:'text/html',body:'<h1>503</h1>'});
      if(finish){seen.finished.push(id);return send({id:'80000000-0000-4000-8000-0000000000f'+seen.finished.length,name:'x',version:1});}
      if(method==='POST'){
        // The page's own request id: the session has an id of its own, as on the server.
        // Asked again, it says how much of it is there: all of it once every part has come.
        const meta=request.postDataJSON(),known=down&&seen.begun.find(row=>row.request===id);
        if(known)return send({id:known.session,offset:known.size,size:known.size});
        const session='90000000-0000-4000-8000-0000000000'+String(++count).padStart(2,'0');
        sizes[session]=meta.size;if(meta.numbered!==true)plain++;seen.begun.push({session,request:id,name:meta.name,size:meta.size});
        return send({id:session,offset:0,size:meta.size});
      }
      if(method==='PUT'){
        // The server is being replaced while a part is on its way.
        if(down==='part')return route.fulfill({status:502,contentType:'text/html',body:'<h1>502</h1>'});
        const offset=Number(url.searchParams.get('offset'));seen.puts.push({id,offset,body:sizes[id]<mib?request.postDataBuffer()?.toString('ascii',0,17):null});
        // The first part goes through, the next one is held: the bubble stands at two thirds.
        if(hold&&offset>0)return new Promise(done=>release.push(()=>done(route.fulfill({json:{id,offset:Math.min(offset+chunk,sizes[id]),size:sizes[id]}}))));
        return send({id,offset:Math.min(offset+chunk,sizes[id]),size:sizes[id]});
      }
      // While the part that was stopped is still being written, the server answers that the transfer is busy.
      if(method==='DELETE'){seen.deleted.push(id);if(busy>0){busy--;return route.fulfill({status:409,json:{detail:'Übertragung wird gerade verarbeitet. Bitte kurz warten.'}});}return send({cancelled:true,completed:false});}
    }
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    if(path==='/api/acts')return send([]);
    return send({});
  });
  const main=page.locator('#main-content');
  const own=()=>page.locator('.ch-stream .ch-message.own');
  const off=()=>own().getByRole('button',{name:'Abbrechen',exact:true});
  const field=main.getByRole('textbox',{name:'Nachricht',exact:true});
  const until=async(test,message,ms=4000)=>{const end=Date.now()+ms;while(Date.now()<end){if(await test())return;await page.waitForTimeout(40);}throw Error('Timed out: '+message);};
  // The server has it, and the page has heard so: left earlier, it would send the same message again after the reload.
  const posted=async(count,message,ms)=>{await until(()=>seen.posted.length===count,message,ms);await until(async()=>!await own().locator('.ch-ticks.pending').count(),'the page hears of it: '+message);};
  const open=async size=>{
    await page.setViewportSize(size);await page.goto(origin+'/?app=chat');
    await main.getByRole('button',{name:/Küche/}).first().click();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await page.waitForTimeout(150);
  };
  const pick=async name=>{
    await page.locator('.ch-composer input[type=file]').setInputFiles({name,mimeType:'video/mp4',buffer:Buffer.alloc(6*mib,7)});
    await main.getByRole('button',{name:'Senden',exact:true}).click();
  };
  const reset=()=>{for(const key of Object.keys(seen))seen[key].length=0;release=[];hold=true;};
  const results={themes:{}};
  // Reload the actual composer. A synthetic tone goes through the usual worklet, without a microphone.
  await page.addInitScript(()=>{
    navigator.mediaDevices.getUserMedia=async()=>{
      const context=new AudioContext(),tone=context.createOscillator(),stream=context.createMediaStreamDestination();
      tone.connect(stream);tone.start();await context.resume();
      return stream.stream;
    };
    if(sessionStorage.noStorage)Object.defineProperty(window,'indexedDB',{value:undefined});
  });
  const choose=name=>main.getByRole('button',{name}).first().click();
  const emptyStore=()=>page.evaluate(()=>new Promise((resolve,reject)=>{
    const open=indexedDB.open('lumen-chat-picked');
    open.onerror=()=>reject(open.error);
    open.onsuccess=()=>{
      const db=open.result,count=db.transaction('picked').objectStore('picked').count();
      count.onsuccess=()=>{db.close();resolve(count.result===0);};
    };
  }));
  const reload=async()=>{await page.reload();await choose(/Küche/);await field.waitFor();};
  const rows=main.locator('.ch-waiting'),remove=rows.getByRole('button',{name:'Anhang entfernen'});
  const select=name=>page.locator('.ch-composer input[type=file]').setInputFiles({name,mimeType:'video/mp4',buffer:Buffer.from('video-payload-123')});
  const send=()=>main.getByRole('button',{name:'Senden',exact:true}).click();
  const ready=async()=>{await main.getByRole('button',{name:'Sprachnachricht aufnehmen'}).and(page.locator(':enabled')).waitFor();};
  const record=async(seconds=1)=>{
    await main.getByRole('button',{name:'Sprachnachricht aufnehmen'}).click();
    await until(async()=>+(/0:0([0-9])/.exec(await main.locator('.ch-rec').innerText())?.[1]??0)>=seconds,seconds+' s recorded');
  };
  const contrast=node=>node.evaluate(element=>{
    const ctx=document.createElement('canvas').getContext('2d',{willReadFrequently:true});
    function luminance(color){
      ctx.fillStyle=color;ctx.fillRect(0,0,1,1);
      const [r,g,b]=Array.from(ctx.getImageData(0,0,1,1).data,v=>v/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);
      return .2126*r+.7152*g+.0722*b;
    }
    const style=getComputedStyle(element),bar=element.tagName==='PROGRESS';
    let background=bar?element.parentElement:element;
    while(getComputedStyle(background).backgroundColor==='rgba(0, 0, 0, 0)')background=background.parentElement;
    const ink=bar?(style.outlineStyle==='none'?style.backgroundColor:style.outlineColor):style.color;
    const a=luminance(ink),b=luminance(getComputedStyle(background).backgroundColor);
    return +((Math.max(a,b)+.05)/(Math.min(a,b)+.05)).toFixed(2);
  });
  for(const theme of ['glass','graphite','atelier','midnight']){
    for(const [label,size] of [['1280',{width:1280,height:900}],['390',{width:390,height:844}]]){
      await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      reset();
      await open(size);
      assert(await page.evaluate(()=>document.documentElement.dataset.theme)===theme,'Theme in use: '+theme);
      const one=results.themes[theme+'-'+label]={};
      const shot=async name=>{
        assert(await main.locator('.ch-stage').evaluate(e=>e.scrollWidth<=e.clientWidth+1&&document.documentElement.scrollWidth<=innerWidth),'Fits at '+label+' in '+name);
        if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/${name}-${theme}-${label}.png`});
      };
      // Keep a real IndexedDB transaction open to observe a slow restore before the stream arrives.
      await page.evaluate(key=>new Promise((resolve,reject)=>{
        const opening=indexedDB.open('lumen-chat-picked');
        opening.onerror=()=>reject(opening.error);
        opening.onsuccess=()=>{
          const db=opening.result,tx=db.transaction('picked','readwrite');
          tx.objectStore('picked').put({file:new File(['old'],'Zuerst.mp4'),savedAt:Date.now()},key);
          tx.oncomplete=()=>db.close();
          let hold=true;
          window.releaseDraft=()=>{hold=false;};
          const read=()=>{if(hold)tx.objectStore('picked').count().onsuccess=read;};
          read();resolve();
        };
      }),anna.id+'/'+garden.id);
      if(label==='390')await main.getByRole('button',{name:'Zurück zur Chatliste'}).click();
      await choose(/Garten/);
      const loading=main.locator('.ch-composer [aria-busy=true]');
      await loading.waitFor();await shot('laden');
      one.loading=await contrast(loading);
      assert(await main.getByRole('button',{name:'Sprachnachricht aufnehmen'}).isDisabled(),'No recording over an unseen attachment');
      await select('Danach.mp4');
      await page.evaluate(()=>window.releaseDraft());
      await loading.waitFor({state:'detached'});
      assert((await rows.locator('span').allTextContents()).join(',')==='Zuerst.mp4,Danach.mp4','A pick during restore appends to the existing selection');
      await rows.getByRole('button',{name:'Zuerst.mp4 entfernen'}).click();await remove.click();await ready();
      if(label==='390')await main.getByRole('button',{name:'Zurück zur Chatliste'}).click();
      await choose(/Küche/);await ready();
      await shot('leer');
      await select('Aufnahme vom Wochenende mit einem langen Namen.mp4');
      await remove.focus();await shot('entwurf');
      one.remove=await contrast(remove);await remove.click();
      // A refused message keeps the file and offers another try.
      await page.route('**/api/chats/'+kitchen+'/messages',route=>route.fulfill({status:403,json:{detail:'Kein Platz mehr.'}}),{times:1});
      await select('Raumplan.mp4');await send();
      const refused=own().locator('[role=alert]');
      await refused.waitFor();await shot('fehler');
      one.error=await contrast(refused);
      assert(await own().getByRole('button',{name:'Erneut senden'}).isVisible()&&!await off().count(),'Retry for a failed upload');
      await own().getByRole('button',{name:'Verwerfen'}).click();
      reset();
      // A file on its way: how far it is, and the way out under it. Nothing is asked of the chat yet.
      await pick('Urlaub '+theme+'-'+label+'.mp4');
      await until(async()=>seen.puts.length>=2,'the second part of the file is on its way');
      await off().waitFor();
      assert(await off().count()===1,'One way out for one file on its way');
      // A file on its way is called off or it arrives: it is neither changed nor discarded here (that would leave it going on).
      const row=await own().first().locator('.ch-refused button').allInnerTexts();
      assert(row.length===1&&row[0]==='Abbrechen','Only "Abbrechen" stands under the file on its way: '+JSON.stringify(row));
      assert(/6\d %/.test(await own().first().locator('.ch-meta').innerText()),'The bubble says how far the file is: '+await own().first().locator('.ch-meta').innerText());
      assert(!seen.posted.length,'Nothing is sent to the chat before the file is there');
      one.cancel=await contrast(off());one.percent=await contrast(own().first().locator('.ch-meta'));
      assert([one.loading,one.remove,one.error,one.cancel,one.percent].every(value=>value>=4.5),'Readable text in '+theme+': '+JSON.stringify(one));
      one.track=await contrast(own().first().locator('.ch-progress'));
      assert(one.track>=3,'The whole track must stand out from the bubble in '+theme+': '+one.track);
      // What is written after it waits behind it.
      await field.fill('Und die Butter?');await main.getByRole('button',{name:'Senden',exact:true}).click();
      await until(async()=>await own().count()===2,'the second message shows');
      assert(await off().count()===1,'Only the file has the button, not the message waiting behind it');
      if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'hochladen'}-${theme}-${label}.png`});
      // Called off, with the keyboard in one view and with the mouse in the others.
      const tries=theme==='atelier'&&label==='1280'?2:1;busy=tries-1;
      if(theme==='glass'&&label==='390'){await off().focus();await page.keyboard.press('Enter');}else await off().click();
      await posted(1,'the message behind it goes once the file is called off');
      await until(async()=>seen.deleted.length>=tries,'the server is asked again while the transfer is busy');
      assert(seen.posted[0].text==='Und die Butter?'&&!seen.posted[0].file,'Only the words go, without the file: '+JSON.stringify(seen.posted[0]));
      one.deleted=seen.deleted.length;
      assert(seen.deleted.length===tries&&seen.deleted.every(id=>id===seen.begun[0].session),'The server is told to forget this session, as often as it was busy: '+JSON.stringify(seen.deleted));
      assert(!seen.finished.length,'The upload is not finished');
      assert(await off().count()===0,'No way out is left');
      assert(await own().filter({hasText:'Urlaub'}).count()===0,'The bubble of the file is gone');
      await until(async()=>(await page.evaluate(()=>Object.keys(localStorage).filter(key=>key.startsWith('lumen-drive-upload:')).length))===0,'The upload does not stay on the device as one to go on with');
      await shot('abbruch');
      // The same file once more goes through: the held parts are let go.
      hold=false;seen.posted.length=0;
      await pick('Urlaub '+theme+'-'+label+'.mp4');
      await posted(1,'the file sent again goes through');
      assert(seen.posted[0].file==='80000000-0000-4000-8000-0000000000f1','The message carries the file of the Drive: '+JSON.stringify(seen.posted[0]));
      assert(await off().count()===0,'No way out after it is there');
    }
  }
  // A message that is only on its way has no way out: it is sent whatever happens next.
  reset();hold=false;
  await open({width:1280,height:900});
  await page.route('**/api/chats/'+kitchen+'/messages',async route=>{await new Promise(done=>setTimeout(done,700));await route.fallback();});
  await field.fill('Nur Worte');await main.getByRole('button',{name:'Senden',exact:true}).click();
  await until(async()=>await own().count()>=1,'the words show');
  assert(await off().count()===0,'No way out for words on their way');
  await posted(1,'the words are sent');
  await page.unroute('**/api/chats/'+kitchen+'/messages');

  // The answer to finishing is lost: the try that follows asks under the file's own name and the same upload, so no
  // second copy appears. A name that is taken is the server's to number (tests/test_chat_devices.py).
  // Before the clock is stopped further down: the time between two tries is what is tested.
  reset();hold=false;lost=1;
  await open({width:1280,height:900});
  await select('Film.mp4');await send();
  await posted(1,'sent after a lost answer',20000);
  assert(seen.begun.length===2&&new Set(seen.begun.map(row=>row.name+' '+row.request)).size===1&&seen.begun[0].name==='Film.mp4','One upload under one name: '+JSON.stringify(seen.begun));

  // The page is loaded again while the finish is on its way: the try after it goes on under the same name and upload.
  reset();hold=false;hang=1;
  await open({width:1280,height:900});
  await select('Ausflug.mp4');await send();
  await until(()=>!hang,'the finish is on its way',20000);
  await reload();
  release.forEach(free=>free());
  await posted(1,'sent after the reload',20000);
  assert(new Set(seen.begun.map(row=>row.name+' '+row.request)).size===1,'One upload under one name, also after a reload: '+JSON.stringify(seen.begun));

  // The storage target is away: what the server says stands at the waiting message, which is neither refused nor lost.
  // It is tried again by itself; only the finishing is asked again, the file is not sent a second time.
  const waiting=own().first().locator('.ch-held');
  const said='Noch nicht gesendet. '+gone+' Lumen versucht es von selbst weiter.';
  for(const [theme,size,label] of [['glass',{width:1280,height:900},'1280'],['atelier',{width:390,height:844},'390']]){
    await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);
    await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
    reset();hold=false;down='server';
    await open(size);
    // The 30 s the page waits for an answer, shortened.
    await page.evaluate(()=>{const later=window.setTimeout;window.setTimeout=(fn,ms,...rest)=>later(fn,ms===30000?1000:ms,...rest);});
    await select('Lager '+label+'.mp4');await send();
    await field.fill('Danach');await send();
    await waiting.waitFor();
    assert(await waiting.innerText()===said,'The reason of the server stands there: '+await waiting.innerText());
    const buttons=await own().first().locator('.ch-refused button').allInnerTexts();
    assert(buttons.join()==='Ändern,Verwerfen','It waits, it is not refused: '+JSON.stringify(buttons));
    assert(await main.locator('.ch-stage').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'The sentence fits at '+label);
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/speicher-weg-${theme}-${label}.png`});
    // A gateway has no reason of its own: the sentence about the connection, as before.
    down='gateway';
    await until(async()=>await waiting.count()&&await waiting.innerText()==='Wartet auf die Verbindung und geht dann von selbst raus.','the connection sentence without a reason',15000);
    assert(!seen.posted.length,'Nothing overtakes it');
    // The target hangs and the page gives up: the connection is there, so that is not said.
    down='silent';
    await until(async()=>await waiting.count()&&await waiting.innerText()==='Noch nicht gesendet. Der Server hat nicht rechtzeitig geantwortet. Lumen versucht es von selbst weiter.','no connection sentence for an answer that does not come in time',15000);
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/speicher-haengt-${theme}-${label}.png`});
    down='back';
    await posted(2,'both go by themselves once the storage is back',15000);
    assert(seen.posted[0].file==='80000000-0000-4000-8000-0000000000f1'&&seen.posted[1].text==='Danach','In the order written: '+JSON.stringify(seen.posted));
    assert(seen.puts.length===1&&seen.begun.length===1,'The file went up once: '+JSON.stringify([seen.puts.length,seen.begun.length]));
    down='';
  }
  // The same for a part of the file: the message waits and goes on by itself, it is not refused.
  reset();hold=false;down='part';
  await open({width:1280,height:900});
  await select('Umzug.mp4');await send();
  await until(async()=>await waiting.count()&&await waiting.innerText()==='Wartet auf die Verbindung und geht dann von selbst raus.','a part that a gateway refused waits',15000);
  down='';
  await posted(1,'the file goes on by itself',15000);

  reset();await open({width:1280,height:900});
  await field.fill('Zum Film');
  await select('Film.mp4');await remove.waitFor();
  await reload();await remove.waitFor();
  assert(await rows.innerText().then(text=>text.includes('Film.mp4'))&&await field.inputValue()==='Zum Film','File and words restored');
  assert(!seen.begun.length&&!seen.posted.length,'Nothing uploaded before sending');
  assert(!await page.evaluate(()=>/video-payload-123|dmlkZW8tcGF5bG9hZC0xMjM/.test(JSON.stringify(localStorage))),'No bytes in localStorage');
  assert(await rows.getByText('Entfernen',{exact:true}).isVisible(),'Visible Remove action');
  assert((await rows.boundingBox()).y<(await field.boundingBox()).y,'What goes along stands above the input');
  await send();await posted(1,'restored file sent');
  assert(seen.posted[0].file&&seen.posted[0].text==='Zum Film'&&seen.puts[0].body==='video-payload-123','Original bytes and words sent');
  await reload();await ready();
  assert(!await rows.count()&&!await field.inputValue(),'Sent draft gone');
  await record();await choose(/Garten/);await ready();
  assert(!await rows.count(),'Recording stays in its chat');
  await choose(/Küche/);await remove.waitFor();
  assert((await rows.innerText()).includes('Sprachnachricht'),'Recording kept on switch');
  await reload();await remove.waitFor();
  assert(seen.begun.length===1,'Recording not uploaded on switch or reload');
  await remove.press('Enter');await rows.waitFor({state:'detached'});await reload();await ready();
  assert(!await rows.count()&&await emptyStore(),'Removed recording gone');
  // The last block may still be in the microphone when the page goes: one second more than is asked for below.
  await record(2);
  page.once('dialog',dialog=>dialog.accept());
  await reload();
  await until(()=>rows.count(),'recording restored on direct reload');
  await send();await posted(2,'restored voice sent');
  assert(seen.posted[1].voice>=1&&seen.puts.at(-1).body.startsWith('RIFF'),'Restored recording has WAV data and duration');
  await reload();await ready();
  await record();await main.getByRole('button',{name:'Verwerfen',exact:true}).click();
  await ready();await reload();await ready();
  assert(!await rows.count(),'Discarded recording gone');
  // One byte above the local limit. The user may still send it from the open page.
  await page.locator('.ch-composer input[type=file]').evaluate(input=>{
    const transfer=new DataTransfer();
    transfer.items.add(new File([new ArrayBuffer(64*1024*1024+1)],'Groß.mp4'));
    input.files=transfer.files;input.dispatchEvent(new Event('change',{bubbles:true}));
  });
  await remove.waitFor();
  assert(await main.getByRole('button',{name:'Senden',exact:true}).isEnabled(),'Large file still usable');
  await reload();await ready();
  assert(!await rows.count()&&await emptyStore(),'Oversized draft was kept');
  await select('Vergessen.mp4');await remove.waitFor();
  await page.clock.setFixedTime(new Date(Date.now()+8*86400000));
  await reload();await ready();
  assert(!await rows.count()&&await emptyStore(),'A week-old draft was kept');
  await select('Alt.mp4');await remove.waitFor();await reload();await remove.waitFor();
  // A failed replacement must not bring back a removed file.
  await page.evaluate(()=>{
    const put=IDBObjectStore.prototype.put;
    IDBObjectStore.prototype.put=function(...args){
      if(this.transaction.db.name==='lumen-chat-picked')throw new DOMException('Full','QuotaExceededError');
      return put.apply(this,args);
    };
  });
  await select('Neu.mp4');
  await rows.getByRole('button',{name:'Alt.mp4 entfernen'}).click();
  assert((await rows.innerText()).includes('Neu.mp4')&&!await main.getByRole('alert').count(),'Usable with a full store');
  await reload();await ready();
  assert(!await rows.count(),'Stale file after quota error');
  await page.evaluate(()=>sessionStorage.noStorage='yes');await reload();await ready();
  reset();await select('Nur hier.mp4');await send();
  await posted(1,'send without IndexedDB');
  assert(seen.posted[0].file&&!await main.getByRole('alert').count(),'No storage error');
  await own().locator('.ch-ticks.sent').waitFor();
  await page.evaluate(()=>sessionStorage.removeItem('noStorage'));
  results.drafts=true;

  // A file that already waited to be sent before the page noted the sentence with it goes, but is not let be read:
  // nobody is known to have seen who would read it. One handed over now says so.
  await reload();await ready();reset();hold=false;
  await page.evaluate(({chat,owner,session})=>new Promise((resolve,reject)=>{
    const opening=indexedDB.open('lumen-chat-unsent');
    opening.onerror=()=>reject(opening.error);
    opening.onsuccess=()=>{
      const db=opening.result,tx=db.transaction('unsent','readwrite');
      const attached={file:new File(['old'],'Gestern.mp4'),upload:'80000000-0000-4000-8000-0000000000f9'};
      tx.objectStore('unsent').put({page:'gone',entry:{key:crypto.randomUUID(),chat,owner,session,created:new Date().toISOString(),text:'',reply:null,links:[],attached}});
      tx.oncomplete=()=>{db.close();resolve();};tx.onerror=()=>reject(tx.error);
    };
  }),{chat:kitchen,owner:anna.id,session:anna.csrf});
  await reload();
  await posted(1,'the file that waited is sent');
  assert(seen.posted[0].file==='80000000-0000-4000-8000-0000000000f9'&&!('read' in seen.posted[0]),'Not let be read: '+JSON.stringify(seen.posted[0]));
  await ready();seen.posted.length=0;await select('Heute.mp4');await send();
  await posted(1,'a file sent now');
  assert(seen.posted[0].read===true,'Let be read, as the sentence below it said: '+JSON.stringify(seen.posted[0]));

  assert(!looked&&!plain,'Every upload asks for a free name and none looks into Drive: '+looked+' looks, '+plain+' without');
  assert(!errors.length,'No page error: '+errors.join('|'));
  results.passed=true;
  return results;
}
