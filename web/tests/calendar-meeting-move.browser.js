async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  await page.setViewportSize({width:1280,height:900});
  await page.goto(origin + '/tests/calendar-gap.html?meeting&count=1');
  await page.getByRole('button', {name:'Nächster Tag'}).click();
  const event = page.locator('.li-time-event').filter({hasText:'Termin 0'});
  await event.dragTo(page.locator('.li-time-day'), {targetPosition:{x:100,y:12*64+5}});
  const notice = page.locator('.li-notice[role=status]');
  await notice.waitFor();
  if (!(await notice.innerText()).includes('Die Besprechung im Chat wurde für alle verschoben.'))
    throw Error('Missing shared move after dropping: ' + await notice.innerText());
  if (screenshot) await screenshot('meeting-moved');
  await notice.getByRole('button', {name:'Zurücknehmen'}).click();
  await notice.filter({hasText:'Änderung zurückgenommen.'}).waitFor();
  const writes = JSON.parse(await page.locator('#fixture-log').textContent()).filter(call => call.method === 'PUT');
  if (writes.length !== 2 || new Date(writes[0].body.start).getHours() !== 12 || new Date(writes[1].body.start).getHours() !== 10)
    throw Error('Move and undo must save the new and then the original time');
  const check = (value, message) => { if (!value) throw Error(message); };
  // The meeting's entry names its chat and does not say that it stands in none.
  await event.click();
  const chat = page.locator('.lk-in');
  await chat.getByText('Gruppe Planungsrunde', {exact:false}).waitFor();
  check(!(await chat.innerText()).includes('Noch in keinem Chat'), 'A meeting that stands in no chat: ' + await chat.innerText());
  // Moving the start moves the end with it, also for a meeting.
  const begins = page.getByLabel('Beginn', {exact:true}), ends = page.getByLabel('Ende', {exact:true});
  await begins.fill('2030-03-05T14:00');
  check(await ends.inputValue() === '2030-03-05T15:00', 'The meeting lost its length: ' + await ends.inputValue());
  await page.goto(origin + '/tests/calendar-gap.html?count=1');
  await page.getByRole('button', {name:'Neuer Termin', exact:true}).click();
  await begins.fill('2030-03-05T14:00');
  await ends.fill('2030-03-05T15:30');
  await begins.fill('2030-03-07T09:15');
  check(await ends.inputValue() === '2030-03-07T10:45', 'The end stayed behind: ' + await ends.inputValue());
  await ends.fill('2030-03-07T08:00');
  const late = page.getByText('Das Ende muss nach dem Beginn liegen.', {exact:true});
  await late.waitFor();
  await page.getByText('Dauer & Zeitzone', {exact:true}).click();
  check(await page.getByLabel('Dauer in Minuten').evaluate(e => e.validity.valid), 'The duration complains instead of the end');
  check(!await ends.evaluate(e => e.validity.valid), 'An end before the start would be saved');
  if (screenshot) await screenshot('end-before-start');
  // All day: the number of days stays.
  await ends.fill('2030-03-07T10:00');
  await late.waitFor({state:'detached'});
  await page.getByRole('checkbox', {name:'Ganztägig'}).check();
  const last = page.getByLabel('Letzter Tag', {exact:true});
  await last.fill('2030-03-09');
  await begins.fill('2030-03-20');
  check(await last.inputValue() === '2030-03-22', 'The last day stayed behind: ' + await last.inputValue());
  await last.fill('2030-03-01');
  await page.getByText('Der letzte Tag liegt vor dem Beginn.', {exact:true}).waitFor();
  // A series: moving the start of the whole series takes the end along; how it repeats stays.
  await page.goto(origin + '/tests/calendar-gap.html?series&today&count=1');
  await page.locator('.li-event').getByRole('button', {name:'Synthetische Wochenserie'}).first().click();
  await page.getByLabel('Änderungen gelten für').selectOption('all');
  const day = (await begins.inputValue()).slice(0, 11);
  await begins.fill(day + '14:00');
  check(await ends.inputValue() === day + '15:00', 'The series lost its length: ' + await ends.inputValue());
  await page.getByRole('button', {name:'Termin speichern'}).click();
  await page.getByText('Termin gespeichert.').waitFor();
  // The whole series is saved as the one appointment it is.
  const saved = JSON.parse(await page.locator('#fixture-log').textContent()).find(call => call.method === 'PUT').body;
  check(new Date(saved.end) - new Date(saved.start) === 3600000 && new Date(saved.start).getHours() === 14 &&
    saved.repeat === 'weekly' && saved.recurrence.count === 4 && saved.recurrence.interval === 1, 'Saved series: ' + JSON.stringify(saved));
  // An appointment without a length, as a linked calendar may send it: opening it is no mistake of hers.
  for (const name of ['Termin 2', 'Termin 0']) { // one she only reads, one she may change
    await page.goto(origin + '/tests/calendar-gap.html?zero&count=3');
    await page.locator(`.li-day[aria-label*="${name}"]`).click();
    await page.locator('.li-event').getByRole('button', {name}).first().click();
    await begins.waitFor();
    check(await begins.inputValue() === await ends.inputValue(), 'Not an appointment without a length');
    check(!await late.count() && await ends.evaluate(e => !e.validity.customError), name + ': a complaint before anything was changed');
  }
  // The same calendar editor in all three scopes, including somebody else's personal copy.
  for (const [lang, theme] of [['de','glass'], ['en','atelier']]) {
    await page.evaluate(language => localStorage.setItem('lumen-language', language), lang);
    for (const width of [1440,390]) {
      await page.setViewportSize({width,height:width===390?780:900});
      for (const personal of [false,true]) {
        await page.goto(origin + '/tests/calendar-gap.html?series&meeting&count=1&theme='+theme+'&width='+width+
          (width===390?'&mobile':'')+(personal?'&personal':''));
        await page.getByRole('button', {name:lang==='de'?'Nächster Tag':'Next day'}).click();
        await page.locator('.li-time-event').filter({hasText:'Synthetische Wochenserie'}).first().click();
        const scope = page.getByLabel(lang==='de'?'Änderungen gelten für':'Changes apply to');
        const stays = lang==='de'?'bleiben bei dir':'only affect your calendar';
        const moves = lang==='de'?'zieht mit um':'moves along';
        for (const value of ['following','all','one']) {
          await scope.selectOption(value);
          const shared = !personal && value==='one';
          const word = page.locator('.li-notice').filter({hasText:shared ? moves : stays});
          await word.waitFor({timeout:3000});
          check(!(await word.innerText()).includes(shared ? stays : moves), 'Contradictory meeting hint');
          check(await word.evaluate(el=>el.scrollWidth<=el.clientWidth), 'Meeting hint clipped');
          if (shared) {
            await word.scrollIntoViewIfNeeded();
            await screenshot?.('series-'+lang+'-'+width);
            // A zone is free text. Do not promise a shared time while it is incomplete.
            await page.getByText(lang==='de'?'Dauer & Zeitzone':'Duration & time zone',{exact:true}).click();
            await page.locator('input[list="calendar-timezones"]').fill('Europe/');
            await page.locator('.li-notice').filter({hasText:stays}).waitFor({timeout:3000});
          }
        }
      }
    }
  }
}
