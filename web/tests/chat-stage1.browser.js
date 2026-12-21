async page => {
  // Chat & Meet: a picture opens large in the chat, in the browser and in both app windows; a new computer is
  // offered the right "chat"; the unread count stands beside the name; on a phone the chat's name stays readable.
  // Mocked API, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const failed=[],errors=[],posts=[],results={},check=(value,message)=>{if(!value)failed.push(message);};
  page.on('pageerror',e=>errors.push(e.message));
  const anna={id:'40000000-0000-4000-8000-000000000001',name:'Anna',email:'anna@test.invalid',csrf:'synthetic',admin:false};
  const ben={id:'40000000-0000-4000-8000-000000000002',name:'Ben'};
  const room='60000000-0000-4000-8000-000000000001',photo='70000000-0000-4000-8000-000000000001';
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const head={id:room,kind:'group',name:'Gartenhaus',icon:'house',muted:false,pinned:false,members:[anna,ben].map(member)};
  const message={id:photo,seq:1,sender:ben.id,text:'Schau mal',note:null,about:null,created:new Date().toISOString(),file:{name:'Dach.png',mime:'image/png',size:4096}};
  const names={[anna.id]:'Anna',[ben.id]:'Ben'};
  let surface='browser',meetings=false,linked=[],project=null;
  const planned=[];
  let over=true;
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.goto(origin+'/');
  const picture=Buffer.from((await page.evaluate(()=>{const c=document.createElement('canvas');c.width=800;c.height=600;const x=c.getContext('2d');x.fillStyle='#4a7';x.fillRect(0,0,800,600);return c.toDataURL('image/png');})).split(',')[1],'base64');
  await page.route('**/api/**',route=>{
    const request=route.request(),path=new URL(request.url()).pathname,send=json=>route.fulfill({json});
    if(path==='/api/calendar/local')return send([]);
    if(path==='/api/me')return send({user:surface==='desktop'?{...anna,desktop_app:'chat',capabilities:['chat']}:surface==='mobile'?{...anna,capabilities:['chat','notifications']}:anna,can_create:true});
    if(path===`/api/chats/${room}/messages/${photo}/file`)return route.fulfill({contentType:'image/png',body:picture});
    if(path===`/api/chats/${room}/pin`){posts.push(request.postDataJSON());head.pinned=request.postDataJSON().pinned;return send({id:room});}
    if(path==='/api/chats'&&request.method()==='GET')return send({chats:[{...head,unread:5,mentioned:false,last:message}],names});
    if(path==='/api/chats/'+room)return send({...head,admin:false,messages:[message],reactions:[],links:linked,project,names,pins:[],older:false,more:false,runs:[]});
    if(path==='/api/chats/people')return send({people:[ben]});
    if(path==='/api/meetings')return send({on:meetings,meetings:over?[]:[{id:photo,chat:room,title:'',starts:null,by:ben.id,host:false,key:'k',script:false}]});
    if(path===`/api/chats/${room}/meetings`){planned.push(request.postDataJSON());return planned.length===1?route.abort('failed'):send({id:photo});}
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path.endsWith('/events/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/acts','/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions','/api/devices'].includes(path))return send([]);
    return send({});
  });
  const open=async(kind,size,more='')=>{
    surface=kind;await page.setViewportSize(size);
    await page.goto(origin+'/?'+(kind==='browser'?'':'presentation='+kind+'&')+'app=chat&chat='+room+more);
    await page.locator('.ch-head').waitFor();
    await page.locator('.ch-picture img').waitFor();
    await page.waitForTimeout(200);
  };

  // --- picture: a click shows it large in the chat, with Speichern and Schließen.
  for(const kind of ['browser','desktop','mobile']){
    await open(kind,kind==='mobile'?{width:375,height:760}:{width:1100,height:800});
    let elsewhere=0;const opened=popup=>{elsewhere++;void popup.close();};page.context().on('page',opened);
    const address=page.url();
    await page.locator('.ch-picture').click();
    const view=page.locator('dialog.photo-lightbox');
    await view.waitFor({timeout:3000}).catch(()=>{});
    page.context().off('page',opened);
    check(elsewhere===0&&page.url()===address,kind+': the click leaves the chat');
    if(!await view.count()){failed.push(kind+': no picture view');continue;}
    const image=view.locator('img.photo-lightbox-image');
    await image.waitFor();
    const box=await image.boundingBox();
    check(box.width>=page.viewportSize().width*.8,kind+': the picture is not large '+box.width);
    const save=view.getByRole('link',{name:'Speichern'});
    check(await save.count()===1&&await save.getAttribute('href')===`/api/chats/${room}/messages/${photo}/file`&&await save.getAttribute('download')==='Dach.png',kind+': no Speichern of the file');
    check(await view.getByRole('button',{name:/Bilddetails|Vorheriges|Nächstes/}).count()===0,kind+': controls of Photos in the chat');
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/bild-${kind}.png`});
    await view.getByRole('button',{name:'Schließen',exact:true}).click();
    check(await view.count()===0&&await page.locator('.ch-head').isVisible(),kind+': closing does not return to the chat');
  }

  // --- cards: a window of Lumen Desktop shows its app only, so there a note, file or project is a link to this Server,
  // which the app opens in the browser; in the browser and on the phone the card stays a button.
  const thing=(kind,n,title,how='shared')=>({message:photo,how,kind,id:'71000000-0000-4000-8000-00000000000'+n,title});
  // Without the right the server gives the window nothing of a thing but that it is there: then the link leads the
  // browser to the message (the project card in the info: to the chat), which shows it there.
  const locked=how=>({message:photo,how,locked:true});
  linked=[thing('note',1,'Plan'),thing('file',2,'Masse.pdf'),thing('project',3,'Dachausbau'),locked('shared'),thing('note',4,'Liste','made'),locked('made')];
  project={locked:true};
  const there=origin+'/?app=chat&chat='+room;
  const wanted=['app=note&note=','app=files&file=','app=projects&project=',null,'app=note&note=',null].map((query,n)=>query?origin+'/?'+query+linked[n].id:there+'&message='+photo);
  const cards=page.locator('.ch-bubble .lk-card,.lk-made > *');
  for(const kind of ['browser','mobile','desktop']){
    await open(kind,kind==='mobile'?{width:375,height:760}:{width:1100,height:800});
    const tags=await cards.evaluateAll(all=>all.map(card=>card.tagName));
    check(tags.join()===(kind==='desktop'?Array(6).fill('A').join():'BUTTON,BUTTON,BUTTON,DIV,BUTTON,SPAN'),kind+': the cards are '+tags);
    if(kind!=='desktop')continue;
    for(const [n,address] of wanted.entries()){
      await open(kind,{width:1100,height:800});
      let outside;const grab=popup=>{outside=popup;};page.context().on('page',grab);
      await cards.nth(n).click();await page.waitForTimeout(400);page.context().off('page',grab);
      check(!await page.getByText('Diese App ist nicht verf\u00fcgbar.').count(),'desktop: card '+n+' says the app is unavailable');
      check(outside?.url()===address,'desktop: card '+n+' opens '+outside?.url());
      await outside?.close();
    }
    await open(kind,{width:1100,height:800});
    await page.locator('.ch-head .ch-who').click();
    const inInfo=page.locator('.ch-side .lk-card');
    check(await inInfo.getAttribute('href')==='/?app=chat&chat='+room&&await inInfo.getAttribute('target')==='_blank','desktop: the locked project card in the info is no link');
  }
  // The link is the address the browser itself shows after a click on the card.
  const seen=errors.length;
  for(const [n,address] of wanted.entries()){
    if(linked[n].locked)continue;
    await open('browser',{width:1100,height:800});
    await cards.nth(n).click();await page.waitForTimeout(400);
    const now=new URL(page.url()).searchParams;
    check([...new URL(address).searchParams].every(([key,value])=>now.get(key)===value),'browser: card '+n+' shows '+page.url());
  }
  errors.length=seen; // The other apps get no data of their own here.
  linked=[];project=null;

  // --- rights: connecting a computer offers "Chat & Meet" and notifications already chosen, data areas not.
  surface='browser';await page.setViewportSize({width:1280,height:900});await page.goto(origin+'/?app=devices');
  await page.getByRole('button',{name:'Gerät hinzufügen'}).first().click();
  await page.getByRole('button',{name:/Lumen Desktop/}).click();
  const rights=page.locator('fieldset.device-rights');
  await rights.waitFor();
  check(await rights.getByRole('checkbox',{name:'Chat & Meet',exact:true}).isChecked(),'rights: "Chat & Meet" is not chosen');
  check(await rights.getByRole('checkbox',{name:'Benachrichtigungen',exact:true}).isChecked(),'rights: notifications are not chosen');
  check(!await rights.getByRole('checkbox',{name:'Projekte synchronisieren',exact:true}).isChecked(),'rights: a data area is chosen');

  // --- count: the unread number stands beside the name "Chat & Meet".
  for(const width of [1280,1600]){
    await open('browser',{width,height:900});
    const count=page.locator('.panorama-apps button[aria-current=page]');
    await count.locator('.app-count').waitFor();
    const at=await count.evaluate(button=>{
      const name=button.querySelector('span:not(.lumen-app-icon):not(.app-count)').getBoundingClientRect(),number=button.querySelector('.app-count').getBoundingClientRect(),own=button.getBoundingClientRect();
      const nav=button.parentElement.getBoundingClientRect();
      return {text:button.querySelector('.app-count').textContent,gap:number.left-name.right,off:Math.abs((number.top+number.bottom-name.top-name.bottom)/2),inside:number.right<=own.right+.5&&name.left>=own.left-.5&&own.right<=nav.right+.5};
    });
    results['count-'+width]=at;
    check(at.text==='5'&&at.gap>=0&&at.gap<=12&&at.off<=2&&at.inside,'count at '+width+': '+JSON.stringify(at));
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/zaehler-${width}.png`});
  }

  // --- narrow: the name stays readable at 375 px; pinning sits in the chat's info there.
  const name=()=>page.locator('.ch-head h2').evaluate(h=>({width:Math.round(h.getBoundingClientRect().width),whole:h.scrollWidth<=h.clientWidth}));
  for(const [label,kind,on] of [['browser with meetings','browser',true],['browser','browser',false],['mobile','mobile',false],['desktop','desktop',false]]){
    meetings=on;head.pinned=false;
    await open(kind,{width:375,height:760});
    const title=results['name-'+label]=await name();
    check(title.width>=100&&title.whole,'name at 375, '+label+': '+JSON.stringify(title));
    check(await page.locator('.ch-head').evaluate(h=>h.scrollWidth<=h.clientWidth),'header overflows, '+label);
    check(await page.locator('.ch-head').getByRole('button',{name:'Chat anheften'}).count()===0,'pin still in the narrow header, '+label);
    check(await page.locator('.ch-head').getByRole('button',{name:'Lumen öffnen'}).locator('.lumen-halo').isVisible(),'Lumen sign missing in the narrow header, '+label);
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/kopf-375-${label.replaceAll(' ','-')}.png`});
    // A name squeezed to nothing cannot be tapped; the info then stays closed.
    await page.locator('.ch-head .ch-who').click({timeout:3000}).catch(()=>{});
    const pin=page.locator('.ch-side').getByRole('button',{name:'Chat anheften'});
    if(!await pin.count()){failed.push('no pinning in the info, '+label);continue;}
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/info-375-${label.replaceAll(' ','-')}.png`});
    if(on){
      await page.locator('.ch-side').getByRole('button',{name:'Besprechung ansetzen'}).click({timeout:3000}).catch(()=>{});
      const planning=page.getByLabel('Beginn');
      check(await planning.isVisible(),'planning from the info opens no dialog');
      await page.keyboard.press('Escape');
      await planning.waitFor({state:'detached',timeout:3000}).catch(()=>{});
    }
    posts.length=0;
    await pin.click();
    await page.locator('.ch-side').getByRole('button',{name:'Chat lösen'}).waitFor({timeout:3000}).catch(()=>{});
    check(JSON.stringify(posts)==='[{"pinned":true}]','pinning from the info, '+label+': '+JSON.stringify(posts));
  }
  // The header goes by its own width: with the side view open the name is still there.
  meetings=true;head.pinned=false;
  for(const width of [761,1024,1280]){
    await open('browser',{width,height:900});
    const closed=results['name-'+width]=await name();
    check(closed.width>=100&&closed.whole,'name at '+width+': '+JSON.stringify(closed));
    if(width===761)continue; // Three columns leave no header there; that is older than this stage.
    await page.locator('.ch-head .ch-who').click();
    const beside=results['name-'+width+'-side']=await name();
    check(beside.width>=100&&beside.whole,'name at '+width+' beside the info: '+JSON.stringify(beside));
  }
  await page.locator('.ch-side .ch-close').click();
  await page.setViewportSize({width:1600,height:900});
  check(await page.locator('.ch-head').getByRole('button',{name:'Chat anheften'}).isVisible(),'pin missing in the wide header');
  check(await page.locator('.ch-head').getByRole('button',{name:'Besprechung ansetzen'}).isVisible(),'planning missing in the wide header');

  // --- planning: sent again after a lost answer it carries the same key, so the Server makes one meeting of it.
  await open('browser',{width:1280,height:900});
  await page.locator('.ch-head').getByRole('button',{name:'Besprechung ansetzen'}).click();
  const plan=page.getByRole('dialog'),submit=plan.getByRole('button',{name:'Ansetzen',exact:true});
  await submit.click();await plan.getByRole('alert').waitFor();await submit.click();await plan.waitFor({state:'detached'});
  check(planned.length===2&&planned[0].key&&JSON.stringify(planned[0])===JSON.stringify(planned[1]),'planning again: '+JSON.stringify(planned));

  // --- "Daraus anlegen": the Server refuses a chat window of Lumen Desktop everything that would be made in another app
  // (and it cannot show the Tresor), so there the entry is a link to the message, where the browser offers it all.
  for(const kind of ['desktop','browser']){
    await open(kind,{width:1100,height:800});
    await page.locator('[data-message="'+photo+'"] .ch-more').click();
    const entry=page.locator('.ch-menu').getByText('Daraus anlegen',{exact:true}),other=page.locator('.ch-menu').getByRole('button',{name:'Weiterleiten'});
    const seen=await entry.evaluate(e=>({tag:e.tagName,target:e.getAttribute('target'),to:e.getAttribute('href'),line:getComputedStyle(e).textDecorationLine,font:getComputedStyle(e).font,height:e.getBoundingClientRect().height}));
    const beside=await other.evaluate(e=>({font:getComputedStyle(e).font,height:e.getBoundingClientRect().height}));
    check(seen.line==='none'&&seen.font===beside.font&&seen.height===beside.height,kind+': the entry looks unlike its neighbours '+JSON.stringify([seen,beside]));
    if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/anlegen-${kind}.png`});
    if(kind==='browser'){check(seen.tag==='BUTTON','browser: Daraus anlegen is no button');await entry.click();await page.getByRole('dialog',{name:'Daraus anlegen'}).waitFor();continue;}
    check(seen.tag==='A'&&seen.target==='_blank'&&seen.to===`/?app=chat&chat=${room}&message=${photo}`,'desktop: Daraus anlegen '+JSON.stringify(seen));
    const address=page.url(),popup=page.context().waitForEvent('page',{timeout:3000}).catch(()=>null);
    await entry.click();
    const other_window=await popup;
    await page.locator('.ch-menu').waitFor({state:'detached',timeout:3000}).catch(()=>{});
    check(!!other_window&&page.url()===address&&await page.locator('.ch-head').isVisible()&&await page.locator('.ch-menu').count()===0,'desktop: the message opens elsewhere and the chat stays');
    await other_window?.close();
  }

  // --- a Mitteilung of a meeting that is over (a missed call) opens its chat alone, no entrance nobody can pass; of one
  // that is still on it opens the entrance.
  for(const ended of [true,false]){
    over=ended;await open('browser',{width:1280,height:900});
    await page.evaluate(([id,meeting])=>window.dispatchEvent(new CustomEvent('lumen-open',{detail:{page:'chat',jump:{kind:'chat',id,meeting}}})),[room,photo]);
    await page.waitForTimeout(700);
    check(await page.locator('.mt').count()===(ended?0:1),`notice of a meeting ${ended?'that is over':'that is on'}: ${await page.locator('.mt').count()} entrances`);
  }

  if(errors.length)failed.push('page errors: '+errors.join(' | '));
  if(failed.length)throw Error(failed.join('\n'));
  return {passed:true,...results};
}
