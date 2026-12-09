async (page, output = 'output/playwright/ui-craft') => {
  const origin = 'http://127.0.0.1:18821/tests/ui-craft.html';
  const result = {errors: [], english: []};
  page.on('pageerror', error => result.errors.push(error.message));
  await page.goto(origin + '?app=code&data=worst');
  await page.setViewportSize({width: 320, height: 900});
  await page.locator('.lc-row-text').first().waitFor();
  result.code = await page.locator('.lc-row').first().evaluate(e => {
    const text = e.querySelector('.lc-row-text'), title = text.querySelector('strong');
    return {rowWidth: e.getBoundingClientRect().width, titleColumn: text.getBoundingClientRect().width,
      titleHeight: title.getBoundingClientRect().height, text: title.textContent,
      actions: [...e.querySelectorAll('button')].map(b => ({label: b.getAttribute('aria-label'), width: b.getBoundingClientRect().width}))};
  });
  if(result.code.titleColumn<180 || await page.locator('.lc-row').first().evaluate(e=>e.getBoundingClientRect().height)>600)throw Error('Long Code entry no longer fits a narrow row');
  const description=page.getByRole('button',{name:/^Beschreibung anzeigen:/}).first();
  await description.click();await page.locator('.lc-selection[open]').waitFor();
  result.description=await page.locator('.lc-selection p').innerText();
  if(result.description.length!==2000)throw Error('Description preview lost the complete text');
  await page.keyboard.press('Escape');
  if(await page.locator('.lc-selection').evaluate(e=>e.open)||!await description.evaluate(e=>e===document.activeElement))throw Error('Description dialog did not dismiss and return focus');
  await page.locator('.lc-row').first().scrollIntoViewIfNeeded();
  await page.locator('#ui-craft-controls').evaluate(e => {e.style.visibility = 'hidden';});
  await page.screenshot({path: output + '/code-row-320.png'});
  await page.goto(origin + '?app=backups&data=one');
  await page.getByRole('heading', {name: 'Lumen Sicherungen'}).waitFor();
  await page.waitForTimeout(250);
  result.backupSingle = await page.locator('main').innerText();
  if(!result.backupSingle.includes('1 Gerätesicherung')||!result.backupSingle.includes('1 Sicherungsstand')||/1 (Stände|Sicherungsstände|Gerätesicherungen)/.test(result.backupSingle))throw Error('Backup singular labels regressed');
  await page.goto(origin+'?app=backups&data=one&lang=en');
  await page.waitForFunction(()=>document.querySelector('main')?.textContent.includes('1 backup snapshot'));
  result.backupSingleEnglish=await page.locator('main').innerText();
  if(!result.backupSingleEnglish.includes('1 snapshot')||!result.backupSingleEnglish.includes('1 device backup')||result.backupSingleEnglish.includes('1 Generation'))throw Error('Backup singular translation lost its context');
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(origin + '?app=projects&data=demo');
  const key = page.locator('.panorama-apps button:visible').first();
  await key.focus(); await page.keyboard.down('Space'); await page.waitForTimeout(140);
  result.keyboard = await key.evaluate(e => ({active: e.matches(':active'), transform: getComputedStyle(e).transform, transition: getComputedStyle(e).transition,duration:getComputedStyle(e).transitionDuration}));
  if(result.keyboard.transform!=='none'||result.keyboard.duration.split(',').some(x=>parseFloat(x)>0))throw Error('Keyboard navigation animates');
  await page.keyboard.up('Space');
  await page.goto(origin + '?app=projects&data=worst&person=2');
  result.monogram = await page.locator('.account-menu summary').innerText();
  if(!result.monogram.includes('👩🏽‍💻'))throw Error('Avatar split a grapheme');
  await page.goto(origin + '?app=note&data=worst');
  await page.getByRole('button', {name: /王秀英 · Unterlagen/}).first().click();
  await page.waitForTimeout(150);
  result.readOnlyNote = await page.evaluate(() => [...document.querySelectorAll('main [contenteditable]')].filter(e => e.getBoundingClientRect().width).map(e => e.getAttribute('contenteditable')));
  for (const view of ['projects', 'code', 'files', 'note', 'backups']) {
    await page.goto(origin + '?app=' + view + '&data=worst&lang=en');
    await page.locator('.shell').waitFor(); await page.waitForTimeout(300);
    await page.setViewportSize({width: 320, height: 900});
    result.english.push(await page.evaluate(view => ({view, width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
      mainScripts: document.querySelectorAll('main script').length, language: localStorage.getItem('lumen-language')}), view));
  }
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'?app=code&data=demo');await page.locator('.lc-row').first().waitFor();
  await page.evaluate(()=>{
    const original=window.fetch.bind(window),rows=window.__lumenUiCraft.entries;
    const control=window.__uiCraftActions={writes:[],listings:0,delay:null,waiting:false,finished:false};
    const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
    window.fetch=async(input,options={})=>{
      const url=new URL(typeof input==='string'?input:input.url,location.href),method=options.method||'GET';
      if(url.pathname==='/api/code-library'&&method==='GET'){control.listings++;return json({items:rows.filter(row=>row.archived===(url.searchParams.get('archived')==='true')),next:null});}
      const match=url.pathname.match(/^\/api\/code-library\/([^/]+)$/);
      if(!match)return original(input,options);
      const row=rows.find(row=>row.id===match[1]);if(!row)return json({detail:'Nicht gefunden'},404);
      if(method==='GET'){
        const snapshot=structuredClone(row);
        if(control.delay===row.id){control.waiting=true;control.finished=false;await new Promise(resolve=>{control.release=resolve;});control.delay=null;control.finished=true;}
        return json(snapshot);
      }
      if(method==='PUT'){
        const body=JSON.parse(options.body);control.writes.push({revision:body.revision,csrf:!!new Headers(options.headers).get('X-Lumen-CSRF')});
        if(body.revision!==row.revision)return json({detail:'Eintrag inzwischen geändert. Bitte neu laden.'},409);
        Object.assign(row,body,{revision:row.revision+1});return json(row);
      }
      return json({detail:'Nur synthetische UI-Aktionen'},409);
    };
  });
  const firstRow=page.locator('.lc-row').first();
  await firstRow.getByRole('button',{name:/^Favorit entfernen:/}).click();
  await firstRow.getByRole('button',{name:/^Als Favorit:/}).waitFor();
  await firstRow.getByRole('button',{name:/^In den Papierkorb:/}).click();
  let trash=page.getByRole('dialog',{name:'In den Papierkorb',exact:true});await trash.waitFor();
  await page.evaluate(()=>{window.__lumenUiCraft.entries[0].revision++;});
  await trash.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
  await trash.getByRole('alert').waitFor();
  if(await page.evaluate(()=>window.__lumenUiCraft.entries[0].archived))throw Error('Stale archive intent changed data');
  await trash.getByRole('button',{name:'Abbrechen',exact:true}).click();
  const listed=await page.evaluate(()=>window.__uiCraftActions.listings);
  await page.getByRole('button',{name:'Aktualisieren',exact:true}).click();
  await page.waitForFunction(before=>window.__uiCraftActions.listings>before,listed);
  await page.locator('[role=list][aria-busy=false]').waitFor();
  for(const unmount of [false,true]){
    const row=page.locator('.lc-row').nth(unmount?1:0);
    await row.getByRole('button',{name:/^Beschreibung anzeigen:/}).click();await page.locator('.lc-selection[open]').waitFor();
    await page.evaluate(i=>{const c=window.__uiCraftActions;c.delay=window.__lumenUiCraft.entries[i].id;c.waiting=false;},unmount?1:0);
    await page.locator('.lc-selection').getByRole('button',{name:/^In den Papierkorb:/}).click();
    await page.waitForFunction(()=>window.__uiCraftActions.waiting);
    await page.locator('.lc-selection').getByRole('button',{name:'Schließen',exact:true}).click();
    if(unmount){await page.locator('.panorama-menu').click();await page.getByRole('navigation',{name:'Alle Apps',exact:true}).getByRole('button',{name:'Notes',exact:true}).click();}
    else await page.locator('.lc-row').nth(1).getByRole('button',{name:/^Beschreibung anzeigen:/}).click();
    await page.evaluate(()=>window.__uiCraftActions.release());
    await page.waitForFunction(()=>window.__uiCraftActions.finished);
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
    if(await page.getByRole('dialog',{name:'In den Papierkorb',exact:true}).count())throw Error('Late archive read opened an obsolete dialog');
    if(!unmount)await page.keyboard.press('Escape');
  }
  result.actions=await page.evaluate(()=>({writes:window.__uiCraftActions.writes,archived:window.__lumenUiCraft.entries.some(row=>row.archived)}));
  if(result.actions.writes.length!==2||result.actions.writes.some(row=>!row.csrf)||result.actions.archived)throw Error('Synthetic action contracts failed');
  await page.goto(origin + '?app=code&data=worst');
  result.isolation = await page.evaluate(async () => {
    const mutationStatus = (await fetch('/api/documents', {method: 'POST', body: '{}'})).status;
    let externalBlocked = false;
    try { await fetch('https://example.invalid/fixture-boundary'); } catch { externalBlocked = true; }
    return {mutationStatus, externalBlocked};
  });
  if (result.isolation.mutationStatus !== 409 || !result.isolation.externalBlocked) throw Error('UI fixture isolation failed');
  return result;
}
