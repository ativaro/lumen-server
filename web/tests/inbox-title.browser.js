// Run with the real Inbox mounted in a private loopback fixture exposing reset(language).
async page => {
  page.setDefaultTimeout(6000);
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback fixture required');
  const cases = [], unexpected = [], pageerrors = [];
  const errorListener = error => pageerrors.push(error.message);
  page.on('pageerror', errorListener);
  let posts = [], saved = null;
  const transport = async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const reply = (status, data) => route.fulfill({status, contentType: 'application/json', body: JSON.stringify(data)});
    if (method === 'GET' && ['/api/inbox/accounts', '/api/inbox/targets', '/api/inbox/drafts'].includes(path)) return reply(200, []);
    if (method === 'GET' && path === '/api/inbox/tasks') return reply(200, {items: saved ? [saved.task] : [], next: null});
    if (method === 'GET' && saved && path === '/api/inbox/tasks/' + saved.task.id + '/content') return reply(200, {body: saved.input.body});
    if (method === 'POST' && path === '/api/inbox/tasks') {
      const input = request.postDataJSON(); posts.push(input);
      if (posts.length === 1 || [...input.title].length > 300) return reply(422, {detail: [{loc: ['body', 'title'], type: 'value_error', msg: 'Synthetic server rejection'}]});
      const task = {id: '10000000-0000-4000-8000-000000000001', operation_id: input.operation_id, title: input.title, due: input.due, done: false, trashed: false, state: 'ready', revision: 1};
      saved = {task, input}; return reply(200, task);
    }
    unexpected.push(method + ' ' + path); return reply(500, {detail: 'Unexpected fixture request'});
  };
  await page.route('**/api/**', transport);
  try {
    for (const language of ['de', 'en']) for (const shape of ['ASCII', 'emoji']) {
      posts = []; saved = null;
      const en = language === 'en', unit = shape === 'ASCII' ? 'a' : '😀', valid = unit.repeat(300), invalid = unit.repeat(301);
      try {
        await page.evaluate(language => window.inboxTitleFixture.reset(language), language);
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        await page.getByRole('button', {name: en ? 'Tasks' : 'Aufgaben', exact: true}).click();
        const region = page.getByRole('region', {name: en ? 'Personal Inbox tasks' : 'Persönliche Inbox-Aufgaben'});
        await region.getByRole('button', {name: en ? 'New task' : 'Neue Aufgabe', exact: true}).click();
        const title = region.getByRole('textbox', {name: en ? 'Task title' : 'Titel der Aufgabe', exact: true});
        const body = region.getByRole('textbox', {name: en ? 'Task content' : 'Aufgabeninhalt', exact: true});
        const submit = region.getByRole('button', {name: en ? 'Save task' : 'Aufgabe speichern', exact: true});
        if (!await submit.isDisabled() || await title.getAttribute('maxlength') !== '600') throw Error('Native title limits changed');
        await title.fill('   '); if (!await submit.isDisabled()) throw Error('Whitespace title enabled');
        await title.fill(valid); await body.fill('Unchanged body ' + language + ' ' + shape);
        await region.getByLabel(en ? 'Due on (optional)' : 'Fällig am (optional)', {exact: true}).fill('2026-10-23');
        if (await title.inputValue() !== valid) throw Error('300-codepoint title truncated');
        const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/inbox/tasks' && r.request().method() === 'POST');
        await submit.click(); if ((await response).status() !== 422) throw Error('Missing synthetic server rejection');
        await region.getByRole('alert').waitFor(); await submit.waitFor({state: 'visible'});
        if (posts.length !== 1 || posts[0].title !== valid) throw Error('300-codepoint title did not reach API');
        const operation = posts[0].operation_id, originalBody = posts[0].body;
        if (shape === 'emoji') {
          // Programmatic only: 602 UTF-16 units exceed the native 600-unit typing cap.
          await title.evaluate((input, value) => {Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);input.dispatchEvent(new Event('input', {bubbles: true}));}, invalid);
        } else await title.fill(invalid);
        if (await title.inputValue() !== invalid) throw Error('Programmatic boundary unavailable');
        await submit.click();
        await region.getByRole('alert').filter({hasText: en ? 'Title: up to 300 characters.' : 'Titel: höchstens 300 Zeichen.'}).waitFor();
        if (posts.length !== 1) throw Error('Overlong title sent a POST');
        if (await title.inputValue() !== invalid || await body.inputValue() !== originalBody || await region.getByLabel(en ? 'Due on (optional)' : 'Fällig am (optional)', {exact: true}).inputValue() !== '2026-10-23') throw Error('Local rejection changed the draft');
        await title.fill(valid); await submit.click(); await submit.waitFor({state: 'hidden'});
        if (posts.length !== 2 || posts[1].operation_id !== operation || posts[1].title !== valid || posts[1].body !== originalBody || posts[1].due !== '2026-10-23') throw Error('Correction changed creation intent');
        cases.push({language, shape, passed: true, acceptedCodepoints: 300, rejectedCodepoints: 301, nativeMaxLength: 600, overlongInput: shape === 'emoji' ? 'programmatic-only' : 'normal input', overlongPosts: 0, operationPreserved: true, draftPreserved: true, correctedRetry: true});
      } catch (error) {cases.push({language, shape, passed: false, reason: error.message, posts: posts.length});}
      finally {await page.evaluate(() => window.inboxTitleFixture.unmount());await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));}
    }
  } finally {await page.unroute('**/api/**', transport);page.off('pageerror', errorListener);}
  return {passed: cases.every(c => c.passed) && !unexpected.length && !pageerrors.length, cases, unexpected, pageerrors, realInboxComponent: true, syntheticTransport: true, realApiOrDatabase: false};
}
