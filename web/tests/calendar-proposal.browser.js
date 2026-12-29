// The review of her own saving in a connected calendar: what was, what is to be, and saving it.
async (page, screenshot) => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  const origin = 'http://127.0.0.1:18999';
  // list title, the card's words
  const rows = [['Training', ['Bisher', 'Vorgeschlagen', 'Sporthalle']], ['Vereinsabend', ['Vorgeschlagen']]];
  for (const [width, height] of [[1280, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    for (const [index, [title, texts]] of rows.entries()) {
      await page.goto(`${origin}/tests/calendar-gap.html?count=6&proposals&width=${width}${width < 700 ? '&mobile' : ''}`);
      await page.locator('.li-calendar-options > summary').click();
      await page.getByText(`Terminänderungen prüfen · ${rows.length}`, {exact: true}).click();
      const row = page.locator('.li-draft-row').nth(index);
      assert((await row.locator('strong').innerText()) === title, 'The list names ' + title);
      await row.click();
      const card = page.locator('section.li-editor');
      await card.waitFor({state: 'visible'});
      const shown = await card.innerText();
      for (const text of texts) assert(shown.includes(text), `${title} says: ${text}\n${shown}`);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), title + ' fits the width');
      if (screenshot) await screenshot(`${index}-${width}`);
      await card.getByRole('button', {name: 'Im Kalender speichern', exact: true}).click();
      await card.getByText('Im Kalender gespeichert', {exact: true}).waitFor();
    }
  }
  return 'ok';
}
