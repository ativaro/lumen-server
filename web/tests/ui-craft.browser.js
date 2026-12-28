async (page, output = 'output/playwright/ui-craft') => {
  const origin = 'http://127.0.0.1:18821/tests/ui-craft.html';
  const themes = ['graphite', 'glass', 'atelier', 'midnight'];
  const views = ['conversations', 'inbox', 'note', 'projects', 'code', 'media', 'files', 'photos', 'vault', 'backups', 'settings', 'home'];
  const populated = ['conversations', 'note', 'projects', 'code', 'files', 'backups'];
  const results = [], errors = [];
  let current = '';
  page.on('pageerror', error => errors.push({case: current, message: error.message}));
  async function inspect(view, mode, theme, widths, capture = false, target = page) {
    current = `${view}/${mode}/${theme}`;
    const start = Date.now();
    await target.goto(`${origin}?app=${view}&data=${mode}&theme=${theme}`);
    await target.locator('.shell').waitFor({timeout: 10000});
    await target.locator('main').waitFor();
    await target.waitForTimeout(mode === 'loading' ? 200 : 450);
    await target.evaluate(() => document.fonts.ready);
    for (const width of widths) {
      await target.setViewportSize({width, height: 1000});
      await target.waitForTimeout(100);
      const metrics = await target.evaluate(() => {
        const visible = e => e.getBoundingClientRect().width > 0 && getComputedStyle(e).visibility !== 'hidden';
        const outside = [...document.querySelectorAll('main button,main input,main select,main h1,header button,header select')]
          .filter(e => visible(e) && !e.closest('#ui-craft-controls') && !e.closest('[popover]:not(:popover-open)'))
          .filter(e => {const r = e.getBoundingClientRect();return r.left < -2 || r.right > innerWidth + 2;})
          .slice(0, 12).map(e => ({tag: e.tagName, class: e.className, text: (e.getAttribute('aria-label') || e.textContent || '').trim().slice(0, 90), rect: {left: Math.round(e.getBoundingClientRect().left), right: Math.round(e.getBoundingClientRect().right)}}));
        const h1 = [...document.querySelectorAll('main h1')].find(visible);
        return {width: innerWidth, scrollWidth: document.documentElement.scrollWidth, outside,
          heading: h1 && {text: h1.textContent, size: getComputedStyle(h1).fontSize, weight: getComputedStyle(h1).fontWeight},
          rootNodes: document.querySelectorAll('main *').length,
          palette: getComputedStyle(document.documentElement).getPropertyValue('--window').trim(),
          errors: [...document.querySelectorAll('main [role=alert],main .error')].map(e => e.textContent?.slice(0, 160)),
          calls: window.__lumenUiCraft.calls.length,
          scriptElements: document.querySelectorAll('main script').length,
        };
      });
      results.push({view, mode, theme, ...metrics, elapsed: Date.now() - start});
      if(metrics.heading && metrics.heading.size!=='26px')throw Error(`${view}/${mode}/${theme}/${width}: inconsistent main heading ${metrics.heading.size}`);
      if (capture) {
        await target.locator('#ui-craft-controls').evaluate(e => {e.style.visibility = 'hidden';});
        await target.screenshot({path: `${output}/${theme}-${view}-${mode}-${width}.png`});
        await target.locator('#ui-craft-controls').evaluate(e => {e.style.visibility = '';});
      }
    }
  }
  for (const theme of themes) {
    for (const view of views) await inspect(view, 'demo', theme, [1440, 320], theme === 'graphite');
    for (const view of populated) await inspect(view, 'worst', theme, [1440, 320], true);
  }
  for (const mode of ['empty', 'one', 'huge', 'error', 'loading']) {
    for (const view of populated) await inspect(view, mode, 'graphite', [1440, 320], mode === 'one' || mode === 'error');
  }
  const zoomContext = await page.context().browser().newContext({locale:await page.evaluate(()=>navigator.language),viewport: {width: 720, height: 500}, deviceScaleFactor: 2});
  const zoomPage = await zoomContext.newPage();
  zoomPage.on('pageerror', error => errors.push({case: 'zoom/' + current, message: error.message}));
  for (const view of populated) await inspect(view, 'worst', 'graphite', [720], true, zoomPage);
  await zoomContext.close();
  await inspect('projects', 'worst', 'graphite', [1440], false);
  const card = page.locator('.lpc-project-card').first();
  await card.hover();
  await page.waitForTimeout(200);
  const motion = await card.evaluate(e => ({normal: {transform: getComputedStyle(e).transform, transition: getComputedStyle(e).transition}}));
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.waitForTimeout(50);
  motion.reduced = await card.evaluate(e => ({transform: getComputedStyle(e).transform, transition: getComputedStyle(e).transition}));
  await page.emulateMedia({reducedMotion: 'no-preference'});
  await page.getByRole('button', {name: 'Alle Apps', exact: true}).first().click();
  const menu = await page.locator('.app-navigation-popover').evaluate(e => ({visible: e.matches(':popover-open'), rect: e.getBoundingClientRect().toJSON(), animation: getComputedStyle(e).animation, transition: getComputedStyle(e).transition}));
  await page.keyboard.press('Escape');
  const escapeClosedMenu = await page.locator('.app-navigation-popover').evaluate(e => !e.matches(':popover-open'));
  await page.setViewportSize({width: 320, height: 900});
  await page.locator('.account-menu summary').click();
  await page.screenshot({path: `${output}/account-worst-320.png`});
  const account = await page.locator('.account-menu').evaluate(e => ({text: e.textContent, boxes: [...e.children].map(x => ({class: x.className, rect: x.getBoundingClientRect().toJSON()}))}));
  return {source: 'current Vite development tree', cases: results.length, results, errors, motion, menu, escapeClosedMenu, account,
    limits: ['Synthetic API responses; configured mail, photo content and vault gestures require their own dedicated fixtures', '200% equivalent viewport/DPR rendering; no physical-device test']};
}
