async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], writes = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  const task = n => ({ id: `40000000-0000-4000-8000-00000000000${n}`,
    conversation_id: `40000000-0000-4000-8000-00000000000${n}`, title: 'Gespräch ' + n,
    conversation_title: 'Gespräch ' + n, prompt: 'Eine Frage ' + n, result: 'Eine Antwort ' + n,
    kind: 'assistant', state: 'completed', can_write: true, can_delete: n !== 3, created: '2026-12-11T10:00:00Z', attachments: [] });
  let tasks = [task(1), task(2), task(3)], refuse = false;
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    const send = json => route.fulfill({ json });
    if (request.method() === 'DELETE') {
      writes.push(path);
      if (refuse) return route.fulfill({ status: 409, json: { detail: 'In diesem Gespräch läuft noch etwas. Bitte zuerst die Antwort stoppen oder warten, bis sie fertig ist.' } });
      tasks = tasks.filter(t => path !== '/api/conversations/' + t.conversation_id);
      return send({ ok: true });
    }
    if (path === '/api/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Test', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/conversations') return send({ items: tasks, next: null });
    if (path === '/api/tasks') return send(tasks);
    if (/^\/api\/(tasks|conversations)\/[^/]+$/.test(path)) {
      const found = tasks.find(t => path.endsWith(t.id));
      return found ? send(found) : route.fulfill({ status: 404, json: { detail: 'Auftrag nicht gefunden.' } });
    }
    if (path.endsWith('/history') || path.endsWith('/tools') || path.endsWith('/proposals')) return send([]);
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    // What Lumen did in a run stands under its answer.
    if (path === '/api/acts') return send([]);
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/services', '/api/documents', '/api/files'].includes(path)) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(origin + '/?app=conversations&task=' + task(1).id);
  const remove = n => page.getByRole('button', { name: 'Gespräch löschen: Gespräch ' + n, exact: true });
  const dialog = page.getByRole('dialog', { name: 'Gespräch löschen?', exact: true });
  await remove(1).click();
  assert(await dialog.getByRole('button', { name: 'Abbrechen', exact: true }).evaluate(b => b === document.activeElement), 'Cancel receives focus');
  await page.keyboard.press('Escape');
  assert(writes.length === 0 && await remove(1).isVisible(), 'Escape keeps the conversation');
  assert(await remove(3).count() === 0, 'No delete offered for someone else’s conversation');
  const input = page.getByRole('textbox', { name: 'Nachricht an Lumen', exact: true });
  await input.fill('Ungesendeter Entwurf');
  await remove(2).click();
  await dialog.getByRole('button', { name: 'Löschen', exact: true }).click();
  await remove(2).waitFor({ state: 'detached' });
  assert(await input.inputValue() === 'Ungesendeter Entwurf', 'Deleting another conversation preserves draft');
  assert(await page.locator('.conversation-message--assistant').getByText('Eine Antwort 1', { exact: true }).isVisible(), 'Deleting another conversation preserves selection');
  refuse = true;
  await remove(1).click();
  await dialog.getByRole('button', { name: 'Löschen', exact: true }).click();
  await dialog.getByRole('alert').waitFor();
  assert(await dialog.getByRole('alert').innerText() === 'In diesem Gespräch läuft noch etwas. Bitte zuerst die Antwort stoppen oder warten, bis sie fertig ist.', 'Active work explained');
  await dialog.getByRole('button', { name: 'Abbrechen', exact: true }).click();
  for (const theme of ['graphite', 'glass', 'atelier', 'midnight']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    await remove(1).click();
    await page.screenshot({ path: 'output/playwright/delete-' + theme + '-1440.png', fullPage: true });
    await dialog.getByRole('button', { name: 'Abbrechen', exact: true }).click();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('.panorama-menu').click();
    await remove(1).click();
    await dialog.waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Narrow page overflow');
    assert(await dialog.evaluate(d => { const r = d.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }), 'Dialog stays on screen');
    await page.screenshot({ path: 'output/playwright/delete-' + theme + '-390.png', fullPage: true });
    await dialog.getByRole('button', { name: 'Abbrechen', exact: true }).click();
    await page.setViewportSize({ width: 1440, height: 1000 });
  }
  refuse = false;
  await remove(1).click();
  await dialog.getByRole('button', { name: 'Löschen', exact: true }).click();
  await remove(1).waitFor({ state: 'detached' });
  assert(await page.locator('.conversation-message--assistant').getByText('Eine Antwort 1', { exact: true }).count() === 0, 'Deleted selected answer disappears');
  assert(await input.inputValue() === 'Ungesendeter Entwurf', 'Draft survives selected conversation deletion');
  await page.reload();
  await page.getByRole('heading', { name: 'Letzte Gespräche', exact: true }).waitFor();
  assert(await remove(1).count() === 0 && await remove(2).count() === 0, 'Reload cannot revive deleted rows');
  tasks = [task(1)]; refuse = true;
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'en'));
  await page.setViewportSize({ width: 320, height: 700 });
  await page.goto(origin + '/?app=conversations&task=' + task(1).id);
  await page.locator('.panorama-menu').click();
  await page.getByRole('button', { name: 'Delete conversation: Gespräch 1', exact: true }).click();
  const english = page.getByRole('dialog', { name: 'Delete conversation?', exact: true });
  await english.getByRole('button', { name: 'Delete', exact: true }).click();
  await english.getByText('This conversation still has work in progress. Stop the response first or wait for it to finish.', { exact: true }).waitFor();
  assert(await english.evaluate(d => { const r = d.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; }), 'English dialog fits 320px');
  await page.screenshot({ path: 'output/playwright/delete-english-320.png', fullPage: true });
  await page.keyboard.press('Escape');
  assert(await page.locator('.panorama-menu').evaluate(b => b === document.activeElement), 'Closing narrow dialog returns focus to navigation');
  assert(errors.length === 0, errors.join('\n'));
  return { writes: writes.length, screenshots: 9, errors };
}
