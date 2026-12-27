// A question of the Code conversation whose run ended without an answer (refused key, interruption) stays where it was
// asked, with its reason, also after a reload. Synthetic fixture, no server.
async (page, screenshot) => {
  page.setDefaultTimeout(10000);
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic fixture only');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const question = 'Bau die Zuganzeige.', reason = 'Der Anbieter hat die Anmeldung abgelehnt.';
  const log = page.getByRole('log', { name: 'Entwicklungsgespräch' });
  const times = async text => (await page.locator('.cs-transcript').innerText()).split(text).length - 1;
  const wait = async (text, count) => { for (let i = 0; i < 150; i++) { if (await times(text) === count) return; await page.waitForTimeout(50); } throw Error(`${count} × „${text}“, found ${await times(text)}: ` + await page.locator('.cs-transcript').innerText()); };
  // A loaded page that begins in the middle of a newer turn: what is older than it waits for „Frühere Nachrichten laden“.
  await page.goto(origin + '/tests/code-chat.html?lost');
  const shown = await page.evaluate(async () => {
    const { withLost } = await import('/src/code-chat.tsx');
    const id = n => '00000000-0000-4000-8000-00000000000' + n, asked = n => 'msg_' + id(n).replaceAll('-', '');
    const message = (n, role) => ({ info: { id: role === 'user' ? asked(n) : asked(n) + '-answer', role, parentID: role === 'user' ? undefined : asked(n), time: { created: n } }, parts: [] });
    const turns = [[6, 'completed'], [5, 'completed'], [4, 'failed']].map(([n, state]) => ({ id: id(n), state, prompt: 'x', created: '2026-12-01T00:00:00Z' }));
    const loaded = [message(5, 'assistant'), message(6, 'user'), message(6, 'assistant')];
    return [withLost(loaded, turns, true).length, withLost(loaded, turns, false).length];
  });
  assert(shown[0] === 3 && shown[1] === 5, 'Older than the loaded page: ' + shown);

  for (const [width, height, name] of [[1280, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    await page.goto(origin + '/tests/code-chat.html?lost');
    for (const round of ['opened', 'reloaded']) {
      await log.getByText('Und die Punkte?', { exact: true }).waitFor();
      await wait(question, 1); await wait(reason, 1);
      const text = await log.innerText(), at = ['Leg das Spielfeld an.', question, reason, 'Und die Punkte?'].map(part => text.indexOf(part));
      assert(at.every((value, i) => value >= 0 && (!i || value > at[i - 1])), round + ': not where it was asked: ' + text);
      if (round === 'opened') await page.reload();
    }
    await screenshot?.(name + '-dazwischen');

    // Only the failed question: no welcome as if nothing had been asked, and the reason is said once.
    await page.goto(origin + '/tests/code-chat.html?lost=only');
    await wait(question, 1); await wait(reason, 1);
    assert(!await page.getByRole('heading', { name: 'Was möchtest du bauen?' }).count(), 'Welcome over an asked question');

    // Asked again and failing again: each once.
    await page.getByRole('textbox', { name: 'Auftrag für OpenCode', exact: true }).fill('Nochmal die Anzeige.');
    await page.getByRole('button', { name: 'Senden', exact: true }).click();
    await wait('Nochmal die Anzeige.', 1); await wait(reason, 2); await wait(question, 1);
    await page.waitForTimeout(1500);
    await wait('Nochmal die Anzeige.', 1); await wait(reason, 2);
    assert(!await page.locator('.cs-turn [role=status]').count(), 'A failed run does not look as if it were working');
    await screenshot?.(name + '-nur');
  }
}
