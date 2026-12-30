async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback only');
  const failures = [];
  async function check(locale, expected, saved, local, missingTexts = false) {
    const context = await page.context().browser().newContext({locale, timezoneId:locale==='en-US'?'America/New_York':'Europe/Zurich',
      viewport:locale === 'fr-FR' ? {width:390,height:844} : {width:1400,height:900}});
    const p = await context.newPage(), writes = [];
    const verify = (ok, what) => { if (!ok) failures.push([locale, saved, what]); };
    p.on('pageerror', error => failures.push(error.message));
    let offline = false, user = 'test', racing = false, conflict = true, signedIn = false, openedBeforeChoice = false, slow = saved === "de", state = {revision:saved ? 1 : 0, enabled:false, profile:{appearance:'glass', language:saved}};
    await p.addInitScript(value => {
      if (value && !localStorage.getItem('lumen-language')) localStorage.setItem('lumen-language', value);
      localStorage.setItem('lumen-appearance', value ? 'graphite' : 'atelier');
      window.EventSource = class { close(){} addEventListener(){} };
    }, local);
    await p.route('**/lumen-server-ca.crt', r => r.fulfill({body:'-----BEGIN CERTIFICATE-----\nYQ==\n-----END CERTIFICATE-----'}));
    await context.route('**/api/**', async r => {
      const path = new URL(r.request().url()).pathname.slice(4), send = json => r.fulfill({json});
      if (offline) return r.abort('internetdisconnected');
      if (path === '/meetings') return send({on:false,meetings:[]});
      if (path === '/meetings/guest') return r.fulfill({status:404,json:{}});
      if (path === '/status') return send({ready:true});
      if (path === '/me') return signedIn ? send({user:{id:user,name:'Test',csrf:'test'},can_create:true,time_zone:'America/New_York'}) : r.fulfill({status:401,json:{}});
      if (path === '/conversations') return send({items:[],next:null});
      if (path === '/sync-preferences') {
        if (saved && !racing && r.request().method() === 'GET') {
          // The zone handover has its own short deadline. A slower account still decides the first page.
          await new Promise(resolve => setTimeout(resolve, slow ? 4300 : 150));
          slow = false;
          openedBeforeChoice ||= await p.locator('.panorama-rail').count() > 0;
        }
        if (r.request().method() === 'PUT') {
          const body = r.request().postDataJSON();
          writes.push(body);
          if (racing) {
            await new Promise(resolve => setTimeout(resolve, 200));
            if (body.profile.language === "de" && conflict) { conflict = false; state.revision++; state.profile.appearance = 'atelier'; }
          }
          if (body.revision !== state.revision) return r.fulfill({status:409,json:{detail:'Conflict'}});
          state = {...body, revision:state.revision+1};
        }
        return send(state);
      }
      if (path === '/health') return send({worker:true});
      if (path === '/chats' || path === '/chats/linked') return send({places:[], chats:[], names:{}});
      if (path.startsWith('/notifications')) return send({items:[], unread:0, next:null});
      return send([]);
    });
    try {
      if (!saved && expected === 'en' && !missingTexts) {
        for (const [path,selector,text] of [['/', '.auth-form button.primary', 'Sign in'],
            ['/gast#guest.link','h1','This link is no longer valid'], ['/geraet-einrichten','h1','Set up this device']]) {
          await p.goto(origin + path, {waitUntil:'domcontentloaded'});
          verify((await p.locator(selector).first().innerText({timeout:10000})).trim() === text, path);
        }
      }
      if (missingTexts) await p.route('**/src/en.json*', r => r.abort());
      signedIn = true;
      for (let visit=0; visit<2; ++visit) {
        const prefs = p.waitForResponse(r => r.url().endsWith('/api/sync-preferences') && r.request().method() === 'GET', {timeout:10000}).catch(() => null);
        await p.goto(origin + '/', {waitUntil:'domcontentloaded'});
        await p.locator('.panorama-rail').waitFor({state:'attached'});
        verify(await prefs, 'preferences response missing');
        if (missingTexts && !visit) {
          verify(!writes.length && !state.profile.language, 'temporary loss of English texts changed the account');
          await p.unroute('**/src/en.json*');
          continue;
        }
        await p.waitForFunction(lang => document.documentElement.lang === lang, expected, {timeout:2000}).catch(()=>{});
        const shown = await p.evaluate(async () => {
          const {locale, dated, tr} = await import('/src/i18n.tsx');
          const {placeTitle} = await import('/src/photo-map.tsx');
          const {newFlow} = await import('/src/code-flow-editor.tsx');
          const {clockLabel} = await import('/src/code-clock-editor.tsx');
          const {cronText} = await import('/src/routine-words.ts');
          const label = clockLabel({...newFlow(), clock:{kind:'once', date:'2026-12-20', time:'14:03'}});
          const at = new Date(2026,11,20,14,3);
          const number = n => n.toLocaleString(undefined, {minimumFractionDigits:3, maximumFractionDigits:3});
          const date = at.toLocaleDateString(undefined,{dateStyle:'medium'});
          const time = at.toLocaleTimeString(undefined,{timeStyle:'short'});
          const german = document.documentElement.lang === 'de';
          const {readersSaid} = await import('/src/chat-links.tsx');
          const list = readersSaid(false, [{own:true,title:'Anna'},{own:true,title:'Tom'},{}]);
          return [document.documentElement.lang, locale(), newFlow().timezone, list.split(":")[0].includes(german ? ' und ' : ' and '),
            placeTitle({latitude:1.5,longitude:-2.75}) === number(1.5) + ', ' + number(-2.75),
            dated('20.12.2026, 14:03') === date + (german ? ' um ' : ' at ') + time,
            label.includes(date + ' · ' + time), cronText('3 14 * * *').endsWith(time),
            tr('Ruhe bis 20.12.2026 um 14:03') === (german ? 'Ruhe bis ' + date + ' um ' : 'Quiet until ' + date + ' at ') + time];
        });
        verify(!openedBeforeChoice, 'opened in the wrong language while reading the account');
        verify(await p.getByRole('heading',{name:expected === 'en' ? 'New conversation' : 'Neues Gespräch',exact:true}).count(), 'conversation heading');
        verify(!await p.getByText(/Cannot read properties/).count(), 'incomplete fixture');
        verify(shown[0] === expected && shown[1] === locale, shown);
        verify(shown[2] === 'America/New_York', shown[2]);
        verify(shown.slice(3).every(Boolean), 'regional number and time ' + shown.slice(3));
        if (process.env.SHOTS && visit === 1) await p.screenshot({path:'output/playwright/language-' + locale + '-' + expected + '.png'});
        verify(!writes.length && state.profile.language === saved, writes);
      }
      if (saved === 'de') {
        racing = true;
        const first = p.waitForRequest(r => r.url().endsWith('/sync-preferences') && r.method() === 'PUT');
        const choose = lang => p.evaluate(async lang => (await import('/src/i18n.tsx')).choose(lang), lang);
        await choose('en');
        await first;
        await choose('de');
        await new Promise(resolve => setTimeout(resolve, 1200));
        verify(!conflict && state.profile.appearance === 'atelier' && state.profile.language === 'de' &&
          await p.locator('html').getAttribute('lang') === 'de', ['slow writes', writes.slice()]);
        verify(await p.evaluate(() => localStorage.getItem('lumen-language') === 'de' &&
          !sessionStorage.getItem('lumen-language-pending:test')), 'confirmed choice missing on device');
        offline = true;
        await p.reload();
        await p.locator('.panorama-rail').waitFor({state:'attached'});
        verify(await p.locator('html').getAttribute('lang') === 'de', 'offline restart lost the choice');
        verify(!await p.getByText(/Cannot read properties/).count(), 'offline page did not open');
        offline = false;
        user = 'new'; state = {revision:0,enabled:false,profile:{appearance:'glass'}}; writes.length = 0;
        await p.reload();
        await p.locator('.panorama-rail').waitFor({state:'attached'});
        // The English texts are a file of their own and follow a moment later.
        await p.waitForFunction(() => document.documentElement.lang === 'en', undefined, {timeout:2000}).catch(()=>{});
        verify(!writes.length && !state.profile.language && await p.locator('html').getAttribute('lang') === 'en',
          'previous user chose for a new account');
      }
      if (locale === 'fr-FR') {
        signedIn = false;
        await p.reload();
        await p.locator('.language-switch').first().selectOption('de');
        signedIn = true;
        await p.reload();
        await p.locator('.panorama-rail').waitFor({state:'attached'});
        verify(state.profile.language === 'de' && writes.length === 1, 'choice before sign-in lost');
      }
    } finally { await context.close(); }
  }
  await check('en-US','de','de','en');
  await check('en-US','en');
  await check('en-US','de',undefined,'de');
  await check('fr-FR','en');
  await check('de-DE','de');
  await check('de-CH','en','en','de');
  await check('en-US','en',undefined,undefined,true);
  if (failures.length) throw Error(JSON.stringify(failures));
}
