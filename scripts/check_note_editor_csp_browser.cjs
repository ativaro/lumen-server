const {spawnSync} = require('node:child_process');
const {mkdirSync, readFileSync, writeFileSync} = require('node:fs');
const {resolve} = require('node:path');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || '')) throw Error('Isolated loopback fixture required');
const csp = readFileSync(resolve(__dirname, '../deploy/Caddyfile'), 'utf8').match(/Content-Security-Policy "([^"]+)"/)[1];
const code = String.raw`async page => {
  const checks = [], errors = [], consoleErrors = [];
  const check = (ok, label) => checks.push({label, passed: !!ok});
  const blank = {can_write: true, revision: 1, kind: 'note', collection: '', confirmed: false, ai_allowed: false, ai_override: null, updated: '2026-10-20T10:00:00Z'};
  const docs = [{...blank, id: 'note-a', title: 'Schreibprobe', body: '# Eine klare Notiz\n\nDirekt **formatiert** schreiben.'},
    {...blank, id: 'note-b', title: 'Zweite Notiz', body: 'Anderer Inhalt'}];
  await page.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    let value = [];
    if (path === '/api/events/stream') return route.fulfill({contentType: 'text/event-stream', body: ': fixture\n\n'});
    if (path === '/api/me') value = {user: {id: 'fixture', name: 'Testkonto', email: 'notes@test.invalid', admin: true, csrf: 'fixture'}, can_create: true};
    if (path === '/api/health') value = {worker: true};
    if (path === '/api/provider') value = {configured: false};
    if (path === '/api/security') value = {totp: false};
    if (path === '/api/notifications') value = {items: [], unread: 0, next: null};
    if (path === '/api/documents') value = docs;
    const note = docs.find(d => path === '/api/documents/' + d.id);
    if (note) {
      if (req.method() === 'PATCH') {
        const patch = req.postDataJSON();
        check(patch.revision === note.revision, 'Save retains revision contract');
        Object.assign(note, patch, {revision: note.revision + 1});
      }
      value = note;
    }
    await route.fulfill({json: value});
  });
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', e => { if (e.type() === 'error' || e.type() === 'warning') consoleErrors.push(e.text()); });
  await page.addInitScript(() => {
    window.__noteCspViolations = [];
    document.addEventListener('securitypolicyviolation', e => window.__noteCspViolations.push({
      directive: e.effectiveDirective, blocked: e.blockedURI, disposition: e.disposition,
    }));
  });
  await page.setViewportSize({width: 1280, height: 800});
  const response = await page.goto(ORIGIN + '/?app=notes');
  const policy = response.headers()['content-security-policy'];
  check(policy === POLICY, 'Exact deployed CSP response header');
  const text = page.getByRole('textbox', {name: 'Notiztext', exact: true});
  await text.waitFor();
  await text.getByRole('heading', {name: 'Eine klare Notiz', exact: true}).waitFor();
  check(await page.getByRole('button', {name: 'Speichern', exact: true}).isDisabled(), 'Open does not dirty note');
  const initial = await text.evaluate(async e => ({
    whiteSpace: getComputedStyle(e).whiteSpace, position: getComputedStyle(e).position,
    styleHashes: await Promise.all([...document.querySelectorAll('style')].map(async s => {
      const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s.textContent));
      return btoa(String.fromCharCode(...new Uint8Array(hash)));
    })),
  }));
  check(initial.whiteSpace === 'break-spaces' && initial.position === 'relative', 'Static editor base styles');
  await page.screenshot({path: 'output/playwright/notes-csp-editor.png'});
  await text.evaluate(e => e.editor.commands.setContent({type: 'doc', content: [
    {type: 'paragraph', content: [{type: 'text', text: 'Alpha  Beta'}]},
  ]}));
  const spaces = await text.locator('p').first().evaluate(e => {
    const range = document.createRange(), node = e.firstChild;
    range.setStart(node, 5); range.setEnd(node, 6); const one = range.getBoundingClientRect().width;
    range.setEnd(node, 7); return {one, two: range.getBoundingClientRect().width};
  });
  check(spaces.one > 0 && Math.abs(spaces.two - 2 * spaces.one) < 1, 'Both literal spaces occupy width');
  await text.click(); await page.keyboard.press('ControlOrMeta+End');
  await page.keyboard.press('Enter'); await page.keyboard.type('Neue Zeile');
  await page.keyboard.press('Home'); await page.keyboard.press('Shift+End');
  await page.waitForFunction(() => {
    const editor = document.querySelector('.note-rich-text').editor, s = editor.state.selection;
    return editor.state.doc.textBetween(s.from, s.to) === 'Neue Zeile';
  });
  await page.getByRole('button', {name: 'Fett', exact: true}).click();
  await page.getByRole('button', {name: 'Speichern', exact: true}).click();
  await page.getByText('Gespeichert · Version 2', {exact: true}).waitFor();
  const saved = docs[0].body;
  check(saved.includes('Alpha  Beta') && saved.includes('**Neue Zeile**'), 'Whitespace and rich text saved');
  await page.getByRole('button', {name: /Zweite Notiz/}).click();
  await page.getByRole('button', {name: /Schreibprobe/}).click();
  check(await text.locator('strong').innerText() === 'Neue Zeile', 'Formatted text reopened');
  await text.evaluate(e => {
    const editor = e.editor;
    editor.commands.setContent('<hr>'); editor.commands.setNodeSelection(0); editor.view.focus();
  });
  await page.keyboard.press('ArrowLeft');
  const gap = text.locator('.ProseMirror-gapcursor'); await gap.waitFor({state: 'attached'});
  const cursor = await gap.evaluate(e => {
    const style = getComputedStyle(e), after = getComputedStyle(e, '::after');
    return {display: style.display, position: style.position, pointerEvents: style.pointerEvents,
      lineStyle: after.borderTopStyle, lineWidth: after.borderTopWidth,
      color: after.borderTopColor, textColor: getComputedStyle(e.closest('.note-rich-text')).color,
      animation: after.animationName};
  });
  check(cursor.display === 'block' && cursor.position === 'absolute' && cursor.pointerEvents === 'none', 'Focused gap cursor positioned');
  check(cursor.lineStyle === 'solid' && cursor.lineWidth === '1px' && cursor.color === cursor.textColor && cursor.animation === 'ProseMirror-cursor-blink', 'Gap cursor uses theme text color and blink');
  await page.screenshot({path: 'output/playwright/notes-csp-gapcursor.png'});
  await page.keyboard.type('Lücke');
  check((await text.innerText()).includes('Lücke'), 'Typing at actual gap cursor creates paragraph');
  await text.evaluate(e => e.editor.commands.blur());
  const violations = await page.evaluate(() => window.__noteCspViolations);
  check(violations.length === 0, 'No enforced CSP violations');
  check(initial.styleHashes.length === 0, 'No runtime inline stylesheet');
  check(errors.length === 0, 'No page errors');
  check(consoleErrors.length === 0, 'No console errors or warnings');
  return {passed: checks.every(c => c.passed), checks, policy, initial, spaces, cursor, violations, errors, consoleErrors};
}`.replaceAll('ORIGIN', JSON.stringify(origin)).replaceAll('POLICY', JSON.stringify(csp));
mkdirSync('output/playwright', {recursive: true});
const result = spawnSync('/bin/bash', [cli, 'run-code', code], {encoding: 'utf8'});
writeFileSync('output/playwright/notes-csp-browser.log', result.stdout + result.stderr);
const match = result.stdout.match(/### Result\s+([\s\S]*?)\n### /);
if (result.status || !match) throw Error(result.stdout + result.stderr);
const evidence = JSON.parse(match[1]);
writeFileSync('output/playwright/notes-csp-result.json', JSON.stringify(evidence, null, 2) + '\n');
if (!evidence.passed) throw Error('Notes CSP checks failed: ' + evidence.checks.filter(c => !c.passed).map(c => c.label).join('; '));
console.log('PASS: Notes editor strict CSP, whitespace, formatting/save/reopen and actual gap cursor');
