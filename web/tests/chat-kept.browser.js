async page => {
  // Chat & Meet in the window of Lumen Desktop (presentation=desktop). The app around the page keeps one text per account
  // over its restart (`window.lumenKept`): what is written and not yet sent (the chat's input, the question to Lumen), and
  // what has not left, never a file. After the restart (a fresh browser context, only the app's text carried over) the
  // words are back, the unsent message stands there as not sent (the new window has a new sign-in) and goes or is
  // discarded as the person says; sent, discarded and emptied, nothing is kept. The window asks before closing only
  // for what it cannot keep (a file); an app without the store (a window of an older Lumen Desktop) asks as before.
  // Mocked API, no server.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const failed=[],errors=[],check=(value,message)=>{if(!value)failed.push(message);};
  const anna={id:'40000000-0000-4000-8000-000000000001',name:'Anna',email:'anna@test.invalid',admin:false};
  const ben={id:'40000000-0000-4000-8000-000000000002',name:'Ben'};
  const chatId='60000000-0000-4000-8000-000000000001',names={[anna.id]:'Anna',[ben.id]:'Ben'};
  const member=row=>({id:row.id,since:0,read:0,delivered:0});
  const head={id:chatId,kind:'group',name:'Küche',icon:'house',muted:false,pinned:false,members:[anna,ben].map(member)};
  // The app's store outlives every page; `posts` are the messages the server took.
  let appText='',takes=0,posts=[],messages=[],refusing=true,csrf='lauf-1',readFails=false,offline=false;
  const prepare=async(tab,keeps=true)=>{
    tab.on('pageerror',e=>errors.push(e.message));
    if(keeps){
      await tab.exposeFunction('__appGet',()=>{if(readFails)throw Error('not read');return appText;});
      await tab.exposeFunction('__appSet',text=>{appText=text;takes++;});
    }
    await tab.addInitScript(keeps=>{
      localStorage.setItem('lumen-language','de');
      if(keeps)window.lumenKept={get:()=>window.__appGet(),set:text=>{void window.__appSet(text);}};
    },keeps);
    await tab.route('**/api/**',route=>{
      const request=route.request(),path=new URL(request.url()).pathname,send=json=>route.fulfill({json});
      if(path==='/api/me')return send({user:{...anna,csrf,desktop_app:'chat',capabilities:['chat']},can_create:true});
      if(path==='/api/chats'&&request.method()==='GET')return send({chats:[{...head,unread:0,last:messages.at(-1)??null}],names});
      if(path==='/api/chats/'+chatId)return send({...head,admin:false,messages,reactions:[],links:[],project:null,names,pins:[],older:false,more:false,runs:[]});
      if(offline&&(path.startsWith('/api/drive/uploads/')||path==='/api/chats/'+chatId+'/messages'))return route.abort('connectionrefused');
      if(path.startsWith('/api/drive/uploads/')&&refusing)return route.fulfill({status:500,json:{detail:'Gerade nicht möglich.'}});
      if(path==='/api/chats/'+chatId+'/messages'){
        if(refusing)return route.fulfill({status:500,json:{detail:'Gerade nicht möglich.'}});
        const body=request.postDataJSON();posts.push(body);
        messages.push({id:'70000000-0000-4000-8000-00000000000'+posts.length,seq:posts.length,sender:anna.id,text:body.text,key:body.key,note:null,about:null,created:new Date().toISOString()});
        return send({seq:posts.length});
      }
      if(path==='/api/status')return send({ready:true});
      if(path==='/api/health')return send({worker:true});
      if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
      if(path==='/api/meetings')return send({on:false,meetings:[]});
      if(path.endsWith('/events/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
      if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
      if(['/api/acts','/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions','/api/devices'].includes(path))return send([]);
      return send({});
    });
  };
  const open=async tab=>{
    await tab.goto(origin+'/?presentation=desktop&app=chat&chat='+chatId);
    await tab.locator('.ch-head').waitFor();
  };
  const waitFor=async(test,message)=>{
    for(let turn=0;turn<80;turn++){if(test())return true;await new Promise(done=>setTimeout(done,100));}
    failed.push(message);return false;
  };
  const parts=tab=>({main:tab.locator('#main-content'),field:tab.locator('#main-content').getByRole('textbox',{name:'Nachricht',exact:true}),
    ask:tab.locator('#main-content').getByRole('textbox',{name:'Nachricht an Lumen',exact:true})});
  // What the window's closing would ask about: the page says so to a `beforeunload` of its own.
  const asks=tab=>tab.evaluate(()=>!dispatchEvent(new Event('beforeunload',{cancelable:true})));
  const send=tab=>parts(tab).main.getByRole('button',{name:'Senden',exact:true}).click();

  // --- First run: a message that did not go, words in the input, a question to Lumen.
  await page.setViewportSize({width:1440,height:1000});
  await prepare(page);
  await open(page);
  let one=parts(page);
  await one.field.fill('Nicht gesendet');
  await send(page);
  await one.main.getByRole('button',{name:'Erneut senden'}).waitFor();
  await one.field.fill('Entwurf bleibt');
  await one.main.getByRole('button',{name:'Lumen öffnen'}).click();
  await one.ask.fill('Frage im Lumen-Fenster');
  await waitFor(()=>appText.includes('Entwurf bleibt')&&appText.includes('Frage im Lumen-Fenster')&&appText.includes('Nicht gesendet'),'the app does not get the words and the message');
  let copy=appText?JSON.parse(appText):{local:{},unsent:[]};
  check(copy.owner===anna.id,'the text names its account');
  check(Object.keys(copy.local).length===2&&copy.unsent.length===1&&copy.unsent[0].text==='Nicht gesendet','the text holds the words, the question and the message that did not go: '+appText.slice(0,400));
  const key=copy.unsent[0]?.key;
  check(!await asks(page),'words and an unsent message are kept: closing asks nothing');
  // A file cannot be kept: closing asks, and the file is nowhere in the app's text.
  await one.main.locator('.ch-composer input[type=file]').setInputFiles({name:'geheim.txt',mimeType:'text/plain',buffer:Buffer.from('geheim')});
  await one.main.locator('.ch-waiting').waitFor();
  check(await asks(page),'a file waits: closing asks');
  await page.waitForTimeout(500);
  check(!appText.includes('geheim'),'no file, not even its name, goes to the app');
  const kept=appText;
  await page.context().close();

  // --- After the restart: nothing but the app's text.
  csrf='lauf-2';posts=[];messages=[];
  const context=await page.context().browser().newContext({viewport:{width:1440,height:1000},hasTouch:!!process.env.TOUCH});
  const tab=await context.newPage();
  await prepare(tab);
  await open(tab);
  const two=parts(tab);
  check(await two.field.inputValue()==='Entwurf bleibt','the words of the input are back: '+await two.field.inputValue());
  await two.main.getByRole('button',{name:'Erneut senden'}).waitFor();
  const bubble=two.main.getByRole('article').filter({hasText:'Nicht gesendet'});
  check(await bubble.getByRole('button',{name:'Verwerfen'}).count()===1,'the message that did not go can be discarded');
  await tab.waitForTimeout(700);
  check(posts.length===0&&appText===kept,'the new window sends nothing by itself: its sign-in is a new one');
  await two.main.getByRole('button',{name:'Lumen öffnen'}).click();
  check(await two.ask.inputValue()==='Frage im Lumen-Fenster','the question to Lumen is back');
  refusing=false;
  await bubble.getByRole('button',{name:'Erneut senden'}).click();
  await waitFor(()=>posts.length===1,'sending again does not send');
  check(posts[0]?.key===key&&posts[0]?.text==='Nicht gesendet','sent again with its key and its words');
  await waitFor(()=>appText&&JSON.parse(appText).unsent.length===0,'a sent message stays in the app');
  // Sent: the draft goes with it.
  await send(tab);
  await waitFor(()=>posts.length===2&&posts[1].text==='Entwurf bleibt','the draft is not sent');
  await two.ask.fill('');
  await waitFor(()=>appText==='','nothing left to keep, but the app has a text: '+appText.slice(0,300));
  // Discard: a message that did not go and is thrown away is not kept either.
  refusing=true;
  await two.field.fill('Zweite');
  await send(tab);
  await two.main.getByRole('article').filter({hasText:'Zweite'}).getByRole('button',{name:'Verwerfen'}).click();
  await waitFor(()=>appText==='','a discarded message stays in the app: '+appText.slice(0,300));
  await context.close();

  // --- A message with a file: the words come along, the file cannot.
  const attach=(tab,name)=>parts(tab).main.locator('.ch-composer input[type=file]').setInputFiles({name,mimeType:'text/plain',buffer:Buffer.from(name)});
  const browser=page.context().browser();
  const fresh=async()=>{const c=await browser.newContext({viewport:{width:1440,height:1000},hasTouch:!!process.env.TOUCH});const t=await c.newPage();await prepare(t);return [c,t];};
  appText='';messages=[];posts=[];refusing=true;csrf='lauf-3';
  let [firstContext,firstTab]=await fresh();
  await open(firstTab);
  let file=parts(firstTab);
  await attach(firstTab,'geheim.txt');
  await file.main.locator('.ch-waiting').waitFor();
  await file.field.fill('Mit Datei');
  await send(firstTab);
  await file.main.getByRole('article').filter({hasText:'Mit Datei'}).getByRole('button',{name:'Erneut senden'}).waitFor();
  await file.field.fill('Anderes');
  await waitFor(()=>appText.includes('Mit Datei')&&appText.includes('Anderes'),'the words of the message with a file do not reach the app');
  copy=JSON.parse(appText);
  check(!appText.includes('geheim'),'a file name goes to the app');
  check(copy.unsent.length===1&&copy.unsent[0].attached===null&&copy.unsent[0].lost===true,'the message with a file is kept without it, and says so: '+appText.slice(0,500));
  check(await asks(firstTab),'the file in the message cannot be kept: closing asks');
  await firstContext.close();
  csrf='lauf-4';
  let [restartContext,restartTab]=await fresh();
  await open(restartTab);
  file=parts(restartTab);
  const lost=file.main.getByRole('article').filter({hasText:'Mit Datei'});
  await lost.getByRole('button',{name:'Verwerfen'}).waitFor();
  check(await file.field.inputValue()==='Anderes','the draft is back beside it');
  check(/nach dem Neustart nicht mehr da/.test(await lost.innerText()),'the message does not say why it did not go');
  check(await lost.getByRole('button',{name:'Erneut senden'}).count()===0&&await lost.getByRole('button',{name:'Ändern'}).count()===0,'offered to send it again without its file');
  await new Promise(done=>setTimeout(done,700));
  check(posts.length===0,'a message without its file went');
  await lost.getByRole('button',{name:'Verwerfen'}).click();
  await lost.waitFor({state:'detached'});
  await waitFor(()=>!appText.includes('Mit Datei'),'a discarded message stays in the app');
  await restartContext.close();
  // Nothing else in the input: the words go back into it, to attach the file again there.
  appText='';csrf='lauf-5';
  [firstContext,firstTab]=await fresh();
  await open(firstTab);
  file=parts(firstTab);
  await attach(firstTab,'geheim.txt');
  await file.main.locator('.ch-waiting').waitFor();
  await file.field.fill('Nur mit Datei');
  await send(firstTab);
  await file.main.getByRole('article').filter({hasText:'Nur mit Datei'}).getByRole('button',{name:'Erneut senden'}).waitFor();
  await waitFor(()=>appText.includes('Nur mit Datei'),'the message with a file does not reach the app');
  await firstContext.close();
  csrf='lauf-6';
  [restartContext,restartTab]=await fresh();
  await open(restartTab);
  file=parts(restartTab);
  await file.main.getByText('Die Datei ist nach dem Neustart nicht mehr da',{exact:false}).waitFor();
  check(await file.field.inputValue()==='Nur mit Datei','the words are not back in the input');
  check(await file.main.getByRole('article').filter({hasText:'Nur mit Datei'}).count()===0,'the same message twice');
  check(posts.length===0,'a message without its file went');
  await restartContext.close();

  // --- The same page loaded again (the device still holds the file): the message keeps its file and the app keeps its copy.
  appText='';messages=[];posts=[];refusing=true;csrf='lauf-8';
  [firstContext,firstTab]=await fresh();
  await open(firstTab);
  file=parts(firstTab);
  await attach(firstTab,'bleibt.txt');
  await file.main.locator('.ch-waiting').waitFor();
  await file.field.fill('Mit Datei, neu geladen');
  await send(firstTab);
  await file.main.getByRole('article').filter({hasText:'Mit Datei, neu geladen'}).getByRole('button',{name:'Erneut senden'}).waitFor();
  await waitFor(()=>appText.includes('Mit Datei, neu geladen'),'the message with a file does not reach the app');
  await firstTab.reload();
  await firstTab.locator('.ch-head').waitFor();
  file=parts(firstTab);
  const again=file.main.getByRole('article').filter({hasText:'Mit Datei, neu geladen'});
  await again.waitFor({timeout:8000}).catch(async()=>{throw Error('after the reload the message is not there: '+(await file.main.innerText()).slice(0,600)+' | app: '+appText.slice(0,300));});
  await again.locator('.ch-file').waitFor({timeout:5000}).catch(()=>{});
  check(await again.locator('.ch-file').count()===1&&/bleibt\.txt/.test(await again.innerText()),'the device still has the file, the message comes back without it');
  check(!/nach dem Neustart/.test(await again.innerText()),'a reload is no restart');
  // The page's next write must still hold the message: typing makes it write the whole text again.
  await file.field.fill('Neues Wort');
  await waitFor(()=>appText.includes('Neues Wort')&&JSON.parse(appText).unsent.length===1&&JSON.parse(appText).unsent[0].text==='Mit Datei, neu geladen','the app lost its copy of the message when the page wrote again: '+appText.slice(0,300));
  await firstContext.close();

  // --- A restart with the same sign-in (the iPhone keeps its `csrf`): what was on its way when the window closed goes out by
  // itself, as after a reload in the browser; a message that had a file does not, and the words of the one behind it wait.
  appText='';messages=[];posts=[];refusing=false;offline=true;csrf='lauf-9';
  [firstContext,firstTab]=await fresh();
  await open(firstTab);
  file=parts(firstTab);
  await file.field.fill('Ohne Datei, gleiche Anmeldung');
  await send(firstTab);
  await waitFor(()=>appText.includes('Ohne Datei, gleiche Anmeldung')&&JSON.parse(appText).unsent.length===1,'the message on its way does not reach the app: '+appText.slice(0,300));
  await attach(firstTab,'weg.txt');
  await file.main.locator('.ch-waiting').waitFor();
  await file.field.fill('Mit Datei, gleiche Anmeldung');
  await send(firstTab);
  await waitFor(()=>JSON.parse(appText||'{"unsent":[]}').unsent.length===2,'both messages do not reach the app: '+appText.slice(0,300));
  const words=JSON.parse(appText).unsent.find(entry=>entry.text==='Ohne Datei, gleiche Anmeldung');
  await firstContext.close();
  check(posts.length===0,'something went while there was no connection');
  offline=false;
  [restartContext,restartTab]=await fresh();
  await open(restartTab);
  file=parts(restartTab);
  await waitFor(()=>posts.length>=1,'the message on its way does not go by itself under the same sign-in');
  await restartTab.waitForTimeout(1000);
  check(posts.length===1&&posts[0].text==='Ohne Datei, gleiche Anmeldung'&&posts[0].key===words?.key&&!posts[0].file,'only the message without a file goes, once, with its key: '+JSON.stringify(posts.map(post=>post.text)));
  await file.main.getByText('Die Datei ist nach dem Neustart nicht mehr da',{exact:false}).waitFor();
  check(!posts.some(post=>post.text.includes('Mit Datei')),'the words of a message that had a file went without it');
  await waitFor(()=>appText&&JSON.parse(appText).unsent.every(entry=>entry.text!=='Ohne Datei, gleiche Anmeldung'),'the sent message stays in the app: '+appText.slice(0,300));
  await restartContext.close();

  // --- The server is away while the window is open. Lumen Desktop keeps the page on screen and lets none of its requests
  // through (`OriginRequests`): it holds what is written and sends it by itself once they pass again, as in a browser.
  appText='';messages=[];posts=[];refusing=false;csrf='lauf-10';
  [firstContext,firstTab]=await fresh();
  // Her computer has its network, only the server is away (a sandbox without any network would say otherwise).
  await firstTab.addInitScript(()=>Object.defineProperty(Navigator.prototype,'onLine',{get:()=>true}));
  await open(firstTab);
  let cut=false;
  await firstTab.route('**/api/**',route=>cut?route.abort('blockedbyclient'):route.fallback());
  file=parts(firstTab);
  cut=true;
  await file.field.fill('Während des Ausfalls');
  await send(firstTab);
  await file.main.getByText('Wartet auf die Verbindung und geht dann von selbst raus.').waitFor();
  await waitFor(()=>appText.includes('Während des Ausfalls'),'what was written during the outage does not reach the app');
  check(posts.length===0&&await file.field.count()===1,'something went, or the chat is gone');
  cut=false;
  // The next try comes a few seconds later.
  for(let turn=0;turn<120&&!posts.length;turn++)await firstTab.waitForTimeout(100);
  await firstTab.waitForTimeout(1000);
  check(posts.length===1&&posts[0].text==='Während des Ausfalls','written during the outage, sent once: '+JSON.stringify(posts.map(post=>post.text)));
  await firstContext.close();

  // A tab of its own whose computer has its network: only the server is what is away.
  const online=async()=>{const [c,t]=await fresh();await t.addInitScript(()=>Object.defineProperty(Navigator.prototype,'onLine',{get:()=>true}));return [c,t];};

  // --- One 503 while sending („gleich noch einmal“, as the server says it, also in the first seconds of an update):
  // the message waits and goes by itself, and what was written after it goes too.
  appText='';messages=[];posts=[];refusing=false;csrf='lauf-11';
  [firstContext,firstTab]=await online();
  await open(firstTab);
  let busy=1;
  await firstTab.route('**/api/chats/'+chatId+'/messages',route=>busy--===1?route.fulfill({status:503,json:{detail:'Der Dienst ist vorübergehend nicht verfügbar.'}}):route.fallback());
  file=parts(firstTab);
  await file.field.fill('Erste');
  await send(firstTab);
  await file.field.fill('Zweite');
  await send(firstTab);
  for(let turn=0;turn<120&&posts.length<2;turn++)await firstTab.waitForTimeout(100);
  check(posts.map(post=>post.text).join()==='Erste,Zweite','after one 503 both go by themselves: '+JSON.stringify(posts.map(post=>post.text)));
  await firstContext.close();

  // --- One 502 on a live stream (the gateway, while the server is updated): the browser closes such a stream for good, so
  // the page opens a new one. The window of Lumen Desktop, the browser, and the stream of who writes.
  csrf='lauf-12';
  for(const [address,stream] of [['/?presentation=desktop&app=chat&chat=','/api/desktop/events/stream'],
      ['/?app=chat&chat=','/api/events/stream'],['/?app=chat&chat=','/api/chats/'+chatId+'/typing']]){
    [firstContext,firstTab]=await online();
    let tries=0;
    await firstTab.route(url=>url.pathname===stream,route=>route.request().method()!=='GET'?route.fallback()
      :++tries===1?route.fulfill({status:502,body:'update'}):route.fulfill({contentType:'text/event-stream',body:'retry: 60000\n\n'}));
    await firstTab.goto(origin+address+chatId);
    await firstTab.locator('.ch-head').waitFor();
    for(let turn=0;turn<100&&tries<2;turn++)await firstTab.waitForTimeout(100);
    check(tries===2,'after one 502 the stream is not opened again, once: '+stream+' '+tries);
    await firstContext.close();
  }

  // --- A recording without the server: the window of Lumen Desktop refuses the microphone while the chat only stands, and
  // in the first moments the recorder's own file does not come. Both say that the connection is missing, not that she
  // should allow something. In a browser a refused microphone says what it said.
  const gone='Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.';
  for(const [address,how,said] of [['/?presentation=desktop&app=chat&chat=','refused',gone],
      ['/?presentation=desktop&app=chat&chat=','no recorder',gone],
      ['/?app=chat&chat=','refused','Das Mikrofon ist nicht verfügbar. Bitte im Browser erlauben.']]){
    [firstContext,firstTab]=await online();
    await firstTab.addInitScript(how=>{
      if(how==='refused')navigator.mediaDevices.getUserMedia=()=>Promise.reject(new DOMException('','NotAllowedError'));
      else{navigator.mediaDevices.getUserMedia=()=>Promise.resolve(new MediaStream());AudioWorklet.prototype.addModule=()=>Promise.reject(new DOMException('','AbortError'));}
    },how);
    await firstTab.goto(origin+address+chatId);
    await firstTab.locator('.ch-head').waitFor();
    await firstTab.getByRole('button',{name:'Sprachnachricht aufnehmen',exact:true}).click();
    await firstTab.getByText(said,{exact:true}).first().waitFor({timeout:5000}).catch(()=>failed.push(how+' at '+address+' does not say: '+said));
    await firstContext.close();
  }

  // --- An app that cannot read what it kept says so: the page keeps nothing there and asks as before.
  appText='gespeichert, nicht lesbar';readFails=true;csrf='lauf-7';
  [firstContext,firstTab]=await fresh();
  await open(firstTab);
  file=parts(firstTab);
  await file.field.fill('Wörter');
  await firstTab.waitForTimeout(700);
  check(appText==='gespeichert, nicht lesbar','a text that could not be read was written over');
  check(await asks(firstTab),'an app that keeps nothing: closing asks');
  await firstContext.close();
  readFails=false;

  // --- A window of an older Lumen Desktop has no store: the page keeps asking, as before.
  const older=await page.context().browser().newContext({viewport:{width:1440,height:1000},hasTouch:!!process.env.TOUCH});
  const plain=await older.newPage();
  await prepare(plain,false);
  await open(plain);
  await parts(plain).field.fill('Nur Worte');
  check(await asks(plain),'without the app\'s store, words alone make closing ask');
  check(await plain.evaluate(()=>window.lumenKept===undefined),'no store here');
  await older.close();
  if(errors.length)failed.push('page errors: '+errors.join(' | '));
  if(failed.length)throw Error(failed.join('\n'));
  return {takes};
}
