// A server that is still downloading OpenCode: wherever the person waits for it, one sentence says so, nothing is locked
// without a way out, and nothing she asked for is given up. Synthetic fixtures, no server, no model.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  page.setDefaultTimeout(8000);
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.setViewportSize({ width: 1440, height: 1000 });

  const failed = [];
  const check = async (name, run) => {
    try { await run(); } catch (error) { failed.push(name + ': ' + String(error.message).split('\n').slice(0, 4).join(' ')); await screenshot?.(name); }
    await page.unrouteAll({ behavior: 'ignoreErrors' });
  };
  const created = new Date().toISOString();
  const task = extra => ({ id: '20000000-0000-4000-8000-000000000001', title: 'Frage', prompt: 'Frage', kind: 'assistant',
    target: 'server', state: 'queued', revision: 1, result: null, error: null, created, updated: created, attachments: [],
    can_write: true, can_control: true, ...extra });
  // The app with its API replaced: `answer(path, method)` gives what a page needs, everything else is an empty list.
  const app = answer => page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname, method = route.request().method();
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path.endsWith('/sources') && path.startsWith('/api/tasks/')) return route.fulfill({ json: { items: [], unavailable: 0 } });
    const own = answer(path, method);
    if (own !== undefined) return route.fulfill({ json: own });
    if (path === '/api/me') return route.fulfill({ json: { user: { id: '30000000-0000-4000-8000-000000000001', name: 'Testkonto',
      email: 'fixture@invalid.test', admin: true, csrf: 'synthetic' }, can_create: true } });
    if (path === '/api/conversations') return route.fulfill({ json: { items: [], next: null } });
    return route.fulfill({ json: [] });
  });
  const downloading = { worker: true, engine: { cause: 'github' } };

  await check('text translation', async () => {
    await app((path, method) => path === '/api/health' ? downloading
      : path === '/api/translate' && method === 'POST' || path.startsWith('/api/tasks/') ? task({ kind: 'text_transform' }) : undefined);
    await page.goto(origin + '/?app=translate');
    await page.locator('#translation-text').fill('Guten Tag');
    await page.getByRole('button', { name: 'Mit Lumen bearbeiten', exact: true }).click();
    await page.locator('.translation-result .provider-note').filter({ hasText: 'OpenCode' }).waitFor();
  });

  await check('PDF translation', async () => {
    const job = task({ kind: 'compose_pdf', title: 'Lumen Compose PDF', layout: null, result_url: null,
      original_url: '/api/translate/pdf/20000000-0000-4000-8000-000000000001/original' });
    await app((path, method) => path === '/api/health' ? downloading
      : path === '/api/translate/pdf' ? (method === 'POST' ? job : []) : path.startsWith('/api/translate/pdf/') ? job : undefined);
    await page.goto(origin + '/?app=translate');
    await page.getByRole('button', { name: 'PDF-Dokument', exact: true }).click();
    await page.getByLabel('PDF auswählen', { exact: true }).setInputFiles({ name: 'Fixture.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n%%EOF') });
    await page.getByRole('button', { name: 'Mit Lumen bearbeiten', exact: true }).click();
    await page.locator('.compose-pdf-work').getByText(/OpenCode/).waitFor();
  });

  await check('task details', async () => {
    await app(path => path === '/api/health' ? downloading : path === '/api/tasks' ? [task({})]
      : path === '/api/tasks/' + task({}).id ? task({}) : undefined);
    await page.goto(origin + '/?app=tasks&task=' + task({}).id);
    await page.locator('.provider-note:visible').filter({ hasText: 'OpenCode' }).waitFor();
    assert(!(await page.locator('.task-live-status').innerText()).includes('Ausführungsplatz'), 'Two reasons for the one wait');
  });

  await check('a file laid there by hand', async () => {
    await app(path => path === '/api/health' ? { worker: true, engine: { cause: 'file', version: '9.8.7' } } : path === '/api/tasks' ? [task({})]
      : path === '/api/tasks/' + task({}).id ? task({}) : undefined);
    await page.goto(origin + '/?app=tasks&task=' + task({}).id);
    // It names the version the file has to have.
    await page.locator('.provider-note:visible').filter({ hasText: 'passt nicht zu OpenCode 9.8.7.' }).waitFor();
  });

  await check('image model list', async () => {
    await page.goto(origin + '/tests/provider-setup.html');
    await page.getByRole('combobox', { name: 'Fixture', exact: true }).selectOption('paid');
    await page.waitForFunction(() => window.providerFixture.state().verified.length > 0);
    await page.evaluate(() => window.providerFixture.engine({ cause: 'github' }));
    const vision = page.locator('.connection-setup details.connection-advanced').filter({has:page.locator('input[list=vision-models]')});
    await vision.locator('summary').click();
    const load = vision.getByRole('button', { name: 'Modelle laden', exact: true }), model = vision.locator('input[list=vision-models]');
    await load.click();
    const sentence = vision.locator('p[role=status]').filter({ hasText: 'OpenCode' });
    await sentence.first().waitFor();
    assert(await sentence.count() === 1, 'The sentence is said twice');
    await vision.getByRole('button', { name: 'Abbrechen', exact: true }).click();
    await model.fill('von-hand');
    assert(await load.isEnabled() && !await sentence.count(), 'The form is not free after "Abbrechen"');
  });

  const code = async (mode = '') => {
    await page.goto(origin + '/tests/code-client.html?engine' + mode);
    const input = page.getByRole('textbox', { name: 'Auftrag für OpenCode', exact: true });
    await page.getByText(/\(42\s?%\)/).waitFor();
    return input;
  };
  const asked = () => page.evaluate(() => window.engineFixture.asked());
  const queued = () => page.getByRole('region', { name: 'Vorgemerkte Beiträge' });
  // The server has taken it: the page waits for nothing itself, and one sentence says why nothing runs yet.
  const waits = async text => {
    await queued().getByText(text, { exact: true }).waitFor();
    assert(await page.getByText(/\(42\s?%\)/).count() === 1, 'The sentence is not said exactly once');
    assert(!await page.getByText(/Lass diese Seite offen/).count(), 'The page says it has to stay open');
    assert(!await page.getByText('Wartet auf den laufenden Schritt').count(), 'Another reason for the one wait');
    assert(!await page.getByRole('button', { name: 'Git-Vorgang abbrechen' }).count(), 'A Git button for a download');
  };

  await check('first Code message', async () => {
    const input = await code();
    await input.fill('Bau die Uhr.');
    await page.getByRole('button', { name: 'Senden', exact: true }).click();
    await waits('Bau die Uhr.');
    const seen = await asked();
    assert(seen.opened === 1 && seen.prompts.length === 1 && seen.prompts[0].prompt === 'Bau die Uhr.'
      && seen.prompts[0].session_id === 'ses_new', 'Not taken at once: ' + JSON.stringify(seen));
    assert(await input.inputValue() === '' && await input.isEnabled(), 'The page is locked');
    await screenshot?.('code-message-waits');
    await page.evaluate(() => window.engineFixture.arrive());
    await queued().waitFor({ state: 'detached' });
    await page.getByText(/\(42\s?%\)/).waitFor({ state: 'detached' });
  });

  await check('Code wait stopped', async () => {
    const input = await code();
    await input.fill('Bau die Uhr.');
    await page.getByRole('button', { name: 'Senden', exact: true }).click();
    await waits('Bau die Uhr.');
    await page.getByRole('button', { name: 'Stoppen', exact: true }).click();
    await queued().waitFor({ state: 'detached' });
    assert((await asked()).stopped, 'The waiting message was not stopped');
  });

  await check('new Code conversation beside an old one', async () => {
    await code('=old');
    await page.getByRole('button', { name: 'Neues Gespräch' }).click();
    await page.getByText('Was möchtest du bauen?').waitFor();
    await page.getByRole('textbox', { name: 'Auftrag für OpenCode', exact: true }).fill('Bau den Wecker.');
    await page.getByRole('button', { name: 'Senden', exact: true }).click();
    await waits('Bau den Wecker.');
    const seen = await asked();
    assert(seen.opened === 1 && seen.prompts[0].session_id === 'ses_new', 'Sent into the old conversation: ' + JSON.stringify(seen));
  });

  await check('audio settings', async () => {
    let waiting = true;
    await app(path => path === '/api/health' ? (waiting ? downloading : { worker: true })
      : path === '/api/media/processing' ? { transcription: { ready: true, model: 'small-q5_1', local: true, speakers: true },
        generation: { model: 'openai/fixture', provider: 'openai' }, models: waiting ? [] : [{ id: 'openai/later', name: 'Später geladen', provider: 'openai' }] }
      : path === '/api/speech/status' ? { ready: true } : path === '/api/voice/status' ? { ready: true, resources: true }
      : path === '/api/me' ? { user: { id: '30000000-0000-4000-8000-000000000001', name: 'Testkonto', email: 'fixture@invalid.test', admin: false,
        csrf: 'synthetic', device_kind: 'desktop', desktop_app: 'audio', capabilities: ['audio'] }, can_create: true } : undefined);
    await page.goto(origin + '/?app=media&presentation=desktop');
    await page.getByRole('button', { name: 'Verarbeitung', exact: true }).click();
    const dialog = page.locator('.audio-processing-dialog');
    await dialog.getByText(/OpenCode/).waitFor();
    waiting = false;
    await dialog.getByRole('option', { name: /Später geladen/ }).waitFor({ state: 'attached' });
    assert(!await dialog.getByText(/OpenCode/).count(), 'The sentence stays');
  });

  await check('spoken question', async () => {
    const cancelled = [];
    await app((path, method) => path === '/api/health' ? downloading : path === '/api/speech/status' ? { ready: true }
      : path === '/api/voice/status' ? { ready: true, resources: true } : path === '/api/speech/dictate' ? { text: 'Was steht an?' }
      : path.endsWith('/cancel') ? (cancelled.push(path), { ok: true })
      : path === '/api/tasks' && method === 'POST' || path.startsWith('/api/tasks/') ? task({}) : undefined);
    await page.addInitScript(() => {
      if (!navigator.mediaDevices) return;
      // A tone that falls silent after a second: the recording ends by itself. No real microphone.
      navigator.mediaDevices.getUserMedia = async () => {
        const context = new AudioContext({ sampleRate: 16000, sinkId: { type: 'none' } });
        const tone = context.createOscillator(), gain = context.createGain(), out = context.createMediaStreamDestination();
        gain.gain.value = 0.1; tone.connect(gain); gain.connect(out); tone.start(); await context.resume();
        gain.gain.setValueAtTime(0, context.currentTime + 1);
        return out.stream;
      };
    });
    await page.goto(origin + '/?app=conversations');
    await page.getByRole('button', { name: 'Diktieren', exact: true }).first().click();
    const panel = page.getByRole('region', { name: 'Diktieren' });
    await panel.getByRole('button', { name: 'Gespräch', exact: true }).click();
    await panel.getByRole('button', { name: 'Gespräch starten', exact: true }).click();
    await panel.getByText(/Lumen denkt/).waitFor({ timeout: 20000 });
    // 16 minutes later, still waiting for the program.
    await page.waitForTimeout(1500);
    await page.evaluate(() => { const real = Date.now.bind(Date); Date.now = () => real() + 16 * 60 * 1000; });
    await page.waitForTimeout(2500);
    assert(!cancelled.length && await panel.getByText(/Lumen denkt/).count(), 'The waiting question was given up: ' + cancelled);
    assert(await panel.getByText(/OpenCode/).count(), 'Nothing says what it waits for');
    await panel.getByRole('button', { name: 'Gespräch beenden', exact: true }).click();
  });

  assert(!failed.length, failed.join(' || '));
  return 'PASS: translation, PDF, task, image models, Code, audio settings and spoken question while OpenCode is downloading';
}
