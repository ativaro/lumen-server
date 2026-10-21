// Normal component clicks against a loopback-only, synthetic, real-API fixture.
async page => {
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const origin = new URL(page.url()).origin;
  const phase = new URL(page.url()).searchParams.get('phase');
  assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(origin), 'Private loopback fixture required');
  assert(['red', 'green'].includes(phase), 'Explicit artifact phase required');
  page.setDefaultTimeout(10000);
  await page.waitForFunction(() => window.__lumenProjectUnlinkFixture);
  const fixture = await page.evaluate(() => window.__lumenProjectUnlinkFixture);
  assert(fixture.synthetic && fixture.origin === origin && fixture.email.endsWith('@test.invalid'), 'Synthetic fixture required');
  assert(fixture.cases.length === 2 && fixture.cases.some(row => row.available) && fixture.cases.some(row => !row.available), 'Both row states required');
  const cases = [], writes = [], errors = [];
  const request = req => { if (req.method() !== 'GET') writes.push({path:new URL(req.url()).pathname,method:req.method(),body:req.postDataJSON()}); };
  const pageError = error => errors.push(error.message);
  page.on('request', request);page.on('pageerror', pageError);
  try {
    for (const scenario of fixture.cases) {
      const state = scenario.available ? 'readable' : 'unavailable';
      await page.goto(`${origin}/?phase=${phase}&project=${scenario.project}`);
      await page.getByRole('heading', {name:scenario.title,exact:true}).waitFor();
      await page.getByRole('button', {name:'Quellen',exact:true}).click();
      const row = page.locator('.lpc-reference');
      assert(await row.count() === 1, 'Exactly one fixture link expected');
      const source = row.locator('button.lp-resource');
      assert(await source.isDisabled() === !scenario.available, 'Wrong source availability');
      const before = await page.evaluate(async id => {
        const metadata = await fetch('/api/files/' + id), content = await fetch('/api/files/' + id + '/content');
        if (!metadata.ok || !content.ok) throw Error('Original not accessible in synthetic owner account');
        return {metadata:await metadata.json(),text:await content.text()};
      }, scenario.current);
      assert(before.text === scenario.text && scenario.anchor !== scenario.current, 'Exact old anchor and current original required');
      await page.screenshot({path:`output/playwright/project-unlink-${phase}-${state}-before.png`,fullPage:true});
      const endpoint = '/api/project-collections/' + scenario.project + '/links';
      const response = page.waitForResponse(value => new URL(value.url()).pathname === endpoint && value.request().method() === 'DELETE');
      await row.getByRole('button', {name:'Zuordnung entfernen',exact:true}).click();
      const result = await response, body = result.request().postDataJSON();
      if (result.ok()) await row.waitFor({state:'detached'});
      else await page.getByRole('alert').waitFor();
      const after = await page.evaluate(async scenario => {
        const metadata = await fetch('/api/files/' + scenario.current), content = await fetch('/api/files/' + scenario.current + '/content');
        const project = await fetch('/api/project-collections/' + scenario.project);
        if (!metadata.ok || !content.ok || !project.ok) throw Error('Original/project readback failed');
        return {metadata:await metadata.json(),text:await content.text(),links:(await project.json()).links};
      }, scenario);
      assert(JSON.stringify(before.metadata) === JSON.stringify(after.metadata) && before.text === after.text, 'Unlink changed original metadata or bytes');
      await page.screenshot({path:`output/playwright/project-unlink-${phase}-${state}-after.png`,fullPage:true});
      cases.push({state,status:result.status(),body,exactAnchor:body.resource_id === scenario.anchor,
        onlyContractFields:Object.keys(body).sort().join(',') === 'kind,resource_id,revision',
        linkRemoved:!after.links.some(link => link.kind === 'file' && link.resource_id === scenario.anchor),originalUnchanged:true});
    }
    assert(!writes.some(value => /^\/api\/files(?:\/|$)/.test(value.path)), 'UI modified original file');
    assert(!errors.length, errors.join('\n'));
    const passed = cases.every(value => value.status === 200 && value.exactAnchor && value.onlyContractFields && value.linkRemoved);
    const report = {passed,synthetic:true,backend:'real FastAPI/PostgreSQL',entry:'normal Zuordnung entfernen click',cases};
    await page.evaluate(value => { window.__projectUnlinkResult = value; }, report);
    assert(passed, 'Project unlink regression: ' + JSON.stringify(report));
    return report;
  } finally {
    page.removeListener('request', request);page.removeListener('pageerror', pageError);
  }
}
