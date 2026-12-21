async page => {
  // What a message says as it reads (chat-words): addresses are links that open in a tab of their own and show what they open,
  // `code`, ``` blocks ```, **strong**, *emphasis* and "- " lists are marked, the rest stays as typed; a quote, a pinned line and the
  // list of chats show the words without the marks; names that are called stay marked; a message that has not gone reads the same;
  // nothing grows wider than the screen; links and code keep their contrast in the four themes. Mocked API, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],opened=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),ben=person(2,'Ben'),cleo=person(3,'Cleo');
  const chat='60000000-0000-4000-8000-000000000001',names={[anna.id]:'Anna',[ben.id]:'Ben',[cleo.id]:'Cleo'};
  const members=[anna,ben,cleo].map(row=>({id:row.id,since:0,read:0,delivered:0}));
  const head={id:chat,kind:'group',name:'Küche',icon:'house',muted:false,members};
  const now=Date.now(),at=seq=>new Date(now-(30-seq)*60000).toISOString();
  const say=(seq,who,text,more={})=>({id:'70000000-0000-4000-8000-0000000000'+String(seq).padStart(2,'0'),seq,sender:who.id,text,note:null,about:null,created:at(seq),...more});
  const long='https://example.org/'+'sehr-lange-adresse-'.repeat(8)+'ende';
  const messages=[
    say(1,ben,'Hast du das Rezept gesehen? https://example.org/rezepte/linsen-suppe?portion=4&scharf=ja'),
    say(2,anna,'Ja, danke! Und die Karte: www.example.org/karte (siehe auch (https://example.org/a_(b)).)',{key:'k2'}),
    say(3,ben,'Einkauf:\n- Linsen\n- Zwiebeln\n- *Sellerie* nicht vergessen',{mentions:[anna.id]}),
    say(4,cleo,'Befehl: `docker ps` und dann\n```bash\nls -la\ncd /tmp\n```\nund das ist **wichtig**, @Anna schau mal'.replace('@Anna','@Anna'),{mentions:[anna.id]}),
    say(5,cleo,'Zeile eins\nZeile zwei\n\nZeile vier, 5 * 3 * 2 und snake_case_name'),
    say(6,anna,'```\n'+'x'.repeat(10)+' sehr_lange_zeile_im_code_'.repeat(8)+'\n```\n'+long,{key:'k6'}),
    say(7,ben,'Antwort auf das Wichtige',{reply:'70000000-0000-4000-8000-000000000004',quote:{sender:cleo.id,text:'Befehl: `docker ps` und **wichtig**'}}),
    say(8,anna,'**Zusammenfassung** von Lumen:\n- Punkt *eins*\n- Punkt zwei: https://example.org/lumen\n\nFertig. `ok`',{lumen:true,key:'k8'}),
  ];
  const pins=[{id:messages[3].id,sender:cleo.id,text:'**Wichtig:** Termin `Do`'}];
  let sentOnce=false,user=anna;
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.context().route('**://example.org/**',route=>route.fulfill({contentType:'text/html',body:'<title>Ziel</title>Ziel'}));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/status')return send({ready:true});
    if(!user)return route.fulfill({status:401,json:{detail:'Bitte anmelden.'}});
    if(path==='/api/me')return send({user,can_create:true});
    if(path==='/api/chats'&&method==='GET')return send({chats:[{...head,unread:0,last:messages.at(-1)}],names});
    if(path==='/api/chats/'+chat&&method==='GET')return send({...head,admin:false,messages,reactions:[],links:[],names,pins,older:false,more:false,runs:[]});
    if(path==='/api/chats/'+chat+'/read')return send({});
    if(path==='/api/chats/'+chat+'/messages'){sentOnce=true;return route.fulfill({status:500,json:{detail:'Gerade nicht möglich.'}});}
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/acts')return send([]);
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  page.context().on('page',popup=>opened.push(popup));
  const main=page.locator('#main-content');
  const bubble=text=>page.locator('.ch-message').filter({hasText:text}).locator('.ch-bubble');
  // The colors in use, as numbers: contrast of the link and code against the bubble's color (WCAG 2).
  const contrast=(node,against)=>node.evaluate((element,against)=>{
    const canvas=document.createElement('canvas');canvas.width=canvas.height=1;const ctx=canvas.getContext('2d',{willReadFrequently:true});
    const rgb=css=>{ctx.clearRect(0,0,1,1);ctx.fillStyle='#000';ctx.fillRect(0,0,1,1);ctx.fillStyle=css;ctx.fillRect(0,0,1,1);return [...ctx.getImageData(0,0,1,1).data].slice(0,3);};
    const lum=c=>{const [r,g,b]=c.map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4;});return .2126*r+.7152*g+.0722*b;};
    const back=element.closest(against);const bg=rgb(getComputedStyle(back).backgroundColor),fg=rgb(getComputedStyle(element).color);
    const a=lum(fg),b=lum(bg);return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  },against);
  const results={themes:{}};
  const themes=['glass','graphite','atelier','midnight'];
  for(const theme of themes){
    for(const [label,size] of [['1280',{width:1280,height:900}],['390',{width:390,height:844}]]){
      await page.addInitScript(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.setViewportSize(size);await page.goto(origin+'/?app=chat');
      await main.getByRole('button',{name:/Küche/}).first().click();
      await page.locator('.ch-stream .ch-bubble').first().waitFor();
      await page.waitForTimeout(250);
      const shown=await page.evaluate(()=>document.documentElement.dataset.theme);
      assert(shown===theme,'Theme in use: '+shown+' instead of '+theme);
      const one=results.themes[theme+'-'+label]={};
      // Links: shown address is the opened one, a tab of their own, no hidden target.
      const recipe=bubble('Rezept').locator('a');
      assert(await recipe.count()===1,'One link in the recipe message');
      const href=await recipe.getAttribute('href'),text=await recipe.textContent();
      assert(href==='https://example.org/rezepte/linsen-suppe?portion=4&scharf=ja'&&text===href,'The link shows what it opens: '+href+' / '+text);
      assert(await recipe.getAttribute('target')==='_blank'&&(await recipe.getAttribute('rel')).includes('noopener'),'Link opens in a tab of its own, without opener');
      assert(await recipe.evaluate(a=>getComputedStyle(a).textDecorationLine)==='underline','A link is not marked by color alone');
      const karte=bubble('Karte').locator('a');
      assert((await karte.evaluateAll(list=>list.map(a=>a.getAttribute('href')))).join()==='https://www.example.org/karte,https://example.org/a_(b)','www. and the bracket of an address: '+await karte.evaluateAll(list=>list.map(a=>a.getAttribute('href'))));
      assert((await bubble('Karte').locator('p').innerText()).endsWith('(b)).)'),'The closing brackets and the full stop of the sentence stay text');
      // Marks.
      assert(await bubble('Einkauf').locator('ul.ch-bullets li').count()===3&&await bubble('Einkauf').locator('li em').textContent()==='Sellerie','A list of three, one emphasized');
      assert(await bubble('Einkauf').locator('ul.ch-bullets').evaluate(ul=>{const c=getComputedStyle(ul);return c.display==='block'&&c.backgroundColor==='rgba(0, 0, 0, 0)'&&c.borderTopWidth==='0px'&&ul.getBoundingClientRect().height<80;}),'The list is a list, no box of another part of the page');
      if(label==='1280'){const preview=await main.locator('.ch-rows .ch-preview').first().innerText();assert(preview.includes('Zusammenfassung von Lumen')&&!/[*`]/.test(preview),'The list of chats shows no marks: '+preview);}
      assert(await bubble('Befehl').locator('p code').textContent()==='docker ps','Code in a line');
      assert(await bubble('Befehl').locator('pre.ch-code code').textContent()==='ls -la\ncd /tmp','A block, without the name of its language');
      assert(await bubble('Befehl').locator('strong').textContent()==='wichtig'&&+await bubble('Befehl').locator('strong').evaluate(e=>getComputedStyle(e).fontWeight)>=600,'Strong');
      // The page turns off made-up italics (font-synthesis: none), so emphasis shows only with a real italic face of the font.
      assert(await bubble('Einkauf').locator('li em').evaluate(e=>getComputedStyle(e).fontStyle)==='italic'&&await page.evaluate(()=>document.fonts.ready.then(()=>[...document.fonts].some(face=>face.style==='italic'&&face.status==='loaded'))),'Emphasis is slanted with a real italic face');
      assert(await bubble('Befehl').locator('.ch-mention.me').count()===1,'A name that is called stays marked inside the text');
      // What is not marked stays as typed.
      const plainText=await bubble('Zeile eins').locator('p').innerText();
      assert(plainText==='Zeile eins\nZeile zwei\n\nZeile vier, 5 * 3 * 2 und snake_case_name'&&await bubble('Zeile eins').locator('p > *').count()===0,'Plain words stay as typed: '+JSON.stringify(plainText));
      // Lumen's message reads the same way.
      const lumen=bubble('Zusammenfassung');
      assert(await lumen.locator('strong').textContent()==='Zusammenfassung'&&await lumen.locator('li').count()===2&&await lumen.locator('a').getAttribute('href')==='https://example.org/lumen'&&await lumen.locator('code').textContent()==='ok','A message of Lumen reads like any other');
      // Quote, pinned line and the list of chats: the words without their marks.
      const quote=await bubble('Antwort auf').locator('.ch-quote').innerText();
      assert(!/[*`]/.test(quote)&&quote.includes('docker ps und wichtig'),'The quote shows no marks: '+quote);
      const pin=await page.locator('.ch-pins summary').innerText();
      assert(pin.includes('Wichtig: Termin Do')&&!/[*`]/.test(pin),'The pinned line shows no marks: '+pin);
      // Wide things scroll inside their block and never widen the page.
      const wide=bubble('sehr_lange_zeile').locator('pre.ch-code');
      const box=await wide.evaluate(pre=>({scroll:pre.scrollWidth,client:pre.clientWidth,bubble:pre.closest('.ch-bubble').getBoundingClientRect().right,view:innerWidth}));
      assert(box.scroll>box.client&&box.bubble<=box.view,'A long line of code scrolls inside its block: '+JSON.stringify(box));
      await wide.focus();assert(await page.evaluate(()=>document.activeElement.classList.contains('ch-code')),'A block that scrolls can be reached with the keyboard');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'The page does not scroll sideways');
      assert(await page.locator('.ch-stream').evaluate(stream=>stream.scrollWidth<=stream.clientWidth),'The stream does not scroll sideways');
      one.sideways=false;
      // Contrast of a link in a bubble of another and in one's own, and of code.
      one.linkOther=+(await contrast(recipe,'.ch-bubble')).toFixed(2);
      one.linkOwn=+(await contrast(karte.first(),'.ch-bubble')).toFixed(2);
      one.code=+(await contrast(bubble('Befehl').locator('p code'),'code')).toFixed(2);one.block=+(await contrast(bubble('Befehl').locator('pre.ch-code code'),'pre')).toFixed(2);
      assert(one.linkOther>=4.5&&one.linkOwn>=4.5&&one.code>=4.5&&one.block>=4.5,'Contrast of a link and of code in '+theme+': '+JSON.stringify(one));
      if(process.env.BILDER){
        const shot=part=>page.screenshot({path:`${process.env.BILDER}/${process.env.BILDNAME||'woerter'}-${theme}-${label}${part}.png`});
        await shot('');
        await page.locator('.ch-stream').evaluate(stream=>{stream.scrollTop=0;});await page.waitForTimeout(150);await shot('-oben');
      }
    }
  }
  // A message that has not gone reads the same as one that has, and after "Erneut senden" nothing changes.
  await page.setViewportSize({width:390,height:844});
  const field=main.getByRole('textbox',{name:'Nachricht',exact:true});
  await field.fill('Das ist **fett** und https://example.org/neu.\n- eins');
  // The button sends with a mouse and with a finger alike; Enter only sends with a keyboard (on a touch screen it breaks the line).
  await main.getByRole('button',{name:'Senden',exact:true}).click();
  const unsent=page.locator('.ch-message.own.refused .ch-bubble');
  await unsent.waitFor();
  assert(sentOnce&&await unsent.locator('strong').textContent()==='fett'&&await unsent.locator('a').getAttribute('href')==='https://example.org/neu'&&await unsent.locator('li').count()===1,'A message on its way reads like a sent one');
  // A click on a link opens the address in another tab and leaves the chat as it is.
  await bubble('Rezept').locator('a').click();
  await page.waitForTimeout(500);
  assert(opened.length===1&&opened[0].url().startsWith('https://example.org/rezepte/'),'The link opened in a new tab: '+opened.map(p=>p.url()));
  assert(await page.locator('.ch-menu').count()===0&&page.url().includes('app=chat'),'The click on a link opens no menu and leaves the chat');
  assert(!errors.length,'No page error: '+errors.join('|'));
  results.passed=true;
  return results;
}
