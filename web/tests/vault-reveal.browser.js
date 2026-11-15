async page => {
  const checks = [], errors = [];
  const check = (ok, label) => {checks.push({label, passed: !!ok}); if (!ok) throw Error(label);};
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback fixture required');
  page.on('pageerror', () => errors.push('pageerror'));
  try {
    await page.goto(origin + '/tests/vault-reveal.html');
    const password = page.getByLabel('Passwort / Token', {exact: true});
    const code = page.getByLabel('Zusatzcode', {exact: true});
    const click = async locator => {await locator.dispatchEvent('click'); await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));};
    const show = field => field.locator('..').getByRole('button', {name: 'Wert anzeigen', exact: true});
    const fixture = async (method, value) => {const result = await page.evaluate(({method, value}) => window.vaultRevealFixture[method](value), {method, value}); await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))); return result;};
    await password.waitFor();
    check(await page.evaluate(() => window.vaultRevealFixture.masked()), 'Initial field masked');
    await page.screenshot({path: 'output/playwright/vault-reveal-masked.png'});
    await click(show(password));
    check(await password.getAttribute('type') === 'text' && await fixture('matches'), 'Explicit reveal shows original');
    await page.waitForTimeout(6000);
    await click(password.locator('..').getByRole('button', {name: 'Kopieren: Passwort / Token', exact: true}));
    await page.waitForTimeout(2500);
    check(await password.getAttribute('type') === 'text', 'Reveal lasts until deadline');
    await page.waitForTimeout(1800);
    check(await password.getAttribute('type') === 'password' && await fixture('masked'), 'Ten-second expiry remasks field; copy does not extend');
    check((await fixture('results')).copies === 1 && (await fixture('results')).saves === 0, 'Copy remains separate from save');

    await click(show(password)); await page.waitForTimeout(4000); await click(show(code));
    await page.waitForTimeout(6200);
    check(await password.getAttribute('type') === 'password' && await code.getAttribute('type') === 'text', 'Each secret has its own deadline');
    await page.waitForTimeout(4200);
    check(await code.getAttribute('type') === 'password', 'Second secret also expires');

    await fixture('defer'); await click(show(password));
    check(await fixture('pending'), 'Synthetic field read held');
    await click(show(password)); await fixture('release');
    check(await password.getAttribute('type') === 'password' && await fixture('masked'), 'Manual hide rejects late field result');
    await fixture('defer'); await click(show(password)); await fixture('select', 'b'); await fixture('release');
    check(await password.getAttribute('type') === 'password' && await fixture('masked'), 'Entry switch rejects late field result');
    const copied = (await fixture('results')).copies;
    await fixture('defer'); await click(password.locator('..').getByRole('button', {name: 'Kopieren: Passwort / Token', exact: true}));
    check(await fixture('pending'), 'Synthetic copy read held');
    await fixture('select', 'a'); await fixture('release');
    check((await fixture('results')).copies === copied, 'Entry switch keeps a late secret out of the clipboard');
    await fixture('defer'); await click(show(password)); await fixture('rekey'); await fixture('release');
    check(await password.getAttribute('type') === 'password' && await fixture('masked'), 'React key change rejects late field result');
    await fixture('defer'); await click(show(password)); await fixture('lock'); await fixture('release');
    check(await password.count() === 0, 'Locked view stays unmounted after late response');
    await fixture('unlock');
    check(await fixture('masked'), 'New mount stays masked');
    await click(show(password)); await fixture('lock'); await page.waitForTimeout(11000); await fixture('unlock');
    check(await fixture('masked'), 'Unmount discards active reveal timer');

    await click(page.getByRole('button', {name: 'Bearbeiten', exact: true}));
    await fixture('draft'); await click(show(password)); await page.waitForTimeout(10300);
    check(await password.getAttribute('type') === 'password' && await fixture('hasDraft'), 'Expiry hides editing draft without deleting it');
    await click(page.getByRole('button', {name: 'Verschlüsselt speichern', exact: true}));
    check((await fixture('results')).savedDraft, 'Editing draft reaches explicit save unchanged');
    check(errors.length === 0, 'No page errors');
    return {passed: true, checks, synthetic: true, actualVaultOpened: false, realClipboardUsed: false};
  } catch (error) {
    // No DOM snapshots, field values, worker payloads or credential-bearing errors in results.
    return {passed: false, checks, failed: checks.find(c => !c.passed)?.label || 'Fixture execution failed', synthetic: true};
  }
}
