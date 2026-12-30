async page => {
  // Her yes to what a run held ends in the conversation: the answer that tells how it went appears below the one that said
  // "waits", as the automatic continuation of that turn (`wake::allowed`), and the way back of what she allowed stays where she
  // looks: the line „Erledigt … Zurücknehmen“ is at that turn too. Mock API only; no model is reached.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const root = '41000000-0000-4000-8000-000000000001', later = '41000000-0000-4000-8000-000000000002';
  const waits = 'Transcription is waiting for your approval; no job has been created yet. Please approve the pending action in Lumen.';
  const told = 'Fertig: Die Aufnahme wird gerade in Text umgewandelt; du findest ihn in Audio Studio.';
  const wakeText = 'The person allowed what you had prepared, and it was made only now: GEHEIMER-WECKTEXT';
  const held = {id:root, conversation_id:root, title:'Aufnahme', conversation_title:'Aufnahme', kind:'assistant', can_write:true, can_control:true, state:'completed', result:waits, prompt:'Bitte transkribiere die Aufnahme.', created:'2026-12-20T09:00:00Z', revision:1, attachments:[], engine_trace:{automation_origin:[]}, lumens_text:false};
  const woken = {...held, id:later, parent_id:root, state:'completed', result:told, prompt:wakeText, created:'2026-12-20T09:01:00Z', engine_trace:{automation_origin:[], woken:true}, lumens_text:true, revision:2, routine_id:'61000000-0000-4000-8000-000000000001', routine_name:'Aufnahme', routine_enabled:false};
  const step = {id:'51000000-0000-4000-8000-000000000001', task_id:root, state:'proposed', can_decide:true, can_undo:false, title:'Änderung von Lumen', why:[], error:'', names:{}, step:{kind:'tool', tool:'lumen_drive_create_folder', arguments:{name:'Aufnahmen'}}};
  const next = {...held, id:'41000000-0000-4000-8000-000000000003', parent_id:later, prompt:'Danke dir!', result:'Gern geschehen.', created:'2026-12-20T09:05:00Z', revision:3};
  let allowed = false, taken = false, declined = false;
  const decided = [], undone = [], errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(theme => { localStorage.setItem('lumen-language', 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); }, process.env.THEME || '');
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (route.request().method() === 'POST' && pathname.endsWith('/decision')) {
      // The server makes the step and then starts the turn that tells of it, before it answers.
      decided.push(...route.request().postDataJSON().ids);
      allowed = true;
      declined = route.request().postDataJSON().allow === false;
      return route.fulfill({json:{...step, state:declined ? 'declined' : 'done', can_decide:false, can_undo:!declined}});
    }
    if (route.request().method() === 'POST' && pathname.endsWith('/undo')) {
      undone.push(...route.request().postDataJSON().ids);
      taken = true;
      return route.fulfill({json:{...step, state:'undone', can_decide:false, can_undo:false}});
    }
    if (route.request().method() !== 'GET') return route.fulfill({status:500, json:{detail:'No other writes'}});
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/services/mcp', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/tools', '/proposals', '/tool-approvals'].some(s => pathname.endsWith(s))) json = [];
    if (pathname === '/api/acts') json = [!allowed ? step : declined ? {...step, state:'declined', can_decide:false, can_undo:false} : taken ? {...step, state:'undone', can_decide:false, can_undo:false} : {...step, state:'done', can_decide:false, can_undo:true}];
    if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'31000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    if (pathname === '/api/tasks') json = allowed ? [woken, held] : [held];
    if (pathname === '/api/tasks/' + root) json = held;
    if (pathname === '/api/tasks/' + later) json = woken;
    if (pathname === '/api/tasks/' + root + '/history') json = [held];
    if (pathname === '/api/tasks/' + later + '/history') json = [held, woken];
    if (pathname === '/api/tasks/' + next.id) json = next;
    // What the history of a later turn says of an earlier one: only that Lumen started it (`task_api::history_values`).
    if (pathname === '/api/tasks/' + next.id + '/history') json = [held, {id:later, parent_id:root, prompt:wakeText, result:told, state:'completed', engine_trace:{woken:true}, said:[]}, next];
    // The conversation reads as its newest turn.
    if (pathname === '/api/conversations/' + root) json = allowed ? woken : held;
    if (pathname === '/api/conversations') json = {items:[allowed ? woken : held], next:null};
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    return route.fulfill({json});
  });
  const read = page.locator('.conversation-transcript');
  const yes = page.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true});
  for (const width of (process.env.WIDTHS || '1280,375').split(',').map(Number)) {
    const height = width < 500 ? 760 : 800;
    await page.setViewportSize({width, height});
    allowed = false; taken = false; decided.length = 0; undone.length = 0;
    await page.goto(origin + '/?app=conversations&task=' + root);
    await read.getByText(waits).first().waitFor();
    await yes.waitFor();
    assert(await read.getByText(told).count() === 0, 'The answer is there before her yes');
    // A draft she is writing stays where it is when the answer follows.
    const draft = page.locator('.conversation-composer textarea');
    await draft.fill('Noch ein Gedanke');
    // She allows it by the one tap: the answer follows below, as the continuation, without the text Lumen wrote itself.
    await yes.click();
    await read.getByText(told).first().waitFor({timeout:8000});
    assert(decided.join() === step.id, 'One yes for the step: ' + decided.join());
    await page.getByText('Automatisch fortgesetzt', {exact:true}).waitFor();
    // The turn before is read with the history of the new one: it may come a moment after the answer.
    await read.getByText(waits).first().waitFor({timeout:8000});
    const text = await read.innerText();
    assert(!text.includes('GEHEIMER-WECKTEXT'), 'The wake text of Lumen is shown as if she wrote it');
    assert(text.indexOf(waits) >= 0 && text.indexOf(waits) < text.indexOf(told), 'The answer is not below the one that said it waits: ' + text);
    assert(await page.locator('.approval-card').count() === 0, 'The card stays after her yes');
    assert(await draft.inputValue() === 'Noch ein Gedanke', 'Her draft is gone after the answer followed: ' + await draft.inputValue());
    // Where she reads now, below the answer that tells how it went, stands what was made and the way back: on this page, not only on the one before.
    const made = page.locator('.task-done');
    await made.getByText('Erledigt', {exact:false}).waitFor({timeout:8000});
    const back = made.getByRole('button', {name:'Zurücknehmen'});
    assert(await back.count() === 1, 'The way back is not at the turn she reads now');
    const box = await back.boundingBox();
    assert(box && box.x >= 0 && box.x + box.width <= width && box.height >= 20, 'The way back is cut off or too small at ' + width + ': ' + JSON.stringify(box));
    // The address names the turn she reads now, so a reload brings her back to the answer, not to an empty page or the older turn.
    assert(page.url().endsWith('?app=conversations&task=' + later), 'Address after the answer followed: ' + page.url());
    await page.reload();
    await made.getByRole('button', {name:'Zurücknehmen'}).waitFor({timeout:8000});
    await read.getByText(told).first().waitFor({timeout:8000});
    await read.getByText(waits).first().waitFor({timeout:8000});
    assert( (await read.innerText()).indexOf(waits) < (await read.innerText()).indexOf(told), 'After a reload the answer is not below the one that said it waits');
    assert(!(await read.innerText()).includes('GEHEIMER-WECKTEXT'), 'After a reload the wake text shows as hers');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'The conversation is wider than the window at ' + width);
    if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-woken-nach-erlaubnis-' + width + '.png' });
    // She takes it back there: the step is taken back as on any page, and the line is gone.
    await made.getByRole('button', {name:'Zurücknehmen'}).click();
    await page.locator('.task-done').waitFor({state:'detached', timeout:8000});
    assert(undone.join() === step.id, 'One way back for the step: ' + undone.join());
  }
  // Her no is an answer too: the answer that tells so follows the one that said "waits", and there is nothing to take back.
  for (const [width, height] of [[1280, 800], [375, 760]]) {
    await page.setViewportSize({width, height});
    allowed = false; taken = false; declined = false; decided.length = 0;
    await page.goto(origin + '/?app=conversations&task=' + root);
    await yes.waitFor();
    await page.locator('.approval-card').getByRole('button', {name:'Nicht jetzt', exact:true}).click();
    await read.getByText(told).first().waitFor({timeout:8000});
    assert(decided.join() === step.id && declined, 'One no for the step: ' + decided.join());
    await page.getByText('Automatisch fortgesetzt', {exact:true}).waitFor();
    assert(await page.locator('.approval-card').count() === 0, 'The card stays after her no');
    assert(await page.locator('.task-done').count() === 0, 'Something to take back is shown after her no at ' + width);
    assert(page.url().endsWith('?app=conversations&task=' + later), 'Address after her no: ' + page.url());
  }
  // The first turn opened after her yes (the address she had kept, a link): the turn that tells how it went follows it there as
  // well as on the page where she said yes, and "waits ... nothing was made" is not the last word of what she reads.
  for (const [width, height] of [[1280, 800], [375, 760]]) {
    await page.setViewportSize({width, height});
    allowed = true; taken = false; declined = false; decided.length = 0;
    await page.goto(origin + '/?app=conversations&task=' + root);
    await read.getByText(told).first().waitFor({timeout:8000});
    await page.getByText('Automatisch fortgesetzt', {exact:true}).waitFor();
    // The turn before is read with the history of the new one: it may come a moment after the answer.
    await read.getByText(waits).first().waitFor({timeout:8000});
    const direct = await read.innerText();
    assert(direct.indexOf(waits) >= 0 && direct.indexOf(waits) < direct.indexOf(told), 'The answer is not below the one that said it waits at the first turn opened after her yes: ' + direct);
    assert(!direct.includes('GEHEIMER-WECKTEXT'), 'The wake text shows as hers at the first turn opened after her yes');
    await page.locator('.task-done').getByRole('button', {name:'Zurücknehmen'}).waitFor({timeout:8000});
    assert(await page.locator('.approval-card').count() === 0 && decided.length === 0, 'The card or a decision at the first turn opened after her yes');
    assert(page.url().endsWith('?app=conversations&task=' + later), 'Address at the first turn opened after her yes: ' + page.url());
  }
  // The turn that continues the one she reads takes its place in the history: "back" leaves the conversation, as it would have without
  // her yes, and does not return to the turn before the answer (which would follow again at once): after a link and after her yes here.
  for (const live of [false, true]) {
    await page.setViewportSize({width:1280, height:800});
    allowed = !live; taken = false; declined = false; decided.length = 0;
    await page.goto(origin + '/?app=conversations');
    await page.goto(origin + '/?app=conversations&task=' + root);
    if (live) await yes.click();
    await read.getByText(told).first().waitFor({timeout:8000});
    assert(page.url().endsWith('?app=conversations&task=' + later), 'Address at the turn that continues (live ' + live + '): ' + page.url());
    await page.goBack();
    await page.waitForTimeout(1500);
    assert(page.url().endsWith('?app=conversations'), 'Back does not leave the conversation (live ' + live + '): ' + page.url());
    assert(await page.getByText(told).count() === 0 && await page.getByText(waits).count() === 0, 'Back shows the turn again (live ' + live + ')');
  }
  // Later in the conversation: the turn Lumen started stays what it was, and its text is never shown as hers.
  allowed = true;
  await page.setViewportSize({width:1280, height:800});
  await page.goto(origin + '/?app=conversations&task=' + next.id);
  await read.getByText('Gern geschehen.').first().waitFor();
  await page.getByText('Automatisch fortgesetzt', {exact:true}).waitFor();
  const later_text = await read.innerText();
  assert(!later_text.includes('GEHEIMER-WECKTEXT') && later_text.includes(told) && later_text.includes('Danke dir!'), 'Earlier turn of Lumen in the history: ' + later_text);
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return {passed:true};
}
