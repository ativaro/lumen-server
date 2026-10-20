async page=>{
 const origin=new URL(page.url()).origin;
 if(!['http://127.0.0.1:45924','https://lumen-staging.example.com'].includes(origin))throw Error('Use the local or designated staging simulator only');
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 const assert=(condition,message)=>{if(!condition)throw Error(message);};
 const id=await page.evaluate(async()=>{
  const me=await(await fetch('/api/me')).json();if(!me.user.email.endsWith('@test.invalid'))throw Error('Synthetic account required');
  const html='<!doctype html><html><style>body{font:16px system-ui;padding:24px;color:#25362f;background:#f9fbf8}input{padding:10px;width:100%;max-width:200px;box-sizing:border-box}output{display:block;margin-top:24px;padding:16px;background:#e9f1e9;border-radius:8px}</style><h1>Preisvergleich</h1><label>Preis <input id="amount" value="120"></label><output id="total"></output><script>oninput=()=>document.querySelector("#total").textContent="Ergebnis: "+Number(document.querySelector("#amount").value)*2;oninput()</script></html>';
  const r=await fetch('/api/code-library/import',{method:'POST',headers:{'Content-Type':'application/json','X-Lumen-CSRF':me.user.csrf},body:JSON.stringify({format:'lumen-tool/1',kind:'app',title:'Preisvergleich',description:'Vergleiche deine Angebote mit eigenen Zahlen.',definition:{html}})});if(!r.ok)throw Error('Fixture creation failed');return(await r.json()).id;
 });
 await page.goto(origin+'/?app=code&entry='+id);await page.getByRole('button',{name:'Bearbeiten',exact:true}).waitFor();
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();
 const editor=page.locator('.lc-app-editor');const preview=page.frameLocator('iframe[title="Lumen App-Vorschau"]').frameLocator('iframe');
 assert(await editor.getByRole('heading',{name:'Preisvergleich',exact:true}).isVisible(),'app name remains visible while editing');
 assert(await editor.getByRole('button',{name:'Entwurf',exact:true}).isDisabled(),'no duplicate draft selection');
 await preview.locator('#amount').fill('42');
 await editor.getByText('App-Code bearbeiten',{exact:true}).click();
 const source=editor.getByRole('textbox',{name:'App-Inhalt (HTML)',exact:true});const saved=await source.inputValue();
 await source.fill(saved+'<p id="change">Neue Fassung</p>');await preview.locator('#change').waitFor();
 await editor.getByRole('button',{name:'Änderungen prüfen',exact:true,disabled:false}).click();
 const review=page.getByRole('dialog',{name:'Neue App-Fassung übernehmen',exact:true});await review.waitFor();
 assert(await review.locator('pre').first().isHidden(),'source details start collapsed');
 await review.getByText('App-Inhalt (HTML)',{exact:true}).click();assert(await review.locator('pre').first().isVisible(),'actual source comparison available');
 await page.keyboard.press('Escape');await review.waitFor({state:'detached'});
 await editor.getByText('App-Code bearbeiten',{exact:true}).click();
 await editor.getByRole('button',{name:'Schmal',exact:true}).click();assert(await editor.locator('.lc-app-stage.narrow').isVisible(),'narrow preview');
 await editor.getByRole('button',{name:'Ganze Breite',exact:true}).click();
 await editor.getByRole('button',{name:'Verwerfen',exact:true}).click();
 const discard=page.getByRole('dialog',{name:'Verwerfen',exact:true});await discard.waitFor();
 await discard.getByRole('button',{name:'Zurück',exact:true}).click();await preview.locator('#change').waitFor();
 await editor.getByRole('button',{name:'Verwerfen',exact:true}).click();await discard.getByRole('button',{name:'Verwerfen',exact:true}).click();
 await discard.waitFor({state:'detached'});await preview.locator('#change').waitFor({state:'detached'});
 assert(await preview.locator('#amount').inputValue()==='42','discard preserves runtime input');
 assert(await editor.getByRole('button',{name:'Entwurf',exact:true}).isDisabled(),'discard removes draft');
 await editor.getByText('App-Code bearbeiten',{exact:true}).click();await source.fill(saved+'<p id="second">Weitere Änderung</p>');await preview.locator('#second').waitFor();await editor.getByText('App-Code bearbeiten',{exact:true}).click();
 for(const width of [320,768,1024,1440]){
  await page.setViewportSize({width,height:1050});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'horizontal overflow '+width);
  assert(await editor.getByRole('button',{name:'Änderung ausprobieren',exact:true}).isVisible(),'generate reachable '+width);
 }
 await page.screenshot({path:'output/playwright/app-polish-web-desktop.png',fullPage:true});
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
 assert(await editor.getByRole('button',{name:'Edit',exact:true}).isVisible(),'English mode');
 await page.emulateMedia({colorScheme:'dark'});await page.screenshot({path:'output/playwright/app-polish-web-en-dark.png',fullPage:true});
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 await page.emulateMedia({colorScheme:'light'});
 assert(errors.length===0,'page errors: '+errors.join(';'));
 return{passed:true,realBackend:true,identity:id,reviewSource:true,discardCancel:true,discardPreservesInputs:true,widths:[320,768,1024,1440],languages:['de','en'],pageErrors:errors};
}
