async (page, {evidence} = {}) => {
  const url = new URL(page.url());
  if (url.hostname !== '127.0.0.1' || url.pathname !== '/tests/code-wiring.html') throw Error('Isolated Code fixture required');
  const origin = url.origin, errors = [], writes = [], conflicts = [];
  const assert = (value, message) => { if (!value) throw Error(message); };
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', dialog => dialog.accept());
  const instructions = spec => 'Eingabe: ' + spec.input + '\n\n' + spec.rules.map((rule, i) => (i + 1) + '. ' + rule).join('\n') + '\n\nErgebnis: ' + spec.output;
  const spec = {input:'Text', output:'Kurze Zusammenfassung', rules:['Nenne die geprüften Fundstellen.']};
  const entry = (id, definition) => ({id, kind:'tool', title:'Lumen geprüfter Quellenhelfer', description:'Synthetischer Werkzeugtest', definition, project_id:null, revision:1, favorite:false, archived:false, last_task:null});
  const structured = entry('10000000-0000-4000-8000-000000000011', {prompt:instructions(spec), tool_spec:JSON.stringify(spec)});
  const legacy = entry('10000000-0000-4000-8000-000000000012', {prompt:'Freier bestehender Werkzeugauftrag.'});
  const empty = entry('10000000-0000-4000-8000-000000000013', {prompt:'Freier Auftrag ohne strukturierte Regeln.', tool_spec:''});
  const other = {...entry('10000000-0000-4000-8000-000000000014', {prompt:'Unabhängiger Eintrag B.'}), title:'Lumen Ziel B'};
  const entries = new Map([structured, legacy, empty, other].map(value => [value.id, structuredClone(value)]));
  let delayedSave;
  function deferSave(id) {
    let notify, release;
    const ready = new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('Save request did not reach fixture')), 5000);
      notify = () => { clearTimeout(timer); resolve(); };
    });
    delayedSave = {id, notify, wait:new Promise(resolve => { release = resolve; })};
    return {ready, release};
  }
  const painted = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = (value, status = 200) => route.fulfill({status, json:value});
    if (path === '/api/project-collections') return send({items:[], next_offset:null});
    if (['/api/routines', '/api/services', '/api/devices'].includes(path)) return send([]);
    if (path === '/api/code-library') return send({items:[...entries.values()], next:null});
    if (path.endsWith('/tool-usages')) return send([]);
    const id = path.slice('/api/code-library/'.length), current = entries.get(id);
    if (current && method === 'GET') return send(current);
    if (current && method === 'PUT') {
      const body = request.postDataJSON();
      if (body.revision !== current.revision) {
        conflicts.push({id, expected:current.revision, actual:body.revision});
        return send({detail:'Eintrag inzwischen geändert. Bitte neu laden.'}, 409);
      }
      writes.push(structuredClone(body));
      const {adopt, ...fields} = body;
      const definition = {...body.definition};
      // Match the existing server contract: structured rules own the canonical prompt.
      if (definition.tool_spec) definition.prompt = instructions(JSON.parse(definition.tool_spec));
      const updated = {...current, ...fields, definition, revision:current.revision + 1};
      entries.set(id, updated);
      if (delayedSave?.id === id) {
        const held = delayedSave; delayedSave = undefined; held.notify(); await held.wait;
      }
      return send(updated);
    }
    throw Error('Unexpected synthetic API request: ' + method + ' ' + path);
  });
  async function open(value) {
    await page.goto(origin + '/tests/code-wiring.html');
    await page.waitForFunction(() => !!window.wiringFixture);
    await page.evaluate(value => window.wiringFixture.library(value), value);
    await page.locator('.lc-detail').getByRole('textbox', {name:'Name', exact:true}).waitFor();
  }
  await open(structured);
  let detail = page.locator('.lc-detail');
  assert(await detail.getByRole('textbox', {name:'Auftrag', exact:true}).count() === 0, 'Structured tool must not offer an editable prompt that the server discards');
  await detail.getByRole('textbox', {name:'Beschreibung', exact:true}).fill('Geänderte Beschreibung bleibt erhalten.');
  await detail.getByRole('button', {name:'Speichern', exact:true}).click();
  await page.waitForFunction(() => document.querySelector('.lc-detail [role="status"]')?.textContent?.includes('Gespeichert.'));
  assert(JSON.stringify(entries.get(structured.id).definition) === JSON.stringify(structured.definition), 'Metadata save must preserve exact tool_spec and prompt');
  assert(entries.get(structured.id).description === 'Geänderte Beschreibung bleibt erhalten.', 'Metadata edit must still save');
  assert(writes[0].revision === 1, 'Metadata save must retain revision check');
  await detail.getByRole('button', {name:'Bearbeiten', exact:true}).click();
  const editor = page.locator('.lc-tool-editor');
  await editor.getByRole('textbox', {name:'Regel 1', exact:true}).fill('Nenne Quellen und tatsächliche Einschränkungen.');
  await editor.getByRole('button', {name:'Änderungen prüfen', exact:true}).click();
  const review = page.getByRole('dialog').filter({has:page.getByRole('heading', {name:'Werkzeug speichern', exact:true})});
  await review.getByRole('button', {name:'Version speichern', exact:true}).click();
  await page.waitForFunction(() => document.querySelector('.lc-detail') || document.querySelector('.lc-tool-editor [role="alert"]'));
  assert(conflicts.length === 0, 'Immediate rule edit must use the revision returned by metadata save');
  await detail.getByRole('button', {name:'Bearbeiten', exact:true}).waitFor();
  const changed = entries.get(structured.id);
  assert(JSON.parse(changed.definition.tool_spec).rules[0] === 'Nenne Quellen und tatsächliche Einschränkungen.', 'Dedicated editor must persist changed rules');
  assert(changed.definition.prompt === instructions(JSON.parse(changed.definition.tool_spec)), 'Dedicated editor must persist matching canonical instructions');
  assert(writes[1].revision === 2 && changed.revision === 3, 'Dedicated editor must preserve revision progression');
  for (const value of [legacy, empty]) {
    await open(value);
    detail = page.locator('.lc-detail');
    const prompt = detail.getByRole('textbox', {name:'Auftrag', exact:true});
    await prompt.fill('Bewusst geänderter freier Auftrag ' + value.id);
    await detail.getByRole('button', {name:'Speichern', exact:true}).click();
    await page.waitForFunction(() => document.querySelector('.lc-detail [role="status"]')?.textContent?.includes('Gespeichert.'));
    assert(entries.get(value.id).definition.prompt === 'Bewusst geänderter freier Auftrag ' + value.id, 'Free-form prompt must still be saved exactly');
    assert(entries.get(value.id).definition.tool_spec === value.definition.tool_spec, 'Free-form tool must not silently acquire structured rules');
  }
  // A genuine concurrent server update still rejects the stale request and retains its draft.
  await open(entries.get(structured.id));
  detail = page.locator('.lc-detail');
  const beforeConflict = entries.get(structured.id);
  entries.set(structured.id, {...beforeConflict, revision:beforeConflict.revision + 1, description:'Gleichzeitige Änderung auf dem Server.'});
  await detail.getByRole('textbox', {name:'Beschreibung', exact:true}).fill('Dieser Konfliktentwurf bleibt lokal.');
  await detail.getByRole('button', {name:'Speichern', exact:true}).click();
  await detail.getByRole('alert').filter({hasText:'Eintrag inzwischen geändert.'}).waitFor();
  assert(conflicts.length === 1, 'Genuine concurrent revision must still be rejected');
  assert(await detail.getByRole('textbox', {name:'Beschreibung', exact:true}).inputValue() === 'Dieser Konfliktentwurf bleibt lokal.', '409 must preserve the unsaved draft');
  assert(entries.get(structured.id).description === 'Gleichzeitige Änderung auf dem Server.', '409 must not overwrite the newer server entry');
  // Hold an accepted save response while the parent selects another entry.
  await open(entries.get(structured.id));
  detail = page.locator('.lc-detail');
  let held = deferSave(structured.id);
  let response = page.waitForResponse(response => response.url().endsWith('/api/code-library/' + structured.id) && response.request().method() === 'PUT');
  await detail.getByRole('textbox', {name:'Beschreibung', exact:true}).fill('Vor Eintragswechsel gespeicherte Beschreibung.');
  await detail.getByRole('button', {name:'Speichern', exact:true}).click();
  await held.ready;
  await page.evaluate(value => window.wiringFixture.library(value), other);
  await page.waitForFunction(() => document.querySelector('.lc-detail input')?.value === 'Lumen Ziel B');
  held.release(); await response; await painted();
  assert(await page.locator('.lc-detail').getByRole('textbox', {name:'Name', exact:true}).inputValue() === other.title, 'Late save must not replace selected entry B');
  // The same response must not resurrect an editor after its application has unmounted.
  await open(entries.get(structured.id));
  detail = page.locator('.lc-detail'); held = deferSave(structured.id);
  response = page.waitForResponse(response => response.url().endsWith('/api/code-library/' + structured.id) && response.request().method() === 'PUT');
  await detail.getByRole('textbox', {name:'Beschreibung', exact:true}).fill('Vor Schließen gespeicherte Beschreibung.');
  await detail.getByRole('button', {name:'Speichern', exact:true}).click();
  await held.ready; await page.evaluate(() => window.wiringFixture.unmount());
  await detail.waitFor({state:'detached'});
  held.release(); await response; await painted();
  assert(await page.locator('.lc-detail').count() === 0, 'Late save must not resurrect an unmounted application');
  await page.evaluate(value => window.wiringFixture.library(value), other);
  await page.waitForFunction(() => document.querySelector('.lc-detail input')?.value === 'Lumen Ziel B');
  if (evidence) {
    await open(changed);
    for (const theme of ['graphite', 'atelier', 'glass', 'midnight']) {
      await page.getByRole('combobox', {name:'Theme', exact:true}).selectOption(theme);
      await page.evaluate(() => document.fonts.ready);
      await page.waitForFunction(() => {
        const input = document.querySelector('.lc-detail input'), primary = document.querySelector('.lc-detail .primary'), probe = document.createElement('span');
        probe.style.color = 'var(--text)'; probe.style.backgroundColor = 'var(--accent)'; document.body.append(probe);
        const settled = getComputedStyle(input).color === getComputedStyle(probe).color && getComputedStyle(primary).backgroundColor === getComputedStyle(probe).backgroundColor;
        probe.remove(); return settled;
      });
      await page.setViewportSize({width:1280, height:960});
      await page.screenshot({path:evidence + '/structured-' + theme + '.png'});
    }
    await page.setViewportSize({width:360, height:960});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Narrow view must not overflow');
    await page.screenshot({path:evidence + '/structured-narrow.png'});
  }
  assert(errors.length === 0, 'Browser errors: ' + errors.join(';'));
  return {passed:true, realReact:true, syntheticApi:true, structuredPromptHidden:true, metadataPreserved:true, immediateRuleEdit:true, legacyPromptPreserved:true, emptySpecPromptPreserved:true, revisionChecks:true, genuineConflictPreservesDraft:true, lateEntrySwitch:true, lateUnmount:true, writes:writes.length, conflicts:conflicts.length, errors};
}
