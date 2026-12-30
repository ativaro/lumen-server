async page => {
  // „Worauf Lumen wartet“ on the start page: the wakes Lumen set for itself and the mail that waits for a reply.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],deletes=[];
  // Collected, so that one run names every one of them.
  const miss=[],check=(value,message)=>{if(!value)miss.push(message)};
  const id=(kind,n)=>kind+'0000000-0000-4000-8000-'+String(n).padStart(12,'0');
  const wake=(n,fields)=>({id:id(6,n),name:'Wecken',prompt:'',kind:'assistant',trigger:'interval',interval_minutes:1440,cron:'0 9 * * *',timezone:'Europe/Zurich',source_ids:[],service_refs:[],enabled:true,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_entry_id:null,origin:'lumen',wake_conversation:id(7,n),once:true,until:null,...fields});
  await page.clock.setFixedTime(new Date('2027-01-01T12:00:00Z'));
  const offer=wake(1,{name:'Angebot Muster AG',prompt:'Sieh nach, ob das Angebot da ist.',next_run:'2027-01-08T08:00:00+00:00'});
  // An older wake is named by the first line of its text.
  const older=wake(2,{name:'Prüfe die Pakete.',prompt:'Prüfe die Pakete.\nMelde nur, was fehlt.',next_run:'2026-12-29T08:00:53+00:00'});
  const stopped=wake(3,{name:'Wocheninfo',prompt:'Fasse die offenen Aufgaben zusammen.',enabled:false,trigger:'schedule',once:false,wake_conversation:null,project_error:'Zwölfmal hintereinander nichts gemeldet und nichts geändert. Lumen hat dieses Wecken angehalten; du kannst es weiterlaufen lassen.'});
  const chat=wake(4,{name:'Antwort von Ben',prompt:'Sieh nach, was Ben geschrieben hat.',trigger:'chat.message',chat_id:id(8,1),once:false});
  const own=wake(5,{name:'Mein Wochenblick',prompt:'Fasse die Woche zusammen.',origin:'person',wake_conversation:null});
  const mail=(n,fields)=>({reference_id:id(9,n),account_id:id(1,1),subject:'',sender:'qa@example.test',followup_at:null,wait_for_reply:true,...fields});
  const certificate=mail(1,{subject:'Bescheinigung für das Amt'}),bill=mail(2,{subject:'Rückfrage zur Abrechnung',followup_at:'2027-01-05T08:00:00+00:00'});
  let wakes=[own,offer,older,stopped,chat],mails=[certificate,bill],fail={},stream=': fixture\n\n',asked=[],held=null;
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method(),send=json=>route.fulfill({json});
    asked.push(path);
    if(held&&(path==='/api/routines'||path==='/api/inbox/organized'))await held;
    if(method==='DELETE'&&path.startsWith('/api/routines/')){
      if(fail.end)return route.fulfill({status:fail.end,json:{detail:'Temporär nicht erreichbar'}});deletes.push(path.split('/').pop());wakes=wakes.filter(row=>row.id!==path.split('/').pop());return send({ok:true});}
    assert(method==='GET','Only „Beenden“ writes: '+method+' '+path);
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/routines')return fail.wakes?route.fulfill({status:fail.wakes,json:{detail:'Temporär nicht erreichbar'}}):send(wakes);
    if(path==='/api/inbox/organized'){
      assert(url.searchParams.get('view')==='waiting','The waiting mail is asked for');
      return fail.mails?route.fulfill({status:fail.mails,json:{detail:'Kein Zugriff'}}):send({items:mails,next:null});
    }
    if(path==='/api/chats')return send({chats:[{id:id(8,1),kind:'group',name:'Buchhaltung',members:[]}],names:{}});
    if(path.endsWith('/sources'))return send({items:[],unavailable:0});
    // What the conversation a row leads to reads as lists.
    if(path==='/api/acts'||/\/(history|proposals|tool-approvals)$/.test(path))return send([]);
    if(path.startsWith('/api/conversations/'))return send({id:id(2,1),kind:'assistant',state:'completed',prompt:'Warte auf das Angebot.',result:'Mache ich.',title:'Angebot',created:new Date().toISOString(),conversation_id:path.split('/').pop(),can_write:true});
    if(path===`/api/inbox/messages/${bill.reference_id}/reference`)return send({...bill,folder:'INBOX',uid:2,validity:'1',reference_revision:1,favorite:false,snoozed_until:null});
    if(path==='/api/inbox/accounts')return send([]);
    if(path==='/api/notifications/feed')return send({items:[],next:null});
    if(path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:stream});
    if(['/api/tasks','/api/services','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  const main=page.locator('#main-content'),card=main.locator('.today-waiting'),rows=card.locator('li');
  const names=()=>card.locator('li strong').allInnerTexts(),line=title=>rows.filter({hasText:title}).locator('small').innerText();
  const home=async()=>{asked=[];await page.goto(origin+'/?app=home');await main.locator('.today-presence').waitFor();};
  const open=title=>card.getByRole('button',{name:new RegExp('^'+title)});
  const all=['Angebot Muster AG','Prüfe die Pakete.','Wocheninfo','Antwort von Ben','Rückfrage zur Abrechnung','Bescheinigung für das Amt'];
  await page.setViewportSize({width:1440,height:1000});
  await home();await card.waitFor();
  await card.getByRole('heading',{level:2,name:'Worauf Lumen wartet',exact:true}).waitFor();

  // The beginning of a long list and the way to all of it. Only what Lumen set itself, the dated mail first.
  await rows.nth(4).waitFor();
  assert((await names()).join('|')===all.slice(0,5).join('|'),'The first five: '+await names());
  await card.getByRole('button',{name:'Alle 6 anzeigen',exact:true}).click();
  assert((await names()).join('|')===all.join('|'),'All of them: '+await names());

  // In words, what each waits for.
  const past=await line('Prüfe die Pakete.');
  assert(past.includes('Geplant für')&&!past.includes('meldet sich wieder'), 'Past wake: '+past);
  assert(!/\d+:\d{2}:\d{2}/.test(await card.innerText()),'Dates without seconds');
  assert((await line('Angebot Muster AG')).startsWith('Lumen meldet sich wieder am '),'Date: '+await line('Angebot Muster AG'));
  assert(await line('Wocheninfo')==='Angehalten','Stopped: '+await line('Wocheninfo'));
  await card.getByText('Lumen meldet sich wieder bei einer Nachricht in „Buchhaltung“',{exact:true}).waitFor();
  // Her note, not a state: with the notices of Inbox off, no reply takes the mark away.
  check(/^Vermerkt: wartet auf eine Antwort · Nachfassen am .*2027/.test(await line('Rückfrage zur Abrechnung')),'Mail with a date: '+await line('Rückfrage zur Abrechnung'));
  check(await line('Bescheinigung für das Amt')==='Vermerkt: wartet auf eine Antwort','Mail without a date: '+await line('Bescheinigung für das Amt'));
  assert(!/wecke/i.test(await card.innerText()),'Says what is waited for, not how: '+await card.innerText());
  assert(await card.locator('button button').count()===0,'No button inside a button');
  assert(await rows.filter({hasText:'Wocheninfo'}).getByRole('button').count()===1,'Without a conversation only „Beenden“');
  // Below the conversations: the card comes late and must not move what she is about to press.
  check(await main.evaluate(root=>{const at=s=>root.querySelector(s),after=(a,b)=>!!(at(a).compareDocumentPosition(at(b))&Node.DOCUMENT_POSITION_FOLLOWING);return after('.today-conversations','.today-waiting')&&after('.today-waiting','.dashboard-overview');}),'Place on the page');
  await card.getByRole('button',{name:'Weniger',exact:true}).click();
  assert(await rows.count()===5,'Back to the beginning');

  // A row opens its conversation, and asks first where something is written and not sent.
  const draft=main.locator('.today-conversations textarea');
  await draft.fill('Noch nicht gesendet');
  let question='';page.once('dialog',dialog=>{question=dialog.message();void dialog.dismiss();});
  await open('Angebot Muster AG').click();
  for(let waited=0;!question&&waited<10000;waited+=50)await page.waitForTimeout(50);
  assert(question==='Ungespeicherte Änderungen verwerfen?','Asks before leaving: '+question);
  assert(new URL(page.url()).searchParams.get('app')==='home'&&await draft.inputValue()==='Noch nicht gesendet','Stays with the draft');
  await draft.fill('');
  await open('Angebot Muster AG').click();
  await page.waitForURL(/app=conversations/);
  assert(asked.includes('/api/conversations/'+offer.wake_conversation),'Its conversation: '+asked.join(' '));

  // A mail row opens the mail.
  await home();await open('Rückfrage zur Abrechnung').click();
  await page.waitForURL(url=>url.searchParams.get('app')==='inbox'&&url.searchParams.get('mail')===bill.reference_id);
  for(let waited=0;!asked.includes(`/api/inbox/messages/${bill.reference_id}/reference`)&&waited<10000;waited+=50)await page.waitForTimeout(50);
  assert(asked.includes(`/api/inbox/messages/${bill.reference_id}/reference`),'The inbox opens that mail');

  // „Beenden“ ends that one, by a name that says which.
  await home();await card.getByRole('button',{name:'Beenden: Angebot Muster AG',exact:true}).click();
  await rows.filter({hasText:'Angebot Muster AG'}).waitFor({state:'detached'});
  assert(deletes.length===1&&deletes[0]===offer.id,'Exactly this one: '+deletes);
  assert((await names()).join('|')===all.slice(1).join('|'),'The others stay: '+await names());

  // It follows what happens while the page is open.
  stream='retry: 200\ndata: {"kind":"task.completed"}\n\n';wakes=[own,older];
  await rows.filter({hasText:'Wocheninfo'}).waitFor({state:'detached',timeout:20000});
  stream=': fixture\n\n';

  // A read that fails hides its own part only, and says nothing.
  wakes=[own,offer];
  for(const status of [403,503]){
    fail={wakes:status};await home();await card.waitFor();
    await rows.nth(1).waitFor();
    assert((await names()).join('|')==='Rückfrage zur Abrechnung|Bescheinigung für das Amt','Mail only: '+await names());
    fail={mails:status};await home();await card.waitFor();
    assert((await names()).join('|')==='Angebot Muster AG','Without the inbox: '+await names());
    assert(await main.getByRole('alert').count()===0,'No error on the start page');
  }
  fail={wakes:503,mails:403};await home();await page.waitForLoadState('networkidle');
  assert(await card.count()===0,'Nothing to show');

  const gap={...own,name:'Rechnungen',check_claim:'Alle Rechnungen sind erfasst.',check_last:{open:'R17'},check_command:'echo R17'};
  fail={};wakes=[gap];await home();await card.waitFor();
  await rows.nth(1).waitFor();
  check((await card.innerText()).includes('R17')&&!await rows.filter({hasText:'R17'}).getByRole('button',{name:/Beenden/}).count(),'Only report what is missing');
  check((await card.innerText()).includes('Soll gelten: Alle Rechnungen sind erfasst. · es fehlt: R17'),'The sentence is the goal: '+await card.innerText());
  wakes=[{...gap,check_last:{open:'R17',partial:'Die Ausgabe ist unvollständig.'}}];await home();await rows.filter({hasText:'(Die Ausgabe ist unvollständig.)'}).waitFor();
  wakes=[{...offer,ended:'2026-12-27T08:31:00Z',check_last:{open:'R18'},check_claim:gap.check_claim}];
  await home();await rows.filter({hasText:'R18'}).waitFor();
  check(!await rows.filter({hasText:'R18'}).getByRole('button',{name:/Beenden/}).count(),'No end action on an ended wake');
  wakes=[gap];gap.check_last={outcome:'nothing'};await home();await rows.nth(1).waitFor();
  check(!(await card.innerText()).includes('R17'),'A closed gap disappears');

  // It arrives after the page stands, and the field she types in stays where it is.
  fail={};wakes=[offer,older];let release;held=new Promise(resolve=>release=resolve);
  await home();const field=main.locator('.today-conversations textarea');await field.waitFor();await page.waitForTimeout(1500);
  const before=(await field.boundingBox()).y;release();held=null;await card.waitFor();
  const moved=(await field.boundingBox()).y-before;check(moved===0,'The field moved by '+moved);

  // A wake that ends before its next start waits for nothing. The one that only carries a quiet time is such a wake,
  // and „Beenden“ on it would lift the quiet time. Its two instants are the same one, written two ways.
  const carrier=wake(6,{name:'Ruhe für die Prüfung',next_run:'2027-01-05T13:00:00+00:00',until:'2027-01-05T14:00:00+01:00'});
  const bounded=wake(7,{name:'Bis Monatsende',next_run:'2027-01-06T08:00:00+00:00',until:'2027-01-31T08:00:00+00:00'});
  // An outside event without a key never comes, and a chat she left is not heard from any more.
  const sensor=wake(8,{name:'Türsensor',trigger:'external',once:false});
  const keyed=wake(9,{name:'Lieferdienst',trigger:'external',once:false,event_key:true});
  const left=wake(10,{name:'Antwort von Cleo',trigger:'chat.message',chat_id:id(8,2),once:false,project_error:'Chat nicht mehr erreichbar'});
  wakes=[carrier,bounded,sensor,keyed,left];mails=[];await home();await rows.nth(3).waitFor();
  check((await names()).join('|')==='Bis Monatsende|Türsensor|Lieferdienst|Antwort von Cleo','A quiet time is no waiting: '+await names());
  const said=async title=>(await rows.filter({hasText:title}).locator('small').allInnerTexts()).join('|');
  check((await said('Türsensor')).includes('Noch kein Schlüssel: ohne ihn kommt kein Ereignis an.'),'Without a key: '+await said('Türsensor'));
  check(!(await said('Lieferdienst')).includes('Schlüssel'),'With a key: '+await said('Lieferdienst'));
  check((await said('Antwort von Cleo')).includes('Chat nicht mehr erreichbar'),'Chat left: '+await said('Antwort von Cleo'));

  // „Beenden“ fails: the card says so at that row, where she is looking, far down the list on a phone.
  await page.setViewportSize({width:390,height:844});
  fail={end:503};wakes=[offer,older,stopped,chat];mails=[certificate,bill];await home();
  const ben=card.getByRole('button',{name:'Beenden: Antwort von Ben',exact:true}),benRow=rows.filter({hasText:'Antwort von Ben'});
  // Her button stands at the lower edge of the screen: the message below the row has to be brought into sight.
  await ben.evaluate(el=>el.scrollIntoView({block:'end'}));await ben.click();await page.getByRole('alert').first().waitFor();
  const alert=benRow.getByRole('alert');
  check(await alert.count()===1&&await alert.innerText()==='Temporär nicht erreichbar','Said at the row: '+await page.getByRole('alert').allInnerTexts());
  check(await alert.count()===1&&await alert.evaluate(el=>{const box=el.getBoundingClientRect();return box.top>=0&&box.bottom<innerHeight+1&&document.elementFromPoint(box.x+box.width/2,box.bottom-2)===el;}),'And in sight: '+await alert.evaluate(el=>{const box=el.getBoundingClientRect(),over=document.elementFromPoint(box.x+box.width/2,box.bottom-2);return [box.top,box.bottom,innerHeight,over?.tagName,over?.className].join(' ');}));
  check(await benRow.count()===1,'The row stays');
  await card.screenshot({path:'output/playwright/today-waiting-failed-390-card.png',animations:'disabled'});
  // Tried again by keyboard: the focus does not fall to the page, and not onto the next „Beenden“ either.
  fail={};await ben.press('Enter');await benRow.waitFor({state:'detached'});await page.waitForTimeout(300);
  check(await card.getByRole('alert').count()===0,'The message goes with the next try');
  const focused=await page.evaluate(()=>document.activeElement.tagName+' '+document.activeElement.textContent.slice(0,40));
  check(focused==='H2 Worauf Lumen wartet','Focus: '+focused);
  // A slow answer does not pull her out of the field she went on to.
  wakes=[offer,older];mails=[];await home();await card.waitFor();held=new Promise(resolve=>release=resolve);
  await card.getByRole('button',{name:'Beenden: Angebot Muster AG',exact:true}).click();await field.focus();release();held=null;
  await rows.filter({hasText:'Angebot Muster AG'}).waitFor({state:'detached'});await page.waitForTimeout(300);
  check(await field.evaluate(el=>document.activeElement===el),'Stays in the field: '+await page.evaluate(()=>document.activeElement.tagName));

  // Nothing waits: no section. Her own routines are not Lumen waiting.
  fail={};wakes=[own];mails=[];await home();await page.waitForLoadState('networkidle');
  assert(asked.includes('/api/routines')&&asked.includes('/api/inbox/organized')&&await card.count()===0,'No section without anything');

  // Pictures: four themes, computer and phone; long words stay inside.
  wakes=[own,offer,sensor,left,chat];mails=[certificate,bill];
  for(const theme of ['glass','graphite','atelier','midnight'])for(const [width,height] of [[1440,1000],[390,844]]){
    await page.setViewportSize({width,height});await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
    await home();await card.getByText('Lumen meldet sich wieder bei einer Nachricht in „Buchhaltung“',{exact:true}).waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+theme+width);
    await page.screenshot({path:`output/playwright/today-waiting-${theme}-${width}.png`,fullPage:true,animations:'disabled'});
    await card.screenshot({path:`output/playwright/today-waiting-${theme}-${width}-card.png`,animations:'disabled'});
  }
  wakes=[own,wake(6,{name:'',prompt:'Sieh nach, ob '+'Sammelbestellungsnachweis'.repeat(20)+' da ist.',next_run:offer.next_run})];
  mails=[mail(3,{subject:'Aktenzeichen-'+'0123456789'.repeat(30)}),mail(4,{subject:''})];
  await home();await card.getByText('Ohne Betreff',{exact:true}).waitFor();await rows.nth(2).waitFor();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Long words stay inside');
  assert((await card.locator('li').first().boundingBox()).height<200,'A long first line does not fill the page');
  await card.screenshot({path:'output/playwright/today-waiting-long-390.png',animations:'disabled'});
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  assert(!miss.length,miss.join(' | '));
  return {passed:true};
}
