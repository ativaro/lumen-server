// Run in the synthetic loopback fixture through an existing Playwright CLI session.
const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, session = process.env.LUMEN_BROWSER_SESSION;
if (!cli || !session) throw Error('Playwright CLI and disposable test session required');
const code = String.raw`async page => {
  if (!/^http:\/\/(?:127\.0\.0\.1|localhost):\d+\//.test(page.url())) throw Error('Loopback required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const requests = [], errors = [];
  let denied = false;
  page.on('pageerror', error => errors.push(error.message));
  await page.unroute('**/api/photos/*/thumbnail?*');
  await page.route('**/api/photos/*/thumbnail?*', async route => {
    requests.push(route.request().url());
    await route.fulfill(denied ? { status: 403, body: 'Access revoked' } : {
      contentType: 'image/svg+xml', headers: { 'Cache-Control': 'private, no-store' },
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="72"><rect width="96" height="72" fill="#79bbaa"/></svg>',
    });
  });
  await page.addInitScript(() => {
    const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
    window.__photoURLs = new Set();
    URL.createObjectURL = blob => { const url = create(blob); window.__photoURLs.add(url); return url; };
    URL.revokeObjectURL = url => { window.__photoURLs.delete(url); revoke(url); };
  });
  const firstLoads = () => requests.filter(url => new URL(url).pathname === '/api/photos/1/thumbnail').length;
  const decoded = () => page.waitForFunction(() => document.querySelector('#photo-1 img')?.naturalWidth > 0);
  await page.setViewportSize({ width: 1200, height: 800 });
  await page.goto(new URL('/tests/photo-previews.html?mode=scroll', page.url()).href);
  await decoded();
  await page.waitForFunction(() => [...document.querySelectorAll('.photos-card')].every(card => card.querySelector('img')?.naturalWidth > 0));
  const loaded = await page.locator('.photos-card').evaluateAll(cards => cards.map(card => card.id.slice('photo-'.length)));
  const initialCounts = new Map(loaded.map(id => [id, requests.filter(url => new URL(url).pathname === '/api/photos/' + id + '/thumbnail').length]));
  const before = firstLoads();
  assert(before === 1, 'First preview requested once');
  await page.evaluate(() => scrollTo(0, 3500));
  await page.waitForFunction(() => !document.querySelector('#photo-1'));
  await page.waitForFunction(() => [...document.querySelectorAll('.photos-card img')].some(img => img.naturalWidth > 0));
  await page.evaluate(() => scrollTo(0, 0));
  await decoded();
  const after = firstLoads(), total = requests.length;
  assert(after === before, 'Scrolling back requested the same preview again');
  for (const id of loaded) assert(requests.filter(url => new URL(url).pathname === '/api/photos/' + id + '/thumbnail').length === initialCounts.get(id), 'Reloaded cached photo ' + id);
  assert(await page.locator('.photos-card').count() < 120, 'Virtualization must remain active');
  assert(await page.locator('#photo-1 strong').evaluate(label => {
    const r = label.getBoundingClientRect(), top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return top === label || label.contains(top);
  }), 'Decoded thumbnail covers its filename');

  const previousURL = await page.locator('#photo-1 img').getAttribute('src');
  await page.getByRole('button', { name: 'Fixture: account', exact: true }).click();
  await page.waitForFunction(url => {
    const img = document.querySelector('#photo-1 img');
    return img?.naturalWidth > 0 && img.src !== url && !window.__photoURLs.has(url);
  }, previousURL);
  assert(firstLoads() === after + 1, 'Account switch reused protected previews');

  await page.getByRole('button', { name: 'Fixture: unmount', exact: true }).click();
  await page.waitForFunction(() => window.__photoURLs.size === 0);
  await page.getByRole('button', { name: 'Fixture: unmount', exact: true }).click();
  await decoded();
  assert(firstLoads() === after + 2, 'App switch retained protected photo bytes');

  await page.getByRole('button', { name: 'Fixture: reload', exact: true }).click();
  await page.waitForFunction(count => window.__photos.reads.filter(r => r.path === '/api/photos').length >= count, 2);
  await decoded();
  assert(firstLoads() === after + 3, 'Server revision failed to invalidate previews');
  assert((await page.evaluate(() => window.__photos.posts.length)) === 0, 'Unexpected data mutation');
  assert((await page.evaluate(() => localStorage.length + sessionStorage.length)) === 0, 'Images must not enter persistent storage');

  denied = true;
  await page.getByRole('button', { name: 'Fixture: reload', exact: true }).click();
  await page.waitForFunction(() => document.querySelectorAll('.photos-card').length === 0 && window.__photoURLs.size === 0);
  await page.getByRole('alert').filter({ hasText: 'Der Zugriff auf diese Fotos wurde verweigert.' }).waitFor();
  assert(errors.length === 0, 'Browser errors: ' + errors.join(', '));
  return { passed: true, firstPhotoBefore: before, firstPhotoAfter: after, reusedThumbnails: loaded.length, scrollImageRequests: total,
    accountFresh: true, unmountCleared: true, revisionFresh: true, deniedCleared: true, persistentImages: false, errors };
}`;
const output = execFileSync(cli, ['--session', session, 'run-code', code], { encoding: 'utf8' });
process.stdout.write(output);
if (!output.includes('"passed":true')) process.exitCode = 1;
