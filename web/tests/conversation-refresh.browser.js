async (page, screenshot = async () => {}) => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  const origin = new URL(page.url()).origin;
  assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(origin), 'Loopback fixture required');
  page.setDefaultTimeout(10000);
  const errors = [], calls = [], actor = '10000000-0000-4000-8000-000000000001';
  const rows = Array.from({length:7}, (_, index) => ({
    id:'20000000-0000-4000-8000-'+String(index+1).padStart(12,'0'),
    conversation_id:'20000000-0000-4000-8000-'+String(index+1).padStart(12,'0'),
    kind:'assistant', title:'Gespräch '+(index+1), conversation_title:'Gespräch '+(index+1),
    prompt:'Meine Frage '+(index+1), result:'Bisherige Antwort '+(index+1),
    state:'running', revision:1, actor_id:actor, can_write:true, created:'2026-11-04T10:00:00Z', error:null,
  }));
  let healthBlocked = true, releaseHealth, profileStatus = 200, holdTask = false, releaseTask;
  const healthGate = new Promise(resolve => { releaseHealth = resolve; });
  const profile = {user:{id:actor,name:'Prüfung',email:'fixture@test.invalid',csrf:'fixture',admin:true},can_create:true};
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language','de');
    if(!localStorage.getItem('lumen-appearance')) localStorage.setItem('lumen-appearance','graphite');
    window.__refreshStreams = [];
    window.EventSource = class extends EventTarget {
      constructor(url) { super(); this.url=url; this.closed=false; window.__refreshStreams.push(this); }
      close() { this.closed=true; }
      emit(name, data={}) {
        if (this.closed) return;
        const event=new MessageEvent(name,{data:JSON.stringify(data)});
        if (name==='message') this.onmessage?.(event);
        else if (name==='open') this.onopen?.(event);
        else this.dispatchEvent(event);
      }
    };
  });
  await page.route('**/api/**', async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    calls.push(path+url.search);
    assert(request.method()==='GET','Refresh fixture must never write');
    let data=[];
    if(path==='/api/me') return route.fulfill({status:profileStatus,json:profileStatus===200?profile:{detail:'Sitzung beendet.'}});
    if(path==='/api/health') { if(healthBlocked) await healthGate; data={worker:true}; }
    if(path==='/api/sync-preferences') data={enabled:false};
    if(path==='/api/persona') data={presets:[],profile:{}};
    if(path==='/api/notifications') data={items:[],unread:0,next:null};
    if(path==='/api/conversations') {
      const start=url.searchParams.has('before')?5:0;
      data={items:rows.slice(start,start+5),next:start===0?rows[4].id:null};
    }
    if(path.startsWith('/api/conversations/')) data=rows.find(row=>row.conversation_id===path.split('/').pop());
    const selected=rows.find(row=>path==='/api/tasks/'+row.id);
    if(selected) {
      const snapshot={...selected};
      if(holdTask) { holdTask=false; await new Promise(resolve=>{releaseTask=resolve;}); }
      data=snapshot;
    }
    if(path.endsWith('/sources')) data={items:[],unavailable:0};
    return route.fulfill({json:data});
  });
  const emit = (name,data) => page.evaluate(({name,data})=>window.__refreshStreams.at(-1).emit(name,data),{name,data});
  try {
    await page.goto(origin+'/?app=conversations&task='+rows[0].id);
    await page.getByText(rows[0].result,{exact:true}).waitFor();
    await page.waitForFunction(()=>window.__refreshStreams.length>0);
    assert(calls.includes('/api/health'),'Status delay fixture did not start');
    const input=page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true});
    await input.fill('Mein ungesendeter Entwurf bleibt erhalten.');
    rows[0].result='Neue Antwort trotz verzögertem Serverstatus';
    const started=Date.now();
    await emit('message',{kind:'task.changed',payload:{id:rows[0].id}});
    let responseWhileHealthPending=false;
    try {
      await page.getByText(rows[0].result,{exact:true}).waitFor({timeout:1000});
      responseWhileHealthPending=true;
    } catch {}
    const responseMs=Date.now()-started;
    healthBlocked=false; releaseHealth();
    assert(responseWhileHealthPending,'Answer waited for unrelated /health (no visible response within '+responseMs+'ms)');
    assert(await input.inputValue()==='Mein ungesendeter Entwurf bleibt erhalten.','Response refresh lost the draft');
    rows[0].result='Neue Antwort nach Wiederverbindung';
    await emit('open',{});
    await page.getByText(rows[0].result,{exact:true}).waitFor({timeout:1000});

    // A terminal event must leave the pretyped follow-up ready, including failure and Stop.
    const sendReady = {};
    const runningRow = {...rows[0]};
    for (const state of ["failed", "cancelled", "completed"]) {
      const text = "Endzustand " + state;
      Object.assign(rows[0], {state, result:text, revision:rows[0].revision + 1});
      await emit("message",{kind:"task.changed",payload:{id:rows[0].id}});
      await page.locator(".conversation-message--assistant").getByText(text,{exact:true}).waitFor();
      const elapsed = await page.evaluate(async () => {
        const start = performance.now();
        while (performance.now() - start < 1000) {
          if (!document.querySelector(".composer-stop") &&
              document.querySelector('.composer button.send[type="submit"]:enabled')) return performance.now() - start;
          await new Promise(requestAnimationFrame);
        }
        throw Error("Follow-up remained disabled");
      });
      assert(await input.inputValue()==="Mein ungesendeter Entwurf bleibt erhalten.","Terminal event erased draft");
      sendReady[state] = elapsed;
      assert(elapsed < 100, "Not ready within 100 ms: " + state);
      Object.assign(rows[0], runningRow, {revision:rows[0].revision + 1});
      await emit("message",{kind:"task.changed",payload:{id:rows[0].id}});
      await page.getByText(runningRow.result,{exact:true}).waitFor();
    }
    const recent=page.getByRole('region',{name:'Letzte Gespräche'});
    await recent.getByRole('button',{name:'Mehr laden',exact:true}).click();
    await recent.getByRole('button',{name:/Gespräch 7/}).waitFor();
    assert(await recent.locator('.list-row').count()===7,'Polling discarded older conversations');
    rows[6].title=rows[6].conversation_title='Älteres Gespräch aktualisiert';
    await recent.getByRole('button',{name:/Älteres Gespräch aktualisiert/}).waitFor();
    rows.splice(6,1);
    await page.waitForFunction(()=>document.querySelectorAll('.recent-conversations .list-row').length===6);
    Object.assign(rows[3],{can_delete:true,title:'Vergleiche bitte die drei Angebote für das neue Dach und sag mir, welches davon am besten passt und warum'});

    for(const theme of ['glass','graphite','atelier','midnight']) {
      await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await page.reload();
      await page.getByText(rows[0].result,{exact:true}).waitFor();
      assert(await page.evaluate(()=>document.documentElement.dataset.theme)===theme,'Theme was not restored on startup');
      await page.setViewportSize({width:1440,height:1000});
      await page.evaluate(()=>document.fonts.ready);
      assert(await page.evaluate(()=>[...document.fonts].some(font=>font.family.replaceAll('"','')==='DM Sans'&&font.weight==='400'&&font.status==='loaded')),'Production font did not load');
      await page.screenshot({path:'output/playwright/conversation-refresh-'+theme+'.png',fullPage:true});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Wide conversation overflows '+theme);
    }
    // Beside the conversation the list is narrow: a long title keeps two lines and its width, the delete button is an icon.
    await page.setViewportSize({width:921,height:800});
    const title=await recent.locator('.list-row strong').nth(3).boundingBox();
    await screenshot('list');
    assert(title.width>=100&&title.height<=40,'Title in the narrow list: '+Math.round(title.width)+' x '+Math.round(title.height));
    assert(await recent.getByRole('button',{name:'Gespräch löschen: '+rows[3].title,exact:true}).isVisible(),'Delete button is missing');
    await page.setViewportSize({width:320,height:640});
    assert(await input.isVisible(),'Narrow conversation hides composer');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Narrow conversation overflows');
    await page.screenshot({path:'output/playwright/conversation-refresh-narrow.png',fullPage:true});

    // Returning to A must not accept a snapshot from its previous selection.
    await page.setViewportSize({width:1440,height:1000});
    holdTask=true; releaseTask=undefined;
    await emit('message',{kind:'task.changed',payload:{id:rows[0].id}});
    for(let index=0;index<30&&!releaseTask;index++) await page.waitForTimeout(20);
    assert(releaseTask,'Selection-race task fixture did not start');
    await recent.getByRole('button',{name:/Gespräch 2/}).click();
    await page.getByRole('heading',{name:'Gespräch 2',exact:true}).waitFor();
    rows[0].result='Aktuelle Antwort nach erneutem Öffnen';
    await recent.getByRole('button',{name:/Gespräch 1/}).click();
    await page.getByText(rows[0].result,{exact:true}).waitFor();
    releaseTask(); await page.waitForTimeout(300);
    assert(await page.getByText(rows[0].result,{exact:true}).isVisible(),'Old selection snapshot replaced a reopened conversation');

    // An old successful task response cannot repopulate the view after revocation.
    holdTask=true; releaseTask=undefined;
    await emit('message',{kind:'task.changed',payload:{id:rows[0].id}});
    for(let index=0;index<30&&!releaseTask;index++) await page.waitForTimeout(20);
    assert(releaseTask,'Delayed task fixture did not start');
    await emit('revoked',{});
    await page.waitForFunction(()=>!document.querySelector('.conversation-page-host'));
    releaseTask(); await page.waitForTimeout(300);
    assert(await page.getByText(rows[0].result,{exact:true}).count()===0,'Late task response resurrected revoked content');
    assert(await page.evaluate(()=>window.__refreshStreams.at(-1).closed),'Revoked stream stayed open');

    // Profile expiry must be handled even when a sibling status read never finishes.
    await page.reload();
    await page.getByText(rows[0].result,{exact:true}).waitFor();
    await page.locator('.statusbar').getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
    const pendingStatus=new Promise(resolve=>{releaseHealth=resolve;});
    await page.route('**/api/health',async route=>{await pendingStatus;return route.fulfill({json:{worker:true}});});
    const expired=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/me'&&response.status()===401);
    profileStatus=401;
    // The page has just read its profile and does not read it again by itself a moment later: coming back to the tab does.
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
    await expired;
    await page.waitForFunction(()=>!document.querySelector('.conversation-page-host'));
    await page.waitForFunction(()=>window.__refreshStreams.length>0&&window.__refreshStreams.at(-1).closed);
    releaseHealth();
    await page.waitForTimeout(300);
    assert(await page.getByText(rows[0].result,{exact:true}).count()===0,'Late health response resurrected expired session');

    // A fast health failure must not swallow a later profile revocation.
    profileStatus=200;
    await page.unroute('**/api/health');
    await page.reload();
    await page.getByText(rows[0].result,{exact:true}).waitFor();
    await page.locator('.statusbar').getByText('Verbunden mit deinem Server',{exact:true}).waitFor();
    await page.route('**/api/health',route=>route.fulfill({status:503,json:{detail:'Synthetic health failure'}}));
    await page.route('**/api/me',async route=>{await new Promise(resolve=>setTimeout(resolve,350));return route.fulfill({status:401,json:{detail:'Sitzung beendet.'}});});
    await page.waitForResponse(response=>new URL(response.url()).pathname==='/api/me'&&response.status()===401);
    try { await page.waitForFunction(()=>!document.querySelector('.conversation-page-host'),undefined,{timeout:1000}); }
    catch { throw Error('Health 503 swallowed the later /me 401; protected conversation remains visible'); }
    assert(await page.getByText(rows[0].result,{exact:true}).count()===0,'Health failure swallowed later session revocation');
    assert(!errors.length,errors.join('\n'));
    return {passed:true,syntheticAPI:true,sendReady,responseWhileHealthPending,responseMs,reconnectRefresh:true,historicalChangesReconciled:true,dismissalReconciled:true,draftPreserved:true,reopenedSelectionPreserved:true,revocationPurges:true,expiryWhileHealthPending:true,expiryAfterHealthFailure:true,productionFont:true,themes:4,narrow:true};
  } finally { releaseHealth(); releaseTask?.(); }
}
