async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const job = {id:'c432b55d-1de9-4bd0-bd0a-fa2bc06b0739',title:'Lumen Compose PDF',kind:'compose_pdf',state:'queued',result:null,error:null,created:new Date().toISOString(),revision:1,generation:1,original_url:'/api/translate/pdf/c432b55d-1de9-4bd0-bd0a-fa2bc06b0739/original',result_url:null,layout:null};
  const old = {...job,id:'332cba33-a6b2-4f31-8cdd-d6ca872b8b4d',state:'completed',created:'2026-01-01T00:00:00Z'};
  const results = [];
  page.setDefaultTimeout(8000);
  for (const snapshot of [[], [old]]) {
    await page.unrouteAll({behavior:'wait'});
    const history = [];
    let released = false, posts = 0;
    await page.route('**/api/**', route => {
      const url = new URL(route.request().url()), method = route.request().method();
      if (url.pathname === '/api/me') return route.fulfill({json:{user:{id:'7846b4f2-a7e5-4808-8a1d-96ff5d14826d',name:'Lumen Review',email:'review@fixture.invalid',admin:false,csrf:'synthetic',desktop_app:'compose',capabilities:['translate']},can_create:true}});
      if (url.pathname === '/api/translate/pdf' && method === 'GET') {
        if (released) return route.fulfill({json:snapshot});
        history.push(route); return;
      }
      if (url.pathname === '/api/translate/pdf' && method === 'POST') { posts++; return route.fulfill({json:job}); }
      if (url.pathname === '/api/translate/pdf/' + job.id) return route.fulfill({json:job});
      if (url.pathname.endsWith('/original')) return route.fulfill({contentType:'application/pdf',body:'%PDF-1.4\n%%EOF'});
      return route.fulfill({json:[]});
    });
    await page.goto(origin + '/?app=translate&presentation=desktop');
    await page.getByRole('heading',{name:'Lumen Compose',exact:true}).waitFor();
    assert(history.length === 0, 'Text mode unnecessarily loaded PDF history');
    await page.getByRole('button',{name:'PDF-Dokument',exact:true}).click();
    await page.getByLabel('PDF auswählen',{exact:true}).setInputFiles({name:'Fixture.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n%%EOF')});
    await page.getByRole('button',{name:'Mit Lumen bearbeiten',exact:true}).click();
    await page.locator('.compose-pdf-status').getByText('Wartet',{exact:true}).waitFor();
    assert(history.length, 'Initial history was not delayed');
    released = true;
    await Promise.all(history.map(route => route.fulfill({json:snapshot})));
    await page.waitForFunction(count => document.querySelector('.compose-pdf-history select')?.options.length === count, snapshot.length + 1);
    assert(await page.getByLabel('Dokumentauftrag auswählen').inputValue() === job.id, 'History replaced the new job');
    assert(await page.locator('.compose-pdf-status').getByRole('button',{name:'Abbrechen',exact:true}).isVisible(), 'New job lost its controls');
    assert(await page.getByLabel('PDF auswählen',{exact:true}).isDisabled(), 'Second upload allowed while current job is active');
    assert(posts === 1, 'Unexpected duplicate submission');
    await page.getByRole('button',{name:'Text',exact:true}).click();
    await page.getByRole('button',{name:'PDF-Dokument',exact:true}).click();
    assert(await page.getByLabel('Dokumentauftrag auswählen').inputValue() === job.id, 'Switching formats discarded the PDF job');
    // A PDF translation whose model does not answer says why it waits.
    const running = {...job, state:'running', result:'PDF: Textabschnitt 1 von 1 …',
      engine_trace:{provider:{state:'waiting', until:new Date(Date.now() + 120000).toISOString(), quote:'Overloaded'}}};
    await page.route('**/api/translate/pdf/' + job.id, route => route.fulfill({json:running}));
    const note = page.locator('.compose-pdf-work .provider-note');
    await note.getByText('Der Modellanbieter schreibt: „Overloaded“', {exact:false}).waitFor();
    assert((await note.innerText()).includes('Wartet auf das Modell. Nächster Versuch:'), 'No reason and next attempt: ' + await note.innerText());
    await page.screenshot({path:'output/playwright/compose-pdf-waits.png', fullPage:true, animations:'disabled'});
    results.push({oldRows:snapshot.length,selected:job.id,posts});
  }
  return {passed:true,apiMocked:true,results};
}
