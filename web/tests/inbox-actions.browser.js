async page => {
  const assert = (value, reason) => { if (!value) throw Error(reason); };
  const base = 'http://127.0.0.1:18670/tests/inbox-chat.html?scenario=actions&direct=1';
  const inspect = () => page.evaluate(() => ({
    inline: !!document.querySelector('.li-compose-inline'),
    originalCollapsed: !document.querySelector('.li-original')?.open,
    recipients: document.querySelectorAll('.li-compose-to .li-recipient-chip').length,
    body: document.querySelector('.li-mail-rich')?.textContent,
    forwarded: !!document.querySelector('.li-forwarded'),
    area: document.querySelector('.inbox-app')?.getAttribute('data-view'),
    requests: JSON.parse(document.getElementById('fixture-log').textContent),
  }));
  const more = page.locator('.li-actions-end summary'), others = page.locator('.li-split summary');
  await page.goto(base);
  await others.click();
  await page.getByRole('button', {name:'Weiterleiten',exact:true}).click();
  await page.getByRole('textbox', {name:'Nachricht',exact:true}).waitFor({state:'visible'});
  let state = await inspect();
  assert(state.inline && state.originalCollapsed && !state.body.trim() && state.forwarded, 'Forward uses the rich inline composer with a separate preserved original');
  assert(!state.recipients, 'Forward must not silently use the original sender as recipient');
  await page.getByRole('button', {name:'Schließen und als Entwurf behalten',exact:true}).click();
  await others.waitFor({state:'visible'});
  assert((await inspect()).requests.some(r => r.path === '/api/inbox/drafts' && r.method === 'POST'), 'Closing preserves the forward as a draft');
  await more.click();
  await page.locator('.li-message-actions').getByRole('button', {name:'Spam',exact:true}).click();
  await page.getByRole('button', {name:'Weitere Ordner',exact:true}).click();
  await page.locator('.li-mailboxes').getByRole('button', {name:'Spam',exact:true}).click();
  await page.locator('.li-message-open').first().click();
  await more.click();
  await page.getByRole('button', {name:'Kein Spam',exact:true}).click();
  state = await inspect();
  const moves = state.requests.filter(r => r.path === '/api/inbox/messages/actions' && r.body?.action === 'move');
  assert(moves.length === 2 && moves[0].body.destination === 'Spam' && moves[1].body.destination === 'INBOX', 'Spam and Not spam use the existing reversible move contract');
  assert(!state.requests.some(r => r.path.endsWith('/approve')), 'Forward was never sent');

  await page.goto(base.replace('&direct=1',''));
  await page.locator('.li-pick input').nth(0).check();
  await page.locator('.li-pick input').nth(1).check();
  await page.locator('.li-selection').getByRole('button', {name:'Spam',exact:true}).click();
  state = await inspect();
  assert(state.requests.some(r => r.path === '/api/inbox/messages/actions' && r.body?.destination === 'Spam' && r.body.messages.length === 2), 'Bulk spam acts only on the selected messages');

  await page.goto(base + '&no-spam=1');
  await more.click();
  await page.getByRole('button', {name:'Spam einrichten',exact:true}).click();
  assert((await inspect()).area === 'accounts', 'Unconfigured spam folder links to Accounts without moving anything');
  await page.goto(base + '&readonly=1');
  const spam = page.locator('.li-message-actions').getByRole('button', {name:'Spam',exact:true});
  await more.click();
  await spam.waitFor({state:'visible'});
  assert(!await spam.isEnabled(), 'Read-only users cannot move mail');
  // An older short analysis whose model takes nothing for now says why.
  await page.goto(base + '&analysis=1');
  await page.getByRole('button', {name:'Mit Lumen besprechen',exact:true}).click();
  await page.getByText('Frühere Kurzanalysen').click({timeout:5000});
  const why = await page.locator('.li-analysis .provider-note').textContent({timeout:5000}).catch(()=>'');
  assert(why.includes('Wartet auf das Modell. Nächster Versuch:') && why.includes('Overloaded'), 'A waiting analysis says why: ' + why);
  return {forward_inline:true,draft_preserved:true,spam_roundtrip:true,bulk:true,setup_link:true,readonly:true,no_send:true};
}
