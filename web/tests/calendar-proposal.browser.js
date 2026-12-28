// The card of a calendar proposal says which time of a series it is about, and that a cancelled event goes away.
async (page, screenshot) => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  const origin = 'http://127.0.0.1:18999';
  // list title, its line below, the card's words, the button
  const rows = [
    ['cancel-one', 'Fällt weg: Training', ['Nur am Di., 5. Januar', 'Privat'], ['Nur am Di., 5. Januar', 'Privat', 'Termin fällt weg', 'Dort kannst du ihn wiederherstellen', 'Dabei wird niemand benachrichtigt'], 'Absage erlauben'],
    ['move-one', 'Training', ['Nur am Di., 5. Januar', 'Privat'], ['Nur am Di., 5. Januar', 'Privat', 'Bisher', 'Vorgeschlagen'], 'Im Kalender speichern'],
    ['cancel-meeting', 'Fällt weg: Planung', ['2027', 'Privat'], ['gehört zu einer Besprechung', 'Die Besprechung selbst bleibt bestehen'], 'Absage erlauben'],
    ['series', 'Lauftraining', ['Die gesamte Serie', 'Privat'], ['Die gesamte Serie', 'Privat', 'Wöchentlich'], 'Im Kalender speichern'],
    ['cancel-shared', 'Fällt weg: Vereinsabend', ['2027', 'Gemeinsam'], ['Gemeinsam', 'Der Termin fällt auch für die anderen weg, mit denen der Kalender geteilt ist.'], 'Absage erlauben'],
    ['cancel-series', 'Fällt weg: Lauftreff', ['Die gesamte Serie', 'Privat'], ['Die gesamte Serie', 'Privat'], 'Absage erlauben'],
    ['move-meeting', 'Team', ['2099', 'Privat'], ['Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.'], 'Im Kalender speichern'],
  ];
  const open = async (width, index, theme = 'graphite') => {
    await page.goto(`${origin}/tests/calendar-gap.html?count=6&proposals&theme=${theme}&width=${width}${width < 700 ? '&mobile' : ''}`);
    await page.locator('.li-calendar-options > summary').click();
    await page.getByText(`Terminänderungen prüfen · ${rows.length}`, {exact: true}).click();
    const row = page.locator('.li-draft-row').nth(index);
    const [label, title, line] = rows[index];
    const name = row.locator('strong'), box = await name.boundingBox();
    assert((await name.innerText()) === title, 'The list names ' + label);
    assert(box.width > box.height, `The title of ${label} stays a line: ${box.width} x ${box.height}`);
    assert(box.x - (await row.boundingBox()).x < 8, `The title of ${label} is not indented like a detail`);
    const size = element => getComputedStyle(element).fontSize;
    assert(parseFloat(await name.evaluate(size)) > parseFloat(await row.locator('small').evaluate(size)), label + ' reads title first');
    const below = await row.locator('small').innerText();
    for (const text of line) assert(below.includes(text), `The list of ${label} says: ${text}\n${below}`);
    if (line[0] === 'Die gesamte Serie') assert(!below.includes('2027'), `No single date stands for a whole series\n${below}`);
    if (screenshot && index === 0) await screenshot(`list-${theme}-${width}`);
    await row.click();
    const card = page.locator('section.li-editor');
    await card.waitFor({state: 'visible'});
    return card;
  };
  for (const [width, height] of [[1280, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    for (const [index, [label, , , texts, button]] of rows.entries()) {
      const card = await open(width, index);
      const shown = await card.innerText();
      for (const text of texts) assert(shown.includes(text), `${label} says: ${text}\n${shown}`);
      if (label !== 'cancel-shared') assert(!shown.includes('für die anderen'), label + ' is in a calendar of her own');
      if (label.startsWith('cancel')) assert(!shown.includes('Vorgeschlagen'), 'A cancellation proposes no new event');
      if (label.endsWith('one')) assert(!shown.includes('Wöchentlich'), 'One time of a series is not shown as repeating');
      assert(await card.getByRole('button', {name: button, exact: true}).isVisible(), `${label} asks: ${button}`);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ' fits the width');
      if (screenshot) await screenshot(`${label}-${width}`);
    }
    // The same list and the card with the most to say, in the light theme too.
    await open(width, 0, 'atelier');
    await open(width, 4, 'atelier');
    if (screenshot) await screenshot(`atelier-cancel-shared-${width}`);
  }
  // Allowing one time of a series offers the way back, as her own changes do; nothing else does.
  const back = page.getByRole('button', {name: 'Zurücknehmen', exact: true});
  await page.setViewportSize({width: 1280, height: 900});
  for (const [index, said] of [[0, 'Im Papierkorb'], [1, 'Im Kalender gespeichert']]) {
    const card = await open(1280, index);
    await card.getByRole('button', {name: rows[index][4], exact: true}).click();
    const notice = page.locator('.li-notice[role=status]');
    await notice.filter({hasText: said}).waitFor();
    if (screenshot) await screenshot(`allowed-${rows[index][0]}`);
    await back.click();
    await notice.filter({hasText: 'Änderung zurückgenommen.'}).waitFor();
    assert(!(await card.isVisible()), 'The card that says it is saved is gone after taking it back');
    const calls = JSON.parse(await page.locator('#fixture-log').textContent());
    const undone = calls.find(call => call.path.endsWith('/undo'));
    assert(undone && undone.body.operation_id.endsWith('9100' + (index + 1)) && undone.body.revision === 1, 'Taking back names the proposal: ' + JSON.stringify(undone));
  }
  const series = await open(1280, 3);
  await series.getByRole('button', {name: 'Im Kalender speichern', exact: true}).click();
  await series.getByText('Im Kalender gespeichert', {exact: true}).waitFor();
  assert(!(await back.isVisible()), 'A whole series has no way back here');
  return 'ok';
}
