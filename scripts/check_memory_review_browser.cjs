// Disposable signed-in account with at least two unapproved synthetic memories.
const {execFileSync} = require('node:child_process');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI;
if(!cli) throw Error('LUMEN_PLAYWRIGHT_CLI required');
const code=String.raw`async page => {
  if(!page.url().startsWith('http://127.0.0.1:18770/')) throw Error('Disposable loopback fixture required');
  const assert=(x,m)=>{if(!x)throw Error(m)};
  const dialog=page.getByRole('dialog');
  if(!await dialog.isVisible())await page.getByRole('button',{name:'Gedächtnis-Einträge prüfen',exact:true}).click();
  await page.getByRole('checkbox',{name:'Alle angezeigten auswählen'}).waitFor();
  await dialog.getByText('Inhalt prüfen',{exact:true}).first().click();
  assert(await dialog.getByText('Bitte kurze Absätze und Tabellen für Vergleiche.',{exact:true}).isVisible(),'Full content unavailable');
  for(const width of [320,768,1024,1440]) {
    await page.setViewportSize({width,height:1000});
    const box=await dialog.boundingBox();
    assert(box&&box.x>=0&&box.x+box.width<=width,'Clipped dialog '+width);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow '+width);
  }
  await page.getByRole('checkbox',{name:'Alle angezeigten auswählen'}).check();
  await page.evaluate(async()=>{
    const me=await(await fetch('/api/me')).json();
    const rows=await(await fetch('/api/memory/review')).json();
    const row=rows.items[0];
    const r=await fetch('/api/documents/'+row.id,{method:'PATCH',headers:{'Content-Type':'application/json','X-Lumen-CSRF':me.user.csrf},body:JSON.stringify({...row,body:row.body+' Changed while reviewing.',confirmed:false})});
    if(!r.ok)throw Error('Fixture concurrent edit failed');
  });
  await page.getByRole('button',{name:'Auswahl für Lumen freigeben (2)',exact:true}).click();
  await dialog.getByRole('alert').waitFor();
  assert(await page.evaluate(async()=>{const r=await(await fetch('/api/memory/review')).json();return r.available===0&&r.pending===2;}),'Stale review partially approved');
  await dialog.getByRole('button',{name:'Neu laden',exact:true}).click();
  await dialog.getByRole('alert').waitFor({state:'detached'});
  await page.getByRole('checkbox',{name:'Alle angezeigten auswählen'}).check();
  await page.getByRole('button',{name:'Auswahl für Lumen freigeben (2)',exact:true}).click();
  await dialog.getByText('Keine Gedächtnis-Einträge warten auf deine Freigabe.',{exact:true}).waitFor();
  await page.keyboard.press('Escape');
  assert(!await dialog.isVisible(),'Escape failed');
  assert(await page.getByRole('button',{name:'Gedächtnis-Einträge prüfen',exact:true}).evaluate(e=>e===document.activeElement),'Focus not restored');
  await page.getByText('2 freigegeben · 0 noch nicht freigegeben',{exact:true}).waitFor();
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await page.getByRole('button',{name:'Review memories',exact:true}).click();
  await dialog.getByText('No memories are waiting for your approval.',{exact:true}).waitFor();
  await page.screenshot({path:'.runtime/memory-review-en.png'});
  await page.keyboard.press('Escape');
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
  await page.getByRole('button',{name:'Gedächtnis-Einträge prüfen',exact:true}).click();
  await page.screenshot({path:'.runtime/memory-review-de.png'});
  return 'PASS: explicit review, atomic stale rejection, approval, keyboard/Escape/focus, DE/EN, 320/768/1024/1440';
}`;
const output=execFileSync('bash',[cli,'-s=memory-review','run-code',code],{encoding:'utf8'});
process.stdout.write(output);
if(!output.includes('### Result\n"PASS: explicit review'))process.exitCode=1;
