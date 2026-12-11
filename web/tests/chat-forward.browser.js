async page => {
  // Forwarding (chat-forward): every message has "Weiterleiten" in its menu; the dialog lists the person's chats, names only the chat and
  // a key, says what happened, keeps the key when it is tried again, and the new message says whose words they are (the group only
  // where the viewer has it); a forwarded message of one's own cannot be changed; nothing sideways at 390 px; contrast in the four themes.
  // Mocked API, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],posts=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),ben=person(2,'Ben'),cleo=person(3,'Cleo');
  const names=Object.fromEntries([anna,ben,cleo].map(row=>[row.id,row.name]));
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const kitchen='60000000-0000-4000-8000-000000000001',planning='60000000-0000-4000-8000-000000000002',talk='60000000-0000-4000-8000-000000000003',strange='60000000-0000-4000-8000-000000000009';
  const heads={
    [kitchen]:{id:kitchen,kind:'group',name:'Küche',icon:'house',muted:false,members:[anna,ben,cleo].map(member)},
    [planning]:{id:planning,kind:'group',name:'Planung',icon:'mountain',muted:false,members:[anna,ben].map(member)},
    [talk]:{id:talk,kind:'direct',name:'',icon:'',muted:false,members:[anna,cleo].map(member)},
  };
  const now=Date.now(),at=seq=>new Date(now-(30-seq)*60000).toISOString();
  const say=(seq,who,text,more={})=>({id:'70000000-0000-4000-8000-0000000000'+String(seq).padStart(2,'0'),seq,sender:who.id,text,note:null,about:null,created:at(seq),...more});
  const messages={
    [kitchen]:[
      say(1,ben,'Wer bringt das Brot mit?'),
      say(2,anna,'Der Plan steht.',{key:'k2'}),
      // Ben put Cleo's words here, from the group of the page and from one the page does not know.
      say(3,ben,'Der Schlüssel liegt unter dem Topf.',{forwarded:{sender:cleo.id,chat:planning,lumen:false}}),
      say(4,ben,'Termin ist Montag.',{forwarded:{sender:cleo.id,chat:strange,lumen:false}}),
      say(5,anna,'Das Angebot, das du schicktest.',{key:'k5',forwarded:{sender:ben.id,chat:talk,lumen:false}}),
      say(6,ben,'Zusammenfassung von Lumen.',{forwarded:{sender:ben.id,chat:planning,lumen:true}}),
    ],
    [planning]:[say(7,ben,'Hallo Planung.')],
    [talk]:[say(8,cleo,'Bis später.')],
  };
  page.on('pageerror',e=>errors.push(e.message));
  let refuse=0;
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/me')return send({user:anna,can_create:true});
    if(path==='/api/chats'&&method==='GET')return send({chats:Object.values(heads).map(head=>({...head,unread:0,last:messages[head.id].at(-1)})),names});
    const forward=path.match(/^\/api\/chats\/([^/]+)\/messages\/([^/]+)\/forward$/);
    if(forward&&method==='POST'){
      posts.push({from:forward[1],message:forward[2],body:request.postDataJSON(),csrf:request.headers()['x-lumen-csrf']});
      if(refuse>0){refuse--;return route.fulfill({status:404,json:{detail:'Chat nicht gefunden.'}});}
      return send({seq:99});
    }
    const room=Object.keys(heads).find(id=>path==='/api/chats/'+id);
    if(room&&method==='GET')return send({...heads[room],admin:false,messages:messages[room],reactions:[],links:[],names,pins:[],older:false,more:false,runs:[]});
    if(Object.keys(heads).some(id=>path==='/api/chats/'+id+'/read'))return send({});
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  const main=page.locator('#main-content');
  const contrast=node=>node.evaluate(element=>{
    const canvas=document.createElement('canvas');canvas.width=canvas.height=1;const ctx=canvas.getContext('2d',{willReadFrequently:true});
    const rgb=css=>{ctx.clearRect(0,0,1,1);ctx.fillStyle='#000';ctx.fillRect(0,0,1,1);ctx.fillStyle=css;ctx.fillRect(0,0,1,1);return [...ctx.getImageData(0,0,1,1).data].slice(0,3);};
    const lum=c=>{const [r,g,b]=c.map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4;});return .2126*r+.7152*g+.0722*b;};
    const bg=rgb(getComputedStyle(element.closest('.ch-bubble')).backgroundColor),fg=rgb(getComputedStyle(element).color);
    const a=lum(fg),b=lum(bg);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  });
  const open=async (name,size)=>{
    await page.setViewportSize(size);await page.goto(origin+'/?app=chat');
    await main.getByRole('button',{name}).first().click();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await page.waitForTimeout(150);
  };
  const origins=()=>page.locator('.ch-forwarded').allInnerTexts();
  const menuOf=async text=>{
    const article=page.locator('.ch-message').filter({hasText:text}).first();
    await article.hover();
    await article.locator('.ch-more').click();
    return article;
  };
  const results={themes:{}};
  for(const theme of ['glass','graphite','atelier','midnight']){
    for(const [label,size] of [['1280',{width:1280,height:900}],['390',{width:390,height:844}]]){
      await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await open(/Küche/,size);
      assert(await page.evaluate(()=>document.documentElement.dataset.theme)===theme,'Theme in use: '+theme);
      const one=results.themes[theme+'-'+label]={};
      // Whose words, and from where: the group only where this person has it, "dir" for her own, Lumen by name.
      const lines=await origins();
      assert(JSON.stringify(lines)===JSON.stringify(['Weitergeleitet von Cleo aus „Planung“','Weitergeleitet von Cleo','Weitergeleitet von Ben','Weitergeleitet von Lumen aus „Planung“']),'Origin lines: '+JSON.stringify(lines));
      one.contrast=+(await contrast(page.locator('.ch-forwarded').first())).toFixed(2);
      assert(one.contrast>=4.5,'The origin line has contrast in '+theme+': '+one.contrast);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&await page.locator('.ch-forwarded').evaluateAll(list=>list.every(e=>e.scrollWidth<=e.clientWidth+1)),'Nothing sideways at '+label);
      if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'weiterleiten'}-liste-${theme}-${label}.png`});
      // The menu has it for every message, also for the forwarded ones, and offers no changing for a forwarded one of one's own.
      let article=await menuOf('Wer bringt das Brot');
      assert(await article.getByRole('button',{name:'Weiterleiten',exact:true}).count()===1,'Forwarding is in the menu');
      article=await menuOf('Das Angebot, das du schicktest');
      assert(await article.getByRole('button',{name:'Weiterleiten',exact:true}).count()===1&&await article.getByRole('button',{name:'Ändern',exact:true}).count()===0,'A forwarded message of one\'s own can be forwarded but not changed');
      assert(await article.getByRole('button',{name:'Zurücknehmen',exact:true}).count()===1,'It can be taken back');
      article=await menuOf('Der Plan steht');
      assert(await article.getByRole('button',{name:'Ändern',exact:true}).count()===1,'A message of one\'s own that is not forwarded can still be changed');
      // The dialog.
      posts.length=0;
      await article.getByRole('button',{name:'Weiterleiten',exact:true}).click();
      const dialog=page.locator('dialog.ch-dialog');
      await dialog.waitFor();
      assert(await dialog.getByRole('heading',{name:'Weiterleiten an …'}).count()===1,'Dialog is titled');
      const targets=await dialog.locator('.ch-people button > span:last-child').allInnerTexts();
      assert(JSON.stringify(targets.map(t=>t.trim()))===JSON.stringify(['Küche','Planung','Cleo']),'The chats of the person, each once: '+JSON.stringify(targets));
      assert(await dialog.getByRole('searchbox').count()===0,'No search with few chats');
      assert(await dialog.evaluate(e=>{const r=e.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight;}),'The dialog is on the screen');
      assert(await dialog.locator('.ch-people button').evaluateAll(list=>list.every(e=>e.getBoundingClientRect().height>=32)),'Targets are big enough to hit');
      if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'weiterleiten'}-auswahl-${theme}-${label}.png`});
      if(theme==='glass'&&label==='1280'){
        // A failure says so in the dialog, tells nothing else, and the next try is the same one (same key).
        refuse=1;
        await dialog.getByRole('button',{name:/Planung/}).click();
        await dialog.getByRole('alert').waitFor();
        assert(/nicht gefunden/.test(await dialog.getByRole('alert').innerText()),'The failure is said');
        assert(await dialog.getByRole('button',{name:/Planung/}).isEnabled(),'It can be tried again');
        await dialog.getByRole('button',{name:/Planung/}).click();
        await dialog.waitFor({state:'detached'});
        assert(posts.length===2&&posts[0].body.key===posts[1].body.key&&/^[0-9a-f-]{36}$/.test(posts[0].body.key),'Same key on the second try: '+JSON.stringify(posts));
        assert(JSON.stringify(Object.keys(posts[1].body).sort())==='["key","to"]'&&posts[1].body.to===planning&&posts[1].from===kitchen&&posts[1].message===messages[kitchen][1].id&&posts[1].csrf==='synthetic-1','Only the chat and a key, from this chat and this message, with the page\'s token: '+JSON.stringify(posts[1]));
        assert((await page.locator('.ch-status').last().innerText())==='Weitergeleitet an „Planung“.','Says where it went: '+await page.locator('.ch-status').last().innerText());
      } else {
        await dialog.getByRole('button',{name:'Abbrechen'}).click();
        await dialog.waitFor({state:'detached'});
        assert(posts.length===0,'Cancelling forwards nothing');
      }
    }
  }
  // Many chats: a search, and a message is put into one chat once per try, not again by a double click.
  for(let n=0;n<8;n++){const id='61000000-0000-4000-8000-00000000000'+n;heads[id]={id,kind:'group',name:'Gruppe '+n,icon:'house',muted:false,members:[anna,ben].map(member)};messages[id]=[say(20+n,ben,'x '+n)];}
  await open(/Küche/,{width:1280,height:900});
  posts.length=0;
  const article=await menuOf('Der Plan steht');
  await article.getByRole('button',{name:'Weiterleiten',exact:true}).click();
  const dialog=page.locator('dialog.ch-dialog');await dialog.waitFor();
  await dialog.getByRole('searchbox',{name:'Chat suchen'}).fill('gruppe 7');
  assert(JSON.stringify((await dialog.locator('.ch-people button > span:last-child').allInnerTexts()).map(t=>t.trim()))==='["Gruppe 7"]','The search narrows the list');
  await dialog.getByRole('button',{name:/Gruppe 7/}).dblclick();
  await dialog.waitFor({state:'detached'});
  assert(posts.length===1,'A double click forwards once: '+posts.length);
  // English.
  await page.addInitScript(()=>localStorage.setItem('lumen-language','en'));
  await page.evaluate(()=>localStorage.setItem('lumen-language','en'));
  await open(/Küche|Kitchen/,{width:1280,height:900});
  const english=await origins();
  assert(english[0]==='Forwarded from Cleo in “Planung”'&&english[2]==='Forwarded from Ben','English origin lines: '+JSON.stringify(english));
  const again=await menuOf('Der Plan steht');
  assert(await again.getByRole('button',{name:'Forward',exact:true}).count()===1,'English menu entry');
  assert(!errors.length,'No page error: '+errors.join('|'));
  results.passed=true;
  return results;
}
