async page => {
  // A long order in the web interface. In English every task's words are held against the program's sentence patterns
  // (order() in i18n.tsx): that takes a moment however long they are, a person's words stay and a long sentence of
  // Lumen's own is still said in English. And the order beside a tool in the Inbox conversation arrives whole: an order
  // has no length of its own. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.route('**/api/**', route => route.fulfill({ json: {} }));

  await page.evaluate(() => localStorage.setItem('lumen-language', 'en'));
  await page.goto(origin + '/');
  const said = await page.evaluate(async () => {
    const { textsReady, order, tr } = await import('/src/i18n.tsx');
    await textsReady;
    const english = (await import('/src/en.json')).default;
    tr('patterns are built once');
    // Quotation marks and no full stop at the end: nearly every part of a short pattern, again and again.
    const typed = 'Die Zeile mit „Zitat“ und noch ein paar Wörtern dazu. '.repeat(700);
    const german = Object.keys(english).find(key => key.startsWith('Aktualisiere {0} wegen der festgehaltenen'));
    const fill = text => text.replace('{0}', () => typed).replace('{1}', 'k1');
    const began = performance.now();
    const own = order(typed) === typed;
    const program = order(fill(german)) === fill(english[german]);
    return { own, program, ms: Math.round(performance.now() - began), long: typed.length };
  });
  assert(said.own, 'A person\'s long words are changed: ' + JSON.stringify(said));
  assert(said.program, 'Lumen\'s long sentence is not said in English: ' + JSON.stringify(said));
  assert(said.ms < 1000, 'Saying a long order holds the page: ' + JSON.stringify(said));

  await page.evaluate(() => localStorage.setItem('lumen-language', 'de'));
  await page.goto(origin + '/tests/inbox-chat.html?scenario=preferences&area=preferences');
  await page.locator('.li-chat-toggle').click();
  const chat = page.locator('#inbox-lumen-chat');
  await chat.getByRole('button', { name: 'Werkzeug', exact: true }).click();
  const field = chat.getByLabel('Auftrag (optional)');
  const order = 'Prüfe jede Frist einzeln. '.repeat(12_000).trim();
  await field.fill(order);
  assert(await field.inputValue() === order, 'The order beside a tool is cut at ' + (await field.inputValue()).length + ' of ' + order.length);
  await chat.getByRole('button', { name: 'Ausführen', exact: true }).click();
  const sent = () => page.evaluate(() => JSON.parse(document.getElementById('fixture-log').textContent || '[]')
    .find(row => row.path === '/api/inbox/chat' && row.method === 'POST')?.body.prompt);
  for (let turn = 0; turn < 100 && !await sent(); turn++) await page.waitForTimeout(50);
  assert((await sent())?.endsWith('\n' + order), 'What was sent: ' + (await sent())?.length);
  return said;
}
