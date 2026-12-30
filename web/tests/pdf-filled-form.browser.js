async page => {
  // A PDF form that was filled in elsewhere shows its values in Lumen's reader, and so does what someone marked in it:
  // both are annotations of the page, not part of its text. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(15000);
  // As in a browser of some months ago, which lacks what the newest one brings: in the page and in the worker that reads the PDF.
  const older = 'delete Map.prototype.getOrInsertComputed; delete WeakMap.prototype.getOrInsertComputed;\n';
  let rewritten = 0;
  await page.addInitScript(older);
  // Only the worker itself: what hands the page its address (?url) runs in the page, after the page has brought its own.
  await page.route(url => /pdf\.worker.*\.m?js$/.test(url.pathname) && url.search !== '?url', async route => {
    const got = await route.fetch();
    rewritten++;
    await route.fulfill({ response: got, body: older + await got.text() });
  });
  const me = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const job = { id: 'c432b55d-1de9-4bd0-bd0a-fa2bc06b0739', title: 'Antrag', kind: 'compose_pdf', state: 'completed', result: null, error: null, created: '2026-01-01T00:00:00Z', revision: 1, generation: 1, original_url: '/api/translate/pdf/c432b55d-1de9-4bd0-bd0a-fa2bc06b0739/original', result_url: '' };
  const stream = (head, body) => `<<${head}/Length ${body.length}>>stream\n${body}\nendstream`;
  const objects = [
    '<</Type/Catalog/Pages 2 0 R/AcroForm<</Fields[5 0 R]>>>>',
    '<</Type/Pages/Kids[3 0 R]/Count 1>>',
    '<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Resources<<>>/Contents 4 0 R/Annots[5 0 R 7 0 R]>>',
    stream('', '0.8 g 0 0 200 20 re f'),
    '<</Type/Annot/Subtype/Widget/FT/Tx/T(name)/V(Vogelsang)/F 4/Rect[20 140 180 180]/P 3 0 R/AP<</N 6 0 R>>>>',
    stream('/Type/XObject/Subtype/Form/BBox[0 0 160 40]/Resources<<>>', '0 g 0 0 160 40 re f'),
    '<</Type/Annot/Subtype/Highlight/F 4/Rect[20 60 180 100]/QuadPoints[20 100 180 100 20 60 180 60]/C[1 0 0]/P 3 0 R/AP<</N 8 0 R>>>>',
    stream('/Type/XObject/Subtype/Form/BBox[0 0 160 40]/Resources<<>>', '1 0 0 rg 0 0 160 40 re f'),
  ];
  let pdf = '%PDF-1.4\n';
  const places = objects.map((body, at) => { const place = pdf.length; pdf += `${at + 1} 0 obj\n${body}\nendobj\n`; return place; });
  const table = pdf.length;
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${places.map(place => String(place).padStart(10, '0') + ' 00000 n \n').join('')}trailer\n<</Size ${objects.length + 1}/Root 1 0 R>>\nstartxref\n${table}\n%%EOF`;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: me, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/translate/pdf') return send([job]);
    if (path === '/api/translate/pdf/' + job.id) return send(job);
    if (path === job.original_url) return route.fulfill({ contentType: 'application/pdf', body: pdf });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({ items: [], next: null });
  });
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(origin + '/?app=translate');
  await page.getByRole('button', { name: 'PDF-Dokument', exact: true }).click();
  await page.getByLabel('Dokumentauftrag auswählen').selectOption(job.id);
  // The colour of the page at a point given in the PDF's own measure, from the bottom left.
  const colour = (x, y) => page.locator('canvas').first().evaluate((canvas, [x, y]) => {
    const at = canvas.getContext('2d').getImageData(Math.round(x / 200 * canvas.width), Math.round((1 - y / 200) * canvas.height), 1, 1).data;
    return [...at.slice(0, 3)];
  }, [x, y]);
  await page.locator('canvas').first().waitFor();
  let ground;
  for (let turn = 0; turn < 100; turn++) { ground = await colour(100, 10); if (ground[0] > 150 && ground[0] < 230) break; await page.waitForTimeout(100); }
  assert(ground[0] > 150 && ground[0] < 230, 'The page itself was not drawn: ' + ground);
  await page.waitForTimeout(300);
  const field = await colour(100, 160), mark = await colour(100, 80), empty = await colour(100, 120);
  assert(Math.max(...field) < 60, 'The value of the filled field is missing: ' + field);
  assert(mark[0] > 200 && mark[1] < 80 && mark[2] < 80, 'What someone marked in the PDF is missing: ' + mark);
  assert(Math.min(...empty) > 240, 'Something stands where nothing is: ' + empty);
  assert(rewritten, 'The worker was not made older');
  assert(!errors.length, errors.join('\n'));
}
