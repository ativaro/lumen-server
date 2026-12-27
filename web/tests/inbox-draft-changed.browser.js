// The open draft never holds a version it does not show: Lumen, a routine or another device writes on it, and the
// window shows that version before anything goes out. What she typed stays, and so does her signature.
async (page, screenshot) => {
  const assert = (value, reason) => { if (!value) throw Error(reason); };
  const id = '9b294c71-6151-4620-9310-c1a8dbca2e72';
  const base = 'http://127.0.0.1:18670/tests/inbox-chat.html?scenario=draft-lumen&templates&app=inbox&draft=' + id;
  const text = page.getByRole('textbox', {name: 'Nachricht', exact: true});
  const send = page.getByRole('button', {name: 'Senden', exact: true});
  const notice = page.getByRole('alert').filter({hasText: 'Der Entwurf wurde geändert'});
  const bcc = page.locator('.li-recipient-chip[title="fremd@example.test"]');
  const file = page.getByRole('link', {name: 'Vertrag.pdf'});
  const requests = () => page.evaluate(() => JSON.parse(document.querySelector('#fixture-log').textContent));
  const sends = async () => (await requests()).filter(row => row.path.endsWith('/approve'));
  const stored = () => page.evaluate(() => window.storedDraft());
  const count = async word => (await text.innerText()).split(word).length - 1;
  const open = async (extra = '') => { await page.goto(base + extra); await file.waitFor(); await text.waitFor(); };
  const shown = async () => {
    await notice.waitFor({timeout: 8000});
    await bcc.waitFor({timeout: 3000});
    assert(!await file.count(), 'Der herausgenommene Anhang steht noch da');
  };

  // „Senden“ on a draft Lumen has changed: nothing goes out until it is shown.
  await open();
  await page.evaluate(() => window.changeDraft());
  await send.click();
  await shown();
  assert((await text.innerText()).includes('Kurz und knapp.'), 'Der neue Text wird nicht gezeigt');
  assert((await sends()).length === 1 && await send.isVisible(), 'Nach dem ersten Senden ging etwas hinaus');
  if (screenshot) await screenshot('geaendert-1280');
  await send.click();
  await page.getByRole('heading', {name: 'Wird gesendet …'}).waitFor({timeout: 8000});
  await page.getByText('Bcc: fremd@example.test').waitFor({timeout: 3000});
  assert((await sends()).at(-1).body.revision === 2, 'Gesendet wurde eine andere Fassung als die gezeigte');
  assert(!(await requests()).some(row => row.method === 'PUT' && row.body.body.includes('Anbei der Vertrag')), 'Der alte Text wurde zurückgeschrieben');

  // She types into the window that is behind: what she typed stays, the rest is Lumen's, and it saves again.
  await open();
  await page.evaluate(() => window.changeDraft());
  await page.getByRole('textbox', {name: 'Betreff', exact: true}).fill('Vertrag, neu');
  await shown();
  await page.getByText('Entwurf gespeichert').waitFor({timeout: 8000});
  let now = await stored();
  assert(now.subject === 'Vertrag, neu' && now.body === 'Kurz und knapp.' && String(now.recipient_text.bcc).includes('fremd@'), 'Zusammengeführt falsch: ' + JSON.stringify(now));
  await page.getByRole('button', {name: 'Schließen und als Entwurf behalten', exact: true}).click();
  await page.locator('.li-compose').waitFor({state: 'detached', timeout: 8000});

  // The same field on both sides: hers stays, and the notice says so.
  await open();
  await page.evaluate(() => window.changeDraft());
  await text.click();
  await page.keyboard.press('Control+End');
  await page.keyboard.type(' Gruss');
  await shown();
  await page.getByRole('alert').filter({hasText: 'Was du gerade getippt hast, ist geblieben'}).waitFor({timeout: 3000});
  await page.getByText('Entwurf gespeichert').waitFor({timeout: 8000});
  now = await stored();
  assert(now.body.includes('Gruss') && now.body.includes('Anbei der Vertrag'), 'Das Getippte ging verloren: ' + now.body);

  // Closing is also a write that may be behind: the window shows the newer version instead of closing blind, then closes.
  await open();
  await page.evaluate(() => window.changeDraft());
  await page.getByRole('button', {name: 'Entwurf in den Papierkorb', exact: true}).click();
  await shown();
  assert((await stored()).state === 'pending', 'Ein ungesehener Entwurf ging in den Papierkorb');

  // Her permission on a card beside the window: the draft is read again.
  await open();
  await page.evaluate(() => { window.changeDraft(); window.dispatchEvent(new Event('lumen:steps-decided')); });
  await shown();

  // Lumen's answer beside the window: the draft is read again, and an answer about a change is no new text.
  for (const [width, picture] of [[1280, 'antwort-1280'], [390, 'antwort-390']]) {
    await page.setViewportSize({width, height: width < 600 ? 780 : 800});
    await open('&chat-edits' + (width < 600 ? '&width=360' : ''));
    await page.getByRole('button', {name: 'Mit Lumen', exact: true}).click();
    await page.getByRole('button', {name: 'Kürzer formulieren', exact: true}).click();
    await page.getByText('Lea braucht bis Freitag').waitFor({timeout: 10000});
    if (width < 600) await page.getByRole('button', {name: 'Inhalt', exact: true}).click();
    await shown();
    assert(!await page.getByRole('button', {name: 'In Nachricht übernehmen'}).count(), '„In Nachricht übernehmen“ nach einer Änderung von Lumen');
    if (screenshot) await screenshot(picture);
  }
  await page.setViewportSize({width: 1280, height: 800});

  // Taking a plain answer over keeps the signature, once.
  await open();
  await page.getByRole('button', {name: 'Mit Lumen', exact: true}).click();
  await page.getByRole('button', {name: 'Freundlicher formulieren', exact: true}).click();
  await page.getByRole('button', {name: 'In Nachricht übernehmen', exact: true}).click({timeout: 10000});
  await page.getByText('Entwurf gespeichert').waitFor({timeout: 8000});
  assert((await text.innerText()).includes('Lea braucht bis Freitag') && await count('Nordlicht') === 1, 'Signatur beim Übernehmen: ' + await text.innerText());
  assert(!await notice.count(), 'Das eigene Speichern gilt als fremde Änderung');

  // „Als Antwort bearbeiten“: Lumen's answer with the signature of the reply under it.
  await page.goto('http://127.0.0.1:18670/tests/inbox-chat.html?scenario=reply&templates&direct=1');
  await page.getByRole('button', {name: 'Mit Lumen besprechen'}).click();
  await page.getByRole('button', {name: 'Antwort vorbereiten', exact: true}).click();
  await page.getByRole('button', {name: 'Als Antwort bearbeiten', exact: true}).click({timeout: 10000});
  await text.waitFor();
  await page.waitForTimeout(500);
  assert((await text.innerText()).includes('Lea braucht bis Freitag') && await count('Nordlicht') === 1, 'Signatur in der Antwort: ' + await text.innerText());
  assert(!(await sends()).length, 'Es wurde etwas gesendet');
}
