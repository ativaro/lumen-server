async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior: 'wait'});
  page.removeAllListeners('pageerror');
  const errors = [], writes = [], assert = (ok, label) => {if (!ok) throw Error(label);};
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  let catalog;const catalogue = new Promise(resolve => catalog = resolve);
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/code-library/capabilities') return route.fulfill({json: await catalogue});
    if (path === '/api/code-library/content/preview') return route.fulfill({json: {groups:route.request().postDataJSON().blocks.map(b=>({kind:b.kind,items:[]})),projects:{},writes:false}});
    if (route.request().method() !== 'GET') writes.push(route.request().url());
    return route.fulfill({json: {items: [], next_offset: null}});
  });
  await page.goto(origin + '/tests/code-sentence.html');
  await page.waitForFunction(() => window.codeCapabilities);
  catalog(await page.evaluate(() => window.codeCapabilities));
  await page.getByRole('heading', {name:'Lumen Automation',exact:true}).waitFor();
  const initial = {version:3,nodes:[
    {id:'1'.repeat(32),kind:'manual',title:'Manuell starten',config:JSON.stringify({kind:'text',text:'Ein synthetischer Bericht.'})},
    {id:'2'.repeat(32),kind:'ai',title:'KI befragen',config:'Originalauftrag'},
    {id:'3'.repeat(32),kind:'notify',title:'Mich informieren',config:''},
  ]};
  const plan = () => page.evaluate(() => window.sentenceFixture.value());
  const dialog = page.getByRole('dialog');
  await page.evaluate(value => window.sentenceFixture.reset(value), initial);
  await page.getByRole('button',{name:'KI befragen',exact:true}).click();
  await dialog.getByRole('combobox',{name:'Tätigkeit auswählen',exact:true}).selectOption('summary');
  assert((await dialog.getByRole('textbox',{name:'Auftrag an Lumen',exact:true}).inputValue()).startsWith('Fasse den Inhalt'), 'Summary editable prompt');
  await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
  assert(JSON.stringify(await plan()) === JSON.stringify(initial), 'Cancel preserves draft');
  await page.getByRole('button',{name:'KI befragen',exact:true}).click();
  await dialog.getByRole('combobox',{name:'Tätigkeit auswählen',exact:true}).selectOption('translate');
  await dialog.getByRole('combobox',{name:'Zielsprache',exact:true}).selectOption('Englisch');
  await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();
  let node = (await plan()).nodes[1];
  assert(node.kind === 'ai' && node.config.includes('Englisch') && node.title === 'Übersetzen · Englisch', 'Translation remains standard AI node');
  await page.getByRole('button',{name:'Übersetzen · Englisch',exact:true}).click();
  for (const theme of ['graphite','atelier','glass','midnight']) {
    await page.evaluate(value => document.documentElement.dataset.theme = value, theme);
    for (const width of [320,1120]) {
      await page.setViewportSize({width,height:900});
      assert(await dialog.evaluate(el => {const r=el.getBoundingClientRect();return r.left >= 0 && r.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1;}), 'Dialog fits '+theme+' '+width);
      assert(await dialog.getByRole('button',{name:'Übernehmen',exact:true}).evaluate(el => {const r=el.getBoundingClientRect();return r.top >= 0 && r.bottom <= innerHeight;}), 'Apply reachable '+theme+' '+width);
    }
  }
  await dialog.getByRole('combobox',{name:'Tätigkeit auswählen',exact:true}).selectOption('custom');
  await dialog.getByRole('textbox',{name:'Auftrag an Lumen',exact:true}).fill('Meine eigene ausführbare Anleitung.');
  await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();
  assert((await plan()).nodes[1].config === 'Meine eigene ausführbare Anleitung.', 'Custom prompt persists');
  const check = structuredClone(initial);check.nodes[1].kind='ai_check';check.nodes[1].title='Mit KI prüfen';
  await page.evaluate(value => window.sentenceFixture.reset(value), check);
  await page.getByRole('button',{name:'Mit KI prüfen',exact:true}).click();
  await dialog.getByRole('combobox',{name:'Prüfung auswählen',exact:true}).selectOption('deadline');
  await dialog.getByRole('button',{name:'Übernehmen',exact:true}).click();
  node = (await plan()).nodes[1];
  assert(node.kind === 'ai_check' && node.config.includes('Frist') && node.title === 'Fristen erkennen', 'Check uses standard AI check');
  assert(writes.length === 0 && errors.length === 0, 'No execution on selection/save; no runtime errors: '+errors.join(';'));
  return {passed:true,editablePresets:true,cancel:true,standardAiNodes:true,translation:true,custom:true,checks:true,themes:4,widths:[320,1120],writes,errors};
}
