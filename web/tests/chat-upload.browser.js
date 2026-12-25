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
  // What the page asked of the Drive and of the chat.
  const seen={begun:[],puts:[],deleted:[],finished:[],posted:[]},sizes={};
  let hold=true,count=0,release=[],busy=0,taken='',lost=0;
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
    const drive=path.match(/^\/api\/drive\/uploads\/([0-9a-f-]{36})(\/finish)?$/);
    if(drive){
      const [,id,finish]=drive;
      // A name that is taken refuses the finish; an answer that is lost never reaches the page.
      const named=seen.begun.find(row=>row.session===id)?.name;
      if(finish&&named===taken)return route.fulfill({status:409,json:{detail:'Diese Datei existiert bereits. Bitte eine neue Version ausdrücklich bestätigen.'}});
      if(finish&&taken&&lost){lost--;return route.abort('failed');}
      if(finish){seen.finished.push(id);return send({id:'80000000-0000-4000-8000-0000000000f'+seen.finished.length,name:'x',version:1});}
      if(method==='POST'){
        // The page's own request id: the session has an id of its own, as on the server.
        const meta=request.postDataJSON(),session='90000000-0000-4000-8000-0000000000'+String(++count).padStart(2,'0');
        sizes[session]=meta.size;seen.begun.push({session,request:id,name:meta.name,size:meta.size});
        return send({id:session,offset:0,size:meta.size});
      }
      if(method==='PUT'){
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
  const record=async()=>{
    await main.getByRole('button',{name:'Sprachnachricht aufnehmen'}).click();
    await until(async()=>/0:0[1-9]/.test(await main.locator('.ch-rec').innerText()),'one second recorded');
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
      await until(async()=>seen.posted.length===1,'the message behind it goes once the file is called off');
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
      await until(async()=>seen.finished.length===1&&seen.posted.length===1,'the file sent again goes through');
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
  await until(async()=>seen.posted.length===1,'the words are sent');
  await page.unroute('**/api/chats/'+kitchen+'/messages');

  // The name is taken in the Drive and the answer to finishing is lost: the try that follows asks under the same name
  // (with the time of the message in it) and the same upload, so no second copy appears.
  // Before the clock is stopped further down: the time between two tries is what is tested.
  reset();hold=false;taken='Film.mp4';lost=1;
  await open({width:1280,height:900});
  await select('Film.mp4');await send();
  await until(()=>seen.posted.length===1,'sent after a lost answer',20000);
  const other=seen.begun.filter(row=>row.name!==taken);
  assert(other.length===2&&new Set(other.map(row=>row.name+' '+row.request)).size===1,'One upload under one name: '+JSON.stringify(other));
  assert(/^Film \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.mp4$/.test(other[0].name),'The name says when: '+other[0].name);
  taken='';

  reset();await open({width:1280,height:900});
  await field.fill('Zum Film');
  await select('Film.mp4');await remove.waitFor();
  await reload();await remove.waitFor();
  assert(await rows.innerText().then(text=>text.includes('Film.mp4'))&&await field.inputValue()==='Zum Film','File and words restored');
  assert(!seen.begun.length&&!seen.posted.length,'Nothing uploaded before sending');
  assert(!await page.evaluate(()=>/video-payload-123|dmlkZW8tcGF5bG9hZC0xMjM/.test(JSON.stringify(localStorage))),'No bytes in localStorage');
  assert(await rows.getByText('Entfernen',{exact:true}).isVisible(),'Visible Remove action');
  assert((await rows.boundingBox()).y<(await field.boundingBox()).y,'What goes along stands above the input');
  await send();await until(()=>seen.posted.length===1,'restored file sent');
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
  await record();
  page.once('dialog',dialog=>dialog.accept());
  await reload();
  await until(()=>rows.count(),'recording restored on direct reload');
  await send();await until(()=>seen.posted.length===2,'restored voice sent');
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
  await until(()=>seen.posted.length===1,'send without IndexedDB');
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
  await until(()=>seen.posted.length===1,'the file that waited is sent');
  assert(seen.posted[0].file==='80000000-0000-4000-8000-0000000000f9'&&!('read' in seen.posted[0]),'Not let be read: '+JSON.stringify(seen.posted[0]));
  await ready();seen.posted.length=0;await select('Heute.mp4');await send();
  await until(()=>seen.posted.length===1,'a file sent now');
  assert(seen.posted[0].read===true,'Let be read, as the sentence below it said: '+JSON.stringify(seen.posted[0]));

  assert(!errors.length,'No page error: '+errors.join('|'));
  results.passed=true;
  return results;
}
