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
}
