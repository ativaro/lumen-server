async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  await page.clock.install({time:new Date('2027-01-01T12:00:00Z')});
  await page.goto(origin + '/tests/calendar-gap.html?count=6&proposals&expired');
  await page.locator('.li-calendar-options > summary').click();
  const summary = page.locator('summary').filter({hasText:'Terminänderungen prüfen'});
  if (await summary.innerText() !== 'Terminänderungen prüfen · 1') throw Error(await summary.innerText());
  await summary.click();
  const expired = page.locator('.li-draft-row').filter({hasText:'Training'});
  if (!(await expired.innerText()).includes('Abgelaufen')) throw Error('Expired offer still pending');
  await expired.click();
  await page.getByText('Dieser Vorschlag ist abgelaufen. Einen neuen Vorschlag anlegen.').waitFor();
  if (await page.getByRole('button',{name:/Ablehnen|Im Kalender speichern/}).count()) throw Error('Expired action');
  // No reload or user action is needed when a proposal expires with the list open.
  await page.goto(origin + '/tests/calendar-gap.html?count=6&proposals&expiring');
  await page.locator('.li-calendar-options > summary').click();
  if (await summary.innerText() !== 'Terminänderungen prüfen · 2') throw Error('Offer already expired');
  await page.clock.fastForward(6000);
  await page.getByText('Terminänderungen prüfen · 1',{exact:true}).waitFor({timeout:2000});
}
