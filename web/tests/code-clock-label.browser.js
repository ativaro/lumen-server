async page => {
  // The beat of an Automation in the Code app is said in the words of the language: „Alle 15 Minuten“ is „Every 15 minutes“, not
  // „All 15 minutes“ (the same word as in the list of routines). Mocked API, no server; the label is read from the module itself.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.route('**/api/**', route => route.fulfill({ json: {} }));
  const assert = (value, message) => { if (!value) throw Error(message); };
  const said = {};
  for (const language of ['de', 'en']) {
    await page.evaluate(code => localStorage.setItem('lumen-language', code), language);
    await page.goto(origin + '/');
    said[language] = await page.evaluate(async () => {
      const { textsReady } = await import('/src/i18n.tsx');
      await textsReady;
      const { clockLabel } = await import('/src/code-clock-editor.tsx');
      const flow = (clock, minutes) => ({ clock, trigger: 'interval', minutes, cron: '', timezone: 'Europe/Zurich' });
      return {
        chosen: clockLabel(flow({ kind: 'interval', time: '09:00', date: '2026-12-19', days: [0], month_day: 1, minutes: 15 }, 15)),
        stored: clockLabel(flow(null, 45)),
      };
    });
  }
  assert(said.de.chosen === 'Alle 15 Minuten' && said.de.stored === 'Alle 45 Minuten', 'German beat: ' + JSON.stringify(said.de));
  assert(said.en.chosen === 'Every 15 minutes' && said.en.stored === 'Every 45 minutes', 'English beat: ' + JSON.stringify(said.en));
  return said;
}
