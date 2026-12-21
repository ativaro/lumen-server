async page => {
  // Who writes (chat-writing): the line under the name of the open chat says "X schreibt …" while the chat's own stream tells that X
  // writes, and goes when the time is up, when X's message arrives or when the page is not on view; nothing moves when it comes; one's
  // own writing is told to the others at most every few seconds and only while there are words; its colour has contrast in the four
  // themes. Mocked API and a made-up stream of the chat, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],signals=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),ben=person(2,'Ben'),cleo=person(3,'Cleo'),dora=person(4,'Dora'),emil=person(5,'Emil');
  const names=Object.fromEntries([anna,ben,cleo,dora,emil].map(row=>[row.id,row.name]));
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const kitchen='60000000-0000-4000-8000-000000000001',talk='60000000-0000-4000-8000-000000000002';
  const heads={
    [kitchen]:{id:kitchen,kind:'group',name:'Küche',icon:'house',muted:false,members:[anna,ben,cleo,dora].map(member)},
    [talk]:{id:talk,kind:'direct',name:'',icon:'',muted:false,members:[anna,emil].map(member)},
  };
  const now=Date.now(),at=seq=>new Date(now-(30-seq)*60000).toISOString();
  const say=(seq,who,text,more={})=>({id:'70000000-0000-4000-8000-0000000000'+String(seq).padStart(2,'0'),seq,sender:who.id,text,note:null,about:null,created:at(seq),...more});
  const messages={[kitchen]:[say(1,ben,'Wer bringt das Brot mit?'),say(2,anna,'Ich.',{key:'k2'}),say(3,cleo,'Danke!')],[talk]:[say(4,emil,'Bis später.')]};
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
    localStorage.setItem('lumen-language','de');
    // The stream of one chat, made by hand: the page opens it, the test says who writes.
    const Real=window.EventSource;
    window.__opened=[];
    window.EventSource=function(url,options){
      if(!String(url).includes('/typing'))return new Real(url,options);
      const source={url:String(url),closed:false,listeners:{},addEventListener(type,fn){(this.listeners[type]??=[]).push(fn);},close(){this.closed=true;}};
      window.__opened.push(source);return source;
    };
    window.__writes=(who,chat)=>{const open=window.__opened.filter(s=>!s.closed&&s.url.includes(chat));open.forEach(s=>s.onmessage&&s.onmessage({data:who}));return open.length;};
    window.__revoke=()=>window.__opened.filter(s=>!s.closed).forEach(s=>(s.listeners.revoked??[]).forEach(fn=>fn({})));
  });
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/me')return send({user:anna,can_create:true});
    if(path==='/api/chats'&&method==='GET')return send({chats:Object.values(heads).map(head=>({...head,unread:0,last:messages[head.id].at(-1)})),names});
    const room=Object.keys(heads).find(id=>path==='/api/chats/'+id);
    if(room&&method==='GET')return send({...heads[room],admin:false,messages:messages[room],reactions:[],links:[],names,pins:[],older:false,more:false,runs:[]});
    const typing=Object.keys(heads).find(id=>path==='/api/chats/'+id+'/typing');
    if(typing&&method==='POST'){signals.push({chat:typing,at:Date.now(),csrf:request.headers()['x-lumen-csrf']});return send({id:typing});}
    if(Object.keys(heads).some(id=>path==='/api/chats/'+id+'/read'))return send({});
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/acts')return send([]);
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  const main=page.locator('#main-content');
  const line=()=>page.locator('.ch-title small');
  const writes=(who,chat)=>page.evaluate(([who,chat])=>window.__writes(who,chat),[who,chat]);
  const geometry=()=>page.evaluate(()=>{const box=s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.top,r.height,r.width].map(Math.round).join('/')};return ['.ch-head','.ch-stream','.ch-composer'].map(box).join(' ')+' '+document.querySelector('.ch-stream').scrollHeight;});
  const contrast=node=>node.evaluate(element=>{
    const canvas=document.createElement('canvas');canvas.width=canvas.height=1;const ctx=canvas.getContext('2d',{willReadFrequently:true});
    const rgb=css=>{ctx.clearRect(0,0,1,1);ctx.fillStyle='#000';ctx.fillRect(0,0,1,1);ctx.fillStyle=css;ctx.fillRect(0,0,1,1);return [...ctx.getImageData(0,0,1,1).data].slice(0,3);};
    const lum=c=>{const [r,g,b]=c.map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4;});return .2126*r+.7152*g+.0722*b;};
    const bg=rgb(getComputedStyle(element.closest('.ch-head')).backgroundColor),fg=rgb(getComputedStyle(element).color);
    const a=lum(fg),b=lum(bg);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  });
  const open=async (name,size)=>{
    await page.setViewportSize(size);await page.goto(origin+'/?app=chat');
    await main.getByRole('button',{name}).first().click();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await page.waitForFunction(()=>window.__opened.some(s=>!s.closed&&s.url.includes('/typing')));
    await page.waitForTimeout(150);
  };
  const results={themes:{}};
  for(const theme of ['glass','graphite','atelier','midnight']){
    for(const [label,size] of [['1280',{width:1280,height:900}],['390',{width:390,height:844}]]){
      await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await open(/Küche/,size);
      assert(await page.evaluate(()=>document.documentElement.dataset.theme)===theme,'Theme in use: '+theme);
      const one=results.themes[theme+'-'+label]={};
      // One stream for the open chat, under its own address; before anyone writes the line names the members.
      assert((await page.evaluate(()=>window.__opened.filter(s=>!s.closed).map(s=>s.url).join())).endsWith('/api/chats/'+kitchen+'/typing'),'The open chat has its own stream');
      const quiet=await line().innerText();assert(/Ben/.test(quiet)&&/Cleo/.test(quiet)&&!/schreib/.test(quiet),'Members before anyone writes: '+quiet);
      const before=await geometry();
      await writes(ben.id,kitchen);
      await line().filter({hasText:'Ben schreibt …'}).waitFor();
      assert(await line().getAttribute('class')==='ch-writing','The line is marked');
      assert(await geometry()===before,'Nothing moves when someone starts to write: '+before+' → '+await geometry());
      await writes(cleo.id,kitchen);
      await line().filter({hasText:'Ben und Cleo schreiben …'}).waitFor();
      await writes(dora.id,kitchen);
      await line().filter({hasText:'3 Personen schreiben …'}).waitFor();
      // Oneself and a stranger are not shown, even if a signal said so.
      await writes(anna.id,kitchen);await writes(emil.id,kitchen);await page.waitForTimeout(100);
      assert(await line().innerText()==='3 Personen schreiben …','Neither oneself nor someone who is not in the chat: '+await line().innerText());
      one.contrast=+(await contrast(line())).toFixed(2);
      assert(one.contrast>=4.5,'The line has contrast in '+theme+': '+one.contrast);
      assert(await line().evaluate(e=>e.scrollWidth<=e.clientWidth+1)&&await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'The line fits and the page does not scroll sideways');
      if(process.env.BILDER){
        await page.locator('.ch-head').evaluate(()=>{});
        await page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'schreibt'}-${theme}-${label}.png`});
      }
      await writes(cleo.id,kitchen);await writes(dora.id,kitchen); // a name more than once is one name
    }
  }
  // A time of six seconds: the one who stops goes, the one who goes on stays.
  await open(/Küche/,{width:1280,height:900});
  await writes(ben.id,kitchen);await writes(cleo.id,kitchen);
  await line().filter({hasText:'Ben und Cleo schreiben …'}).waitFor();
  await page.waitForTimeout(3500);await writes(cleo.id,kitchen);
  await line().filter({hasText:'Cleo schreibt …'}).waitFor({timeout:4500});
  assert(!/Ben/.test(await line().innerText()),'Ben has stopped');
  await page.waitForTimeout(6300);
  assert(!/schreib/.test(await line().innerText())&&await line().getAttribute('class')===null,'Nobody writes any more: '+await line().innerText());
  // Whoever's message arrives has stopped writing.
  await writes(ben.id,kitchen);await line().filter({hasText:'Ben schreibt …'}).waitFor();
  messages[kitchen]=[...messages[kitchen],say(5,ben,'Ich bringe auch Käse mit.')];
  await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
  await page.locator('.ch-bubble').filter({hasText:'Käse'}).waitFor();
  await page.waitForTimeout(100);
  assert(!/schreib/.test(await line().innerText()),'The message of the writer ends it: '+await line().innerText());
  // A page that is not on view has no stream, and has one again when it is.
  await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'));});
  assert(await page.evaluate(()=>window.__opened.filter(s=>!s.closed).length)===0,'No stream while the page is not on view');
  await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'));});
  assert(await page.evaluate(()=>window.__opened.filter(s=>!s.closed).length)===1,'One stream again when it is');
  // The server says the person is no longer in the chat: the stream is closed.
  await page.evaluate(()=>window.__revoke());
  assert(await page.evaluate(()=>window.__opened.filter(s=>!s.closed).length)===0,'A revoked stream is closed');
  // One's own writing: told at once, then at most every three seconds, never an empty field.
  await open(/Küche/,{width:1280,height:900});
  const field=main.getByRole('textbox',{name:'Nachricht',exact:true});
  signals.length=0;
  await field.fill('H');await field.fill('Ha');await field.fill('Hal');await page.waitForTimeout(200);
  assert(signals.length===1&&signals[0].chat===kitchen&&signals[0].csrf==='synthetic-1','Written three times at once: told once, with the page\'s token: '+JSON.stringify(signals));
  await page.waitForTimeout(3200);await field.fill('Hall');await page.waitForTimeout(150);
  assert(signals.length===2&&signals[1].at-signals[0].at>=2900,'Told again after the time: '+signals.map(s=>s.at-signals[0].at));
  await page.waitForTimeout(3200);await field.fill('');await field.fill('   ');await page.waitForTimeout(100);
  assert(signals.length===2,'Nothing is told for an empty field');
  // Another chat: its own stream, and in a talk of two the line says only that the other writes.
  await main.getByRole('button',{name:/Emil/}).first().click();
  await page.waitForFunction(talk=>window.__opened.some(s=>!s.closed&&s.url.includes(talk)),talk);
  assert((await page.evaluate(()=>window.__opened.filter(s=>!s.closed).map(s=>s.url).join())).endsWith('/api/chats/'+talk+'/typing'),'The talk has its own stream, the old one is closed');
  assert(await writes(ben.id,kitchen)===0,'A signal of the other chat reaches nobody here');
  await page.locator('.ch-bubble').filter({hasText:'Bis später'}).waitFor();
  await writes(emil.id,talk);
  await page.waitForTimeout(300);
  assert(await line().innerText()==='schreibt …','A talk of two says only that the other writes: '+await line().innerText()+' / '+await page.evaluate(()=>window.__opened.map(s=>s.url+s.closed).join()));
  assert(!errors.length,'No page error: '+errors.join('|'));
  results.passed=true;
  return results;
}
