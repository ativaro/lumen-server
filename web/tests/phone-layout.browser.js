// One walk through the real shell. All accounts, content and device services are local stand-ins.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const id = n => '40000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const user = {id: id(1), name: 'Anna Beispiel', email: 'anna@example.test', csrf: 'synthetic', admin: false};
  const now = '2026-10-20T08:00:00Z', later = '2026-10-20T09:00:00Z';
  await page.clock.setFixedTime(new Date(now));
  await page.addInitScript(() => Object.defineProperty(Notification, 'permission', {value:'default'}));
  // Count what is submitted, and send nothing.
  await page.addInitScript(() => addEventListener('submit', event => {
    window.sent = (window.sent || 0) + 1; event.preventDefault(); event.stopImmediatePropagation();
  }, true));
  const errors = new Set();
  page.on('pageerror', error => errors.add(error.message));
  page.on("console", message => { if (message.type() === "error") errors.add(message.text()); });
  await page.unrouteAll({behavior:'wait'});
  let language, theme, calendarView = 'agenda';
  const title = () => language === 'de'
    ? 'Beleuchtung recherchieren und die Energieverbrauchsabrechnungen für das Gemeinschaftshaus mit den Angeboten der letzten drei Jahre vergleichen'
    : 'Research lighting and compare the neighbourhood association’s electricity bills with the energy efficiency recommendations for the community centre';
  const rows = make => Array.from({length: 12}, (_, n) => {
    const row = {id: id(10 + n), title: title() + ' · ' + (n + 1), revision: 1, created: now, updated: now, can_write: true};
    return {...row, ...make(row, n)};
  });
  const tasks = () => rows(r => ({conversation_id: r.id, state:'completed', kind:'assistant', can_delete:true,
    can_control:true, attachments:[], result:title(), prompt:title(), actor_id:user.id, target:'server'}));
  const rooms = () => rows(r => ({name:r.title, kind:'group', icon:'house', muted:false, unread:0,
    members:[{id:user.id, since:0, read:1, delivered:1}], last:null}));
  const names = {[user.id]:user.name};
  const paragraphs = (count, text) => Array.from({length:count}, (_, line) => (line+1)+' · '+text).join('\n\n');
  // A long note, one taller than its box but shorter than the screen, and short ones.
  const docs = () => rows((r, n) => ({body:n === 0 ? paragraphs(60, title()) : n === 1 ? paragraphs(16, 'Zeile') : title(),
    kind:'note',collection:'Planung',tags:[],ai_allowed:true}));
  // In the day view: two appointments of half an hour, one right after the other.
  const events = () => (calendarView === 'day' ? rows(() => ({})).slice(0, 2).map((r, n) => ({...r,
    start:['2026-10-20T12:00:00Z','2026-10-20T12:30:00Z'][n], end:['2026-10-20T12:30:00Z','2026-10-20T13:00:00Z'][n]}))
    : rows(() => ({start:now,end:later}))).map(r => ({...r,calendar_id:id(3),
    description:'',location:'',repeat:'none',timezone:'Europe/Zurich',attendees:[]}));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname.slice(4);
    const send = json => route.fulfill({json});
    if (path.endsWith('/stream') || path.endsWith('/typing')) return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if (path === '/me') return send({user, can_create:true});
    if (path === '/health') return send({worker:true});
    if (path === '/status') return send({ready:true});
    if (path === '/web-push') return send({key:'synthetic',enabled:false});
    if (path === '/sync-preferences') return send({profile:{language,appearance:theme},enabled:false,revision:0});
    if (path === '/tasks') return send(tasks());
    if (path === '/conversations') return send({items:tasks(),next:null});
    if (path === '/tasks/'+id(10) || path === '/conversations/'+id(10)) return send(tasks()[0]);
    if (path === '/note-drafts/tags') return send({tags:[]});
    if (path === '/documents') return send(docs());
    if (path === '/documents/'+id(10) || path === '/documents/'+id(11)) return send(docs().find(row => path.endsWith(row.id)));
    if (path === '/project-collections') return send({items:rows(() => ({role:'manager',notes:title(),archived:false})),next_offset:null});
    if (path === '/drive/browse') return send({items:rows(r => ({family:r.id,name:r.title+'.md',mime:'text/markdown',size:80,
      version:1,current:true,trashed:false,folder_id:null})),folders:[],matches:[],next_offset:null,trash_count:0});
    if (path === '/files-storage') return send({used:960,limit:10000,files:960,application:0});
    if (path === '/photos/settings') return send({enabled:true,available:true,supported_mimes:['image/png'],libraries:[]});
    if (path === '/photos/albums') return send({items:rows(() => ({covers:[],count:2})),next_cursor:null});
    if (path === '/photos') return send({items:rows(r => ({name:r.title+'.png',mime:'image/png',width:600,height:400,
      version:1,size:80,ready:false,trashed:false,metadata:null,task:null})),next_cursor:null,processor_ready:true});
    if (path === '/inbox/accounts') return send([{id:id(2),title:'Post',address:user.email,preferences:{},revision:1}]);
    if (path.endsWith('/folders')) return send({folders:[{id:'INBOX',name:'Post'}]});
    if (path.endsWith('/messages')) return send({messages:rows((r,n) => ({reference_id:r.id,reference_revision:1,
      account_id:id(2),folder:'INBOX',uid:n+1,validity:'1',subject:r.title,sender:user.email,sent:now,to:user.email})),before:null,ahead:[]});
    if (path === '/inbox/preferences/calendar') return send({week_start:'monday',view:calendarView});
    if (path === '/calendar/overview') return send([{id:id(3),title:title(),role:'owner',source:'native',revision:1,archived:false}]);
    if (path.startsWith('/calendar/view/')) return send({items:events(),next:null});
    if (path === '/chats') return send({chats:rooms(),names});
    if (path === '/chats/'+id(10)) return send({...rooms()[0],admin:false,messages:[],marks:[],reactions:[],links:[],names,pins:[],runs:[]});
    if (path === '/meetings') return send({on:true,meetings:[{id:id(7),by:user.id,chat:id(10),title:title(),starts:later,begins_in:3600,ends_in:7200}]});
    if (path === '/code-library') return send({items:rows(() => ({kind:'code',definition:{},description:title(),archived:false})),next:null});
    if (path === '/infrastructure') return send({access:'confirm',systems:rows(r => ({name:r.title,kind:'server',location:'Keller',
      reading:1,changing:0,access:'confirm',level:'confirm',standard:{},states:{},notes:[],without_asking:[],groups:[]})),
      findings:[],log:[],proposals:[],objects:[],connections:[],services:[],intro:{commands:[]},ranges:[],metrics:[],thresholds:[],
      incidents:[],events:[],desired:[],desired_results:[],advisories:[],wishes:[],standing:[],wake_groups:[]});
    if (['/acts','/devices','/services','/services/mcp','/note-collections','/managed-devices','/desktop-actions','/routines',
      '/vault/assistant/requests','/vault/assistant/catalogue','/inbox/drafts','/inbox/targets','/calendar/proposals'].includes(path)
      || /\/(events|history|proposals|tool-approvals|tools|handoffs)$/.test(path)) return send([]);
    return send({items:[],next:null,unread:0,sources:[],changes:[]});
  });

  // The web UI also uses px. Double the actual computed font of each element, including controls, exactly once.
  async function measure(name, scale, appearance) {
    const problems = await page.evaluate(async ([scale, appearance]) => {
      document.documentElement.dataset.theme = appearance;
      await document.fonts.ready;
      const root = document.querySelector('dialog[open]') || document.querySelector(':popover-open') || document.body;
      // Include currently hidden navigation labels: the header measures them again as type grows.
      const elements = [root,...root.querySelectorAll('*')].filter(e => e instanceof HTMLElement);
      const styles = elements.map(e => e.style.fontSize);
      if (scale === 2) {
        const sizes = elements.map(e => parseFloat(getComputedStyle(e).fontSize));
        elements.forEach((e,i) => e.style.setProperty('font-size', sizes[i]*2+'px','important'));
        window.dispatchEvent(new Event('resize'));
      }
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const bad = new Set();
      // Whatever the type size did to the header, the open app keeps its button there.
      const openApp = () => { if (document.querySelector('.header-navigation .panorama-apps [aria-current]')?.hidden) bad.add('open app not in the header'); };
      openApp();
      if (document.documentElement.scrollWidth > innerWidth) bad.add('page overflow '+document.documentElement.scrollWidth);
      // The parts of the note editor follow each other: none lies on the next or is cut off.
      for (const box of root.querySelectorAll('.knowledge-editor, .note-editor')) {
        const parts = [...box.children].filter(c => c.checkVisibility() && !['absolute','fixed'].includes(getComputedStyle(c).position));
        parts.forEach((part, n) => {
          if (n && parts[n-1].getBoundingClientRect().bottom > part.getBoundingClientRect().top+1) bad.add('editor parts overlap '+part.className);
        });
        if (box.scrollHeight > box.clientHeight+1 && ['hidden','clip'].includes(getComputedStyle(box).overflowY)) bad.add('editor cut off '+box.className);
      }
      const label = e => (e.className || e.parentElement.className || e.tagName) + ' '+(e.innerText || e.ariaLabel || '').slice(0,14);
      if (root !== document.body) {
        const r = root.getBoundingClientRect();
        if (r.x < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight || root.scrollWidth > root.clientWidth+1)
          bad.add('dialog outside viewport');
      }
      for (const e of elements) {
        const rect = e.getBoundingClientRect(), css = getComputedStyle(e);
        if (!e.checkVisibility({visibilityProperty:true}) || css.clipPath !== 'none' || css.clip !== 'auto' ||
            e.matches('details:not([open]) > :not(summary),details:not([open]) > :not(summary) *')) continue;
        if (e.matches('button,summary,[role=button],a.primary,a.secondary')) {
          if (rect.width < 44 || rect.height < 44) bad.add('target '+label(e)+' '+rect.width+'x'+rect.height);
          if (rect.top >= 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth &&
              !e.matches(':disabled') && css.pointerEvents !== 'none' &&
              !e.contains(document.elementFromPoint(rect.x+rect.width/2, rect.y+rect.height/2))) {
            // Rows above or below a scrolled list are intentionally out of view.
            let parent = e.parentElement;
            while (parent && parent !== root && (getComputedStyle(parent).overflow === 'visible' ||
              (parent.getBoundingClientRect().top <= rect.top && parent.getBoundingClientRect().bottom >= rect.bottom &&
               parent.getBoundingClientRect().left <= rect.left && parent.getBoundingClientRect().right >= rect.right))) parent = parent.parentElement;
            if (parent === root) bad.add('covered '+label(e));
          }
        }
        if (e.matches('.conversation-transcript,.ch-stream') && rect.height < parseFloat(css.fontSize)*2) bad.add('no room to read '+label(e));
        if (e.matches('.task-row strong, .task-center-detail h2, .conversation-page-host .page-title h1, .recent-conversation-row strong') &&
            rect.height > 2 * parseFloat(css.lineHeight) + 1) bad.add('long title '+label(e)+' '+rect.height);
        // A list may extend into its panel's padding. Report clipped content and overflowing text or controls.
        if (e.clientWidth && e.scrollWidth > e.clientWidth+1 && (css.overflowX === 'hidden' || css.overflowX === 'clip' ||
            css.overflowX === 'visible' && (e.matches('button,summary') || [...e.childNodes].some(t => t.nodeType === 3 && t.textContent.trim())))
            && css.textOverflow !== 'ellipsis' && !e.matches('input,textarea,select')) bad.add('overflow '+label(e)+' '+e.scrollWidth+'/'+e.clientWidth);
        for (const t of e.childNodes) if (t.nodeType === 3 && t.textContent.trim().length >= 5) {
          const range = document.createRange(); range.selectNodeContents(t);
          const lines = [...range.getClientRects()].filter(r => r.width > 0);
          if (lines.length >= 3 && lines.every(r => r.width < parseFloat(css.fontSize)*1.6)) bad.add('collapsed '+label(e));
        }
      }
      if (scale === 2) {
        elements.forEach((e,i) => e.style.fontSize = styles[i]);
        window.dispatchEvent(new Event('resize'));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        openApp();
      }
      return [...bad];
    }, [scale, appearance]);
    for (const p of problems) errors.add([name, language, page.viewportSize().width, scale, appearance, p].join(' '));
  }
  const routes = {home:'.today-conversations .list-row',conversations:'.conversation-current-turn .conversation-message',tasks:'.task-row',note:'.doc-row',
    projects:'.lpc-project-card',files:'.lf-filebutton',photos:'.photos-tile',inbox:'.li-message-open',calendar:'.li-event',
    chat:'.ch-row',meetings:'.ch-meeting',code:'.lc-open',infrastructure:'.infra-tabs',settings:'.settings-layout'};
  const settle = () => page.evaluate(() => new Promise(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(resolve)))));
  // What she taps in a text stays where it is, also when the keyboard comes and goes over it.
  async function stays(line, what) {
    await line.scrollIntoViewIfNeeded();
    await settle();
    const top = () => line.evaluate(e => Math.round(e.getBoundingClientRect().top));
    const before = await top(), box = await line.boundingBox();
    await page.touchscreen.tap(box.x+10, box.y+box.height/2);
    await settle();
    const tapped = await top();
    await page.evaluate(() => {
      Object.defineProperty(visualViewport, 'height', {value:500, configurable:true});
      visualViewport.dispatchEvent(new Event('resize'));
    });
    await settle();
    const open = await top();
    await page.evaluate(() => { delete visualViewport.height; visualViewport.dispatchEvent(new Event('resize')); });
    await settle();
    const closed = await top();
    if ([tapped, open, closed].some(at => Math.abs(at-before) > 2)) errors.add(what+' jumped '+[before,tapped,open,closed].join(' '));
  }
  for (language of ['en','de']) for (const [name, selector] of Object.entries(routes)) {
    theme = 'graphite';
    await page.evaluate(language => {localStorage.setItem('lumen-language', language);localStorage.setItem('lumen-appearance','graphite');}, language);
    const route = name === 'meetings' ? 'chat&chat='+id(10) : name === 'conversations' ? name+'&task='+id(10) : name;
    await page.setViewportSize({width:360,height:800});
    await page.goto(origin+'/?app='+route);
    await page.locator(selector).first().waitFor();
    await page.locator('html[lang='+language+']').waitFor();
    await page.evaluate(() => document.fonts.ready);
    if (screenshot && language === 'en') {
      await page.setViewportSize({width:1440,height:900});
      await settle();
      await page.evaluate(async () => { await Promise.all([...document.images].filter(i => i.loading !== 'lazy').map(i => i.decode().catch(() => {}))); });
      await screenshot('wide-'+name);
      await page.setViewportSize({width:360,height:800});
    }
    async function check(view) {
      for (const width of [360,390]) {
        await page.setViewportSize({width,height:width === 360 ? 800 : 844});
        for (const appearance of ['glass','atelier','midnight','graphite'])
          for (const scale of [1,2]) await measure(view,scale,appearance);
      }
      await settle();
      if (screenshot && language === 'en') await screenshot('phone-'+view);
    }
    await check(name);
    if (name === 'home' && !await page.locator('.phone-setup .primary').count()) {
      errors.add('Missing notification action on Today');
    } else if (name === 'home') {
      await page.evaluate(() => dispatchEvent(Object.assign(new Event('beforeinstallprompt', {cancelable:true}), {
        prompt: async () => { throw Error('Unsolicited install'); },
      })));
      await page.locator('.phone-setup .secondary').waitFor();
      await check('install');
    }
    const fields = {home:'.today-conversations textarea', conversations:'.conversation-composer textarea',
      meetings:'.ch-composer textarea', note:'.title-input', files:'.lf-search input'};
    if (fields[name]) {
      const input = page.locator(fields[name]).first();
      for (const width of [360,390]) {
        // Some browsers resize the layout, others only the visible viewport.
        for (const overlay of [true,false]) {
          await page.setViewportSize({width,height:800});
          await input.focus();
          if (overlay) await page.evaluate(() => {
            Object.defineProperty(visualViewport, 'height', {value:360, configurable:true});
            visualViewport.dispatchEvent(new Event('resize'));
          });
          else await page.setViewportSize({width,height:360});
          await settle();
          if (!await input.evaluate(e => {
            const r = e.getBoundingClientRect();
            return r.top >= 0 && r.bottom <= visualViewport.height &&
              [r.top + 1, r.bottom - 1].every(y => document.elementFromPoint(r.x + r.width/2, y) === e);
          })) errors.add(name+' input covered at '+width+' (overlay '+overlay+')');
          // The first tap sends while the keyboard is open.
          const send = {conversations:'.conversation-composer button[type=submit]', meetings:'.ch-composer button.ch-send'}[name];
          if (overlay && send) {
            await input.fill('Ja');
            await settle();
            const button = await page.locator(send).boundingBox(), count = await page.evaluate(() => window.sent || 0);
            await page.touchscreen.tap(button.x+button.width/2, button.y+button.height/2);
            await settle();
            if (await page.evaluate(() => window.sent || 0) !== count+1) errors.add(name+' send lost with the keyboard open at '+width);
            await input.fill('');
          }
          if (overlay) await page.evaluate(() => {
            delete visualViewport.height;
            visualViewport.dispatchEvent(new Event('resize'));
          });
        }
      }
      await page.setViewportSize({width:390,height:844});
      await input.blur();
    }
    if (name === 'note') {
      await page.setViewportSize({width:390,height:844});
      const editor = page.locator('.knowledge-editor'), lines = editor.locator('.note-rich-text p');
      await editor.evaluate(e => e.scrollIntoView());
      const first = () => lines.first().evaluate(e => e.getBoundingClientRect().top);
      const box = await editor.boundingBox(), start = await first();
      await page.mouse.move(box.x+box.width/2, box.y+box.height*.7);
      await page.mouse.wheel(0, 1500);
      await page.waitForTimeout(400);
      if (await first() > start-200) errors.add('long note did not scroll');
      if (!await editor.evaluate(e => ['.knowledge-editor-heading','.title-input','.note-format-bar'].every(part => {
        const r = e.querySelector(part).getBoundingClientRect(), outer = e.getBoundingClientRect();
        return r.top >= Math.max(0, outer.top)-1 && r.bottom <= Math.min(innerHeight, outer.bottom)+1;
      }))) errors.add('note heading or format bar scrolled away');
      await stays(lines.nth(39), 'long note');
      await page.locator('.doc-row').nth(1).tap();
      await lines.nth(15).waitFor();
      const [text, shown] = await editor.locator('.note-rich-text').evaluate(e => [e.getBoundingClientRect().height, e.parentElement.clientHeight]);
      if (text <= shown || text >= 500) errors.add('the second note does not test its case '+[text,shown].join(' '));
      await stays(lines.nth(12), 'note taller than its box');
    }
    if (name === 'inbox') {
      await page.setViewportSize({width:390,height:844});
      await page.locator('.li-new-message').tap();
      const body = page.locator('.li-compose [contenteditable=true]');
      await body.fill(Array.from({length:60}, (_, line) => 'Zeile '+(line+1)).join('\n'));
      await stays(body.locator('p').nth(29), 'mail draft');
      await body.fill(Array.from({length:15}, (_, line) => 'Zeile '+(line+1)).join('\n'));
      await stays(body.locator('p').nth(11), 'short mail draft');
    }
    if (name === 'files') {
      // A field she scrolled away from stays away when the browser bar moves.
      await page.setViewportSize({width:390,height:844});
      const search = page.locator('main input:visible').first();
      await search.tap();
      const top = () => search.evaluate(e => Math.round(e.getBoundingClientRect().top));
      await page.mouse.move(195, 600);
      await page.mouse.wheel(0, 600);
      await page.waitForTimeout(200);
      const before = await top();
      if (before > -40) errors.add('the search field did not scroll away '+before);
      for (const height of [788, 844]) { await page.setViewportSize({width:390,height}); await settle(); }
      if (Math.abs(await top()-before) > 60) errors.add('the page jumped back to the search field '+before+' '+await top());
    }
    async function readTitle() {
      const button = page.locator('.item-title button:visible').first();
      if (!await button.count()) { errors.add('Cannot show the full title in '+name); return; }
      await button.tap();
      const full = page.locator('.item-title :popover-open');
      if (await full.innerText() !== tasks()[0].title) throw Error('Full title missing');
      await check('title');
      await page.keyboard.press('Escape');
    }
    if (name === 'conversations') {
      await readTitle();
      await page.locator('.panorama-menu').tap();
      await page.locator('.app-navigation-context .list-row').first().scrollIntoViewIfNeeded();
      await check('menu');
      await page.locator('.app-navigation-context .conversation-delete-button').first().tap();
      await page.locator('.conversation-delete-dialog[open]').waitFor();
      await check('dialog');
      await page.keyboard.press('Escape');
    }
    if (name === 'tasks') {
      await page.locator('.task-row').first().tap();
      await page.locator('.task-center-detail h2').first().waitFor();
      await check('detail');
      await readTitle();
    }
    if (name === 'infrastructure') {
      await page.locator('.infra-tabs button').nth(1).tap();
      await page.locator('.infra-stock').waitFor();
      await check('inventory');
    }
  }
  calendarView = 'day';
  await page.setViewportSize({width:390,height:844});
  await page.goto(origin+'/?app=calendar');
  await page.locator('.li-time-event').nth(1).waitFor();
  const [one, two] = await page.locator('.li-time-event').evaluateAll(list => list.map(e => e.getBoundingClientRect())
    .map(r => ({top:r.top, bottom:r.bottom})).sort((a, b) => a.top-b.top));
  if (one.bottom > two.top+1) errors.add('back-to-back appointments overlap by '+(one.bottom-two.top));
  if (errors.size) throw Error([...errors].join('\n'));
  return {passed:true};
}
