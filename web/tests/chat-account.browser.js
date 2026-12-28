async page => {
  // Chat messages the server did not take (without a connection they wait and go by themselves, see
  // chat-outbox.test.ts). What waits behind one can be discarded, one really on its way cannot. After a change
  // of account in the same tab (the session ended on the server) they hold back nothing of the second person, who
  // does not see them, and still wait for the first one who comes back. "Abmelden" asks first and then takes them away.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],posts=[];
  const person=(id,name)=>({id:'40000000-0000-4000-8000-00000000000'+id,name,email:name.toLowerCase()+'@test.invalid',csrf:'synthetic-'+id,admin:false});
  const anna=person(1,'Anna'),bert=person(2,'Bert');
  const chat='60000000-0000-4000-8000-000000000001',names={[anna.id]:'Anna',[bert.id]:'Bert'};
  const members=[anna,bert].map(row=>({id:row.id,since:0,read:0,delivered:0}));
  const head={id:chat,kind:'group',name:'Küche',icon:'house',muted:false,members};
  let user=anna,refusing=true,release=null;
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/status')return send({ready:true});
    if(path==='/api/auth/logout'){user=null;return send({ok:true});}
    if(path==='/api/auth/login'){user=request.postDataJSON().email===anna.email?anna:bert;return send({ok:true});}
    if(!user)return route.fulfill({status:401,json:{detail:'Bitte anmelden.'}});
    if(path==='/api/me')return send({user,can_create:true});
    if(path==='/api/chats'&&method==='GET')return send({chats:[{...head,unread:0,last:null}],names});
    if(path==='/api/chats/'+chat&&method==='GET')return send({...head,admin:false,messages:[],reactions:[],links:[],names});
    if(path==='/api/chats/'+chat+'/messages'){
      if(refusing&&user===anna)return route.fulfill({status:500,json:{detail:'Gerade nicht möglich.'}});
      const text=request.postDataJSON().text;
      if(text==='Unterwegs')await new Promise(resolve=>release=resolve);
      posts.push([user.name,text]);return send({seq:posts.length});
    }
    if(path==='/api/meetings')return send({on:false,meetings:[]});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/acts')return send([]);
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=chat');
  const main=page.locator('#main-content'),field=main.getByRole('textbox',{name:'Nachricht',exact:true});
  // The button sends with a mouse and with a finger alike; Enter only sends with a keyboard (on a touch screen it breaks the line).
  const write=async text=>{await field.fill(text);await main.getByRole('button',{name:'Senden',exact:true}).click();};
  const open=()=>main.getByRole('button',{name:/Küche/}).first().click();
  const signIn=async next=>{
    await page.getByLabel('E-Mail').fill(next.email);
    // Made up: the sign-in of this page test answers any.
    await page.getByLabel('Passwort',{exact:true}).fill('synthetic-test-phrase');
    await page.locator('.auth-form button.primary.wide').click();
    await open();
  };
  const change=async next=>{user=null;await signIn(next);};
  const signOut=async answer=>{
    let asked='';
    page.once('dialog',dialog=>{asked=dialog.message();void(answer?dialog.accept():dialog.dismiss());});
    await page.locator('.account-menu > summary').click();
    await page.getByRole('button',{name:'Abmelden',exact:true}).click();
    await page.waitForTimeout(500);
    return asked;
  };
  const bubble=text=>main.getByRole('article').filter({hasText:text});
  const discard=text=>bubble(text).getByRole('button',{name:'Verwerfen'});
  const select=name=>main.locator('.ch-composer input[type=file]').setInputFiles({name,mimeType:'text/plain',buffer:Buffer.from(name)});
  const drafts=main.locator('.ch-waiting');
  await open();
  await write('Von Anna');
  await main.getByRole('button',{name:'Erneut senden'}).waitFor();
  // Two more wait behind it with their clock: each can be discarded, neither sent ahead.
  await write('Danach');
  await write('Doch nicht');
  for(const text of ['Danach','Doch nicht']){
    await discard(text).waitFor();
    assert(await bubble(text).getByRole('img',{name:'unterwegs'}).count()===1,'The waiting message shows the clock: '+text);
    assert(await bubble(text).getByRole('button',{name:'Erneut senden'}).count()===0,'Only what failed is sent again: '+text);
  }
  await page.lumenShot?.('wartend');
  await discard('Doch nicht').click();
  await bubble('Doch nicht').waitFor({state:'detached'});
  assert(await bubble('Danach').count()===1&&!posts.length,'Discarding a waiting message sends nothing: '+JSON.stringify(posts));

  await select('Anna.txt');await drafts.waitFor();
  await change(bert);
  await main.getByRole('button',{name:'Sprachnachricht aufnehmen'}).and(page.locator(':enabled')).waitFor();
  assert(!await drafts.count(),'The same chat in the second account has no draft');
  await write('Von Bert');
  await page.waitForTimeout(1000);
  assert(JSON.stringify(posts)===JSON.stringify([['Bert','Von Bert']]),'Bert is held back or sent more than his own: '+JSON.stringify(posts));
  assert(!(await main.innerText()).includes('Von Anna'),'Bert sees what Anna wrote');
  assert(await main.getByRole('button',{name:'Erneut senden'}).count()===0,'Bert is offered to send what is not his');

  // His leaving this same group must not throw away her queue. The fixture lets him back in.
  await main.locator('.ch-who').click();
  await main.getByRole('button',{name:'Gruppe verlassen'}).click();
  await page.getByRole('button',{name:'Verlassen',exact:true}).click();
  await field.waitFor({state:'detached'});
  const kept=await page.evaluate(async id=>(await import('/src/chat.tsx')).unsentCount(id),anna.id);
  assert(kept===2,'Leaving another account’s chat discarded her outbox: '+kept);
  await open();
  refusing=false;
  await select('Bert.txt');await drafts.waitFor();
  await change(anna);
  await drafts.getByText('Anna.txt').waitFor();
  assert(await drafts.count()===1,'Only the first account’s draft returns');
  await drafts.getByRole('button',{name:'Anhang entfernen'}).click();
  await main.getByRole('button',{name:'Erneut senden'}).click();
  await page.waitForTimeout(1000);
  assert(JSON.stringify(posts.slice(1))===JSON.stringify([['Anna','Von Anna'],['Anna','Danach']]),'Anna’s waiting messages in order, the discarded one never: '+JSON.stringify(posts));

  await write('Unterwegs');
  await bubble('Unterwegs').getByRole('img',{name:'unterwegs'}).waitFor();
  assert(await discard('Unterwegs').count()===0,'A message really on its way offers no discard');
  release();
  await page.waitForTimeout(500);

  refusing=true;
  await write('Bleibt nicht');
  await main.getByRole('button',{name:'Erneut senden'}).waitFor();
  await field.fill('Nur ein Entwurf');await select('Löschen.txt');await drafts.waitFor();
  assert((await signOut(false)).includes('wartet noch etwas'),'Signing out with something waiting does not ask');
  assert(await bubble('Bleibt nicht').count()===1&&await field.inputValue()==='Nur ein Entwurf','Saying no loses something');
  if(await page.locator('.account-menu[open]').count())await page.locator('.account-menu > summary').click();
  await signOut(true);
  await signIn(anna);
  await page.waitForTimeout(1000);
  assert(await bubble('Bleibt nicht').count()===0&&await field.inputValue()===''&&!posts.some(([,text])=>text==='Bleibt nicht'),'Something of the signed out account is still here');
  assert(!await drafts.count(),'Signing out clears the picked file');
  await change(bert);await drafts.getByText('Bert.txt').waitFor();
  assert(await drafts.count()===1,'Signing out leaves the other account’s draft alone');
  assert(!errors.length,'Page errors: '+errors.join('; '));
  return {passed:true,waitingDiscardable:true,inFlightNotDiscardable:true,secondAccountNotHeld:true,nothingShownAcrossAccounts:true,firstAccountStillSends:true,signingOutAsksAndTakesAway:true};
}
