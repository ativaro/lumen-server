async page => {
  // „Wenn in einem Chat geschrieben wird“: the start of a routine on the messages of one chat. It is set up where routines are
  // set up (editor, start "Wenn in einem Chat geschrieben wird" with the chat to choose, writer and words to narrow it) and from the
  // Info of the chat itself. The lists and the wakes of Lumen say it in words. Nothing sideways at 390 px; four themes.
  // Mocked API, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],posts=[],puts=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),ben=person(2,'Ben'),cleo=person(3,'Cleo');
  const names=Object.fromEntries([anna,ben,cleo].map(row=>[row.id,row.name]));
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const kitchen='60000000-0000-4000-8000-000000000001',talk='60000000-0000-4000-8000-000000000003';
  const heads={
    [kitchen]:{id:kitchen,kind:'group',name:'Küche',icon:'house',muted:false,members:[anna,ben,cleo].map(member)},
    [talk]:{id:talk,kind:'direct',name:'',icon:'',muted:false,members:[anna,cleo].map(member)},
  };
  const now=Date.now(),at=seq=>new Date(now-(30-seq)*60000).toISOString();
  const say=(seq,who,text)=>({id:'70000000-0000-4000-8000-0000000000'+String(seq).padStart(2,'0'),seq,sender:who.id,text,note:null,about:null,created:at(seq)});
  const messages={[kitchen]:[say(1,ben,'Wer bringt das Brot mit?')],[talk]:[say(2,cleo,'Bis später.')]};
  const wake=(id,fields)=>({id,name:'Wecken',prompt:'Sieh nach.',kind:'assistant',trigger:'interval',interval_minutes:1440,cron:'0 9 * * *',timezone:'Europe/Zurich',source_ids:[],service_refs:[],enabled:true,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_entry_id:null,origin:'lumen',wake_conversation:'80000000-0000-4000-8000-000000000001',once:false,senders:[],...fields});
  let rows=[],next=1;
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    const found=rows.find(row=>path.startsWith('/api/routines/'+row.id));
    if(path==='/api/routines'&&method==='GET')return send(rows);
    if(path==='/api/routines'&&method==='POST'){
      const body=request.postDataJSON();posts.push(body);
      const row={id:'50000000-0000-4000-8000-00000000000'+next++,...body,enabled:false,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_entry_id:null};
      rows.push(row);return send(row);
    }
    if(found&&path==='/api/routines/'+found.id&&method==='PUT'){const body=request.postDataJSON();puts.push(body);Object.assign(found,body,{revision:found.revision+1});return send(found);}
    if(found&&path==='/api/routines/'+found.id&&method==='PATCH'){const body=request.postDataJSON();Object.assign(found,{enabled:body.enabled,revision:found.revision+1});return send(found);}
    if(found&&path.endsWith('/history'))return send([]);
    if(found&&path.endsWith('/events'))return send([]);
    if(path==='/api/chats'&&method==='GET')return send({chats:Object.values(heads).map(head=>({...head,unread:0,last:messages[head.id].at(-1)})),names});
    const room=Object.keys(heads).find(id=>path==='/api/chats/'+id);
    if(room&&method==='GET')return send({...heads[room],admin:false,messages:messages[room],reactions:[],links:[],names,pins:[],older:false,more:false,runs:[]});
    if(Object.keys(heads).some(id=>path==='/api/chats/'+id+'/read'))return send({});
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/automation-budget')return send({used:3000000,remaining:477000000,limit:480000000,max_limit:480000000,revision:1});
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/me')return send({user:anna,can_create:true});
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/acts')return send([]);
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  const main=page.locator('#main-content');
  const shot=async name=>{if(process.env.BILDER)await page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'chat-weckt'}-${name}.png`});};
  const themed=async theme=>{await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);};
  const results={themes:{}};
  const dialogue=async (theme,label,size)=>{
    await page.setViewportSize(size);await page.goto(origin+'/?app=routines');
    assert(await page.evaluate(()=>document.documentElement.dataset.theme)===theme,'Theme in use: '+theme);
    await main.getByRole('button',{name:'Neue Routine'}).click();
    await main.getByRole('button',{name:/Eigene Aufgabe/}).click();
    assert(await main.getByLabel('Chat',{exact:true}).count()===0,'No chat field before the start is a chat');
    await main.getByRole('button',{name:'Wenn in einem Chat geschrieben wird'}).click();
    assert(await main.getByRole('group',{name:'Start'}).getByRole('button',{name:'Wenn in einem Chat geschrieben wird'}).getAttribute('aria-pressed')==='true','The start on a chat message is chosen');
    // The chats of the person, by the names the chat shows: the group by its name, a chat of two by the other person.
    const options=await main.getByLabel('Chat',{exact:true}).locator('option').allInnerTexts();
    assert(JSON.stringify(options)===JSON.stringify(['Chat wählen …','Küche','Cleo']),'The chats of the person: '+JSON.stringify(options));
    await main.getByLabel('Name',{exact:true}).fill('Küche im Blick');
    await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Sag mir, wenn jemand nach Brot fragt.');
    // Without a chat the routine cannot be saved, and it says what is missing.
    assert(await main.getByRole('button',{name:'Nur speichern, pausiert'}).isDisabled(),'A routine on a chat needs the chat');
    assert((await main.innerText()).includes('ein Chat'),'It says what is missing');
    await main.getByLabel('Chat',{exact:true}).selectOption(kitchen);
    await main.getByLabel('Nur Nachrichten von').fill(' Ben ,, ');
    await main.getByLabel('Nur mit den Stichworten').fill('Brot; Kuchen');
    const summary=await main.locator('.routine-flow-summary').innerText();
    assert(summary.includes('Küche')&&summary.includes('nur von Ben')&&summary.includes('mit Brot, Kuchen'),'The summary names chat, writer and words: '+summary);
    // Another start has none of the fields, and what was typed stays when the start comes back.
    await main.getByRole('button',{name:'Wenn neue Mail kommt'}).click();
    assert(await main.getByLabel('Chat',{exact:true}).count()===0&&await main.getByLabel('Nur mit den Stichworten').count()===0,'Another start has no chat fields');
    await main.getByRole('button',{name:'Wenn in einem Chat geschrieben wird'}).click();
    assert(await main.getByLabel('Chat',{exact:true}).inputValue()===kitchen&&await main.getByLabel('Nur mit den Stichworten').inputValue()==='Brot; Kuchen','What was chosen is still there');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Nothing sideways at '+label);
    await shot('editor-'+theme+'-'+label);
    return main;
  };
  for(const theme of ['glass','graphite','atelier','midnight']){
    for(const [label,size] of [['1280',{width:1280,height:900}],['390',{width:390,height:844}]]){
      await themed(theme);
      posts.length=0;rows=[];next=1;
      await dialogue(theme,label,size);
      if(theme==='glass'&&label==='1280'){
        await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
        await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
        const body=posts.at(-1);
        assert(body.name==='Küche im Blick'&&body.trigger==='chat.message'&&body.chat_id===kitchen&&JSON.stringify(body.senders)==='["Ben"]'&&JSON.stringify(body.words)==='["Brot","Kuchen"]','Chat, writer and trimmed words are sent: '+JSON.stringify(body));
        await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
        await main.getByText('Bei einer Nachricht in „Küche“ von Ben mit Brot, Kuchen',{exact:true}).waitFor();
        // Its own page says the start in the same words.
        await main.locator('tr').filter({hasText:'Küche im Blick'}).getByRole('button',{name:'Öffnen'}).click();
        await main.getByText('Bei einer Nachricht in „Küche“ von Ben mit Brot, Kuchen',{exact:false}).first().waitFor();
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Nothing sideways on the page of the routine');
        await shot('detail-'+theme+'-'+label);
        await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
        // Changing it again keeps the chat; the list and a wake of Lumen say it in words.
        rows=[...rows,wake('60000000-0000-4000-8000-000000000006',{name:'Küche',prompt:'Sag Bescheid, wenn jemand nach dem Brot fragt.',trigger:'chat.message',chat_id:kitchen,senders:['Ben'],words:[]}),
          wake('60000000-0000-4000-8000-000000000007',{name:'Chat',prompt:'Lies mit.',trigger:'chat.message',chat_id:talk,senders:[],words:['Termin']})];
        await page.goto(origin+'/?app=routines');
        await main.getByText('Lumen meldet sich wieder bei einer Nachricht in „Küche“ von Ben',{exact:true}).waitFor();
        await main.getByText('Lumen meldet sich wieder bei einer Nachricht in „Cleo“ mit Termin',{exact:true}).waitFor();
        await main.locator('tr').filter({hasText:'Küche im Blick'}).getByRole('button',{name:'Öffnen'}).click();
        await main.getByRole('button',{name:'Bearbeiten'}).click();
        assert(await main.getByLabel('Chat',{exact:true}).inputValue()===kitchen&&await main.getByLabel('Nur Nachrichten von').inputValue()==='Ben','Changing keeps the chat and the writer');
        await main.getByLabel('Nur mit den Stichworten').fill('');
        await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
        await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
        assert(puts.length===1&&puts[0].chat_id===kitchen&&JSON.stringify(puts[0].words)==='[]','The words can be taken away: '+JSON.stringify(puts));
        // Any other routine sends neither chat nor words.
        assert(posts.slice(0,-1).every(body=>!('chat_id' in body)&&!('words' in body)),'Other routines send no chat fields');
      }
    }
  }
  // From the Info of the chat: one button, and the editor comes with the chat chosen and the start set.
  for(const [theme,label,size] of [['glass','1280',{width:1280,height:900}],['graphite','390',{width:390,height:844}]]){
    await themed(theme);rows=[];posts.length=0;next=1;
    await page.setViewportSize(size);await page.goto(origin+'/?app=chat');
    await main.getByRole('button',{name:/Küche/}).first().click();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await page.getByRole('button',{name:'Gruppeninfo öffnen: Küche'}).click();
    const watch=page.locator('#ch-side').getByRole('button',{name:'Lumen achtet hier auf Nachrichten'});
    await watch.waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Nothing sideways in the Info at '+label);
    await shot('info-'+theme+'-'+label);
    await watch.click();
    await main.getByLabel('Chat',{exact:true}).waitFor();
    assert(await main.getByLabel('Chat',{exact:true}).inputValue()===kitchen,'The chat of the Info is chosen');
    assert(await main.getByLabel('Name',{exact:true}).inputValue()==='Im Chat mitlesen'&&(await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').inputValue()).includes('Schreibe nichts in den Chat ohne mein Erlauben'),'The template for a chat is taken');
    assert(await main.getByRole('group',{name:'Start'}).getByRole('button',{name:'Wenn in einem Chat geschrieben wird'}).getAttribute('aria-pressed')==='true','The start is a chat message');
    await shot('aus-chat-'+theme+'-'+label);
    await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
    await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
    assert(posts.at(-1).chat_id===kitchen&&posts.at(-1).trigger==='chat.message'&&JSON.stringify(posts.at(-1).words)==='[]','Saved with the chat of the Info: '+JSON.stringify(posts.at(-1)));
  }
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return {ok:true,posts:posts.length,puts:puts.length};
}
