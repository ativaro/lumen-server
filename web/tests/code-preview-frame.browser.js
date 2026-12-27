async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 let popups=0;page.on('popup',()=>popups++);
 // A stand-in for the app: it takes the port Lumen offers and hands over one note.
 await page.route(origin+'/__framed-app',route=>route.fulfill({contentType:'text/html',headers:{'content-security-policy':"sandbox allow-scripts allow-forms allow-modals; default-src 'none'; form-action 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'"},
  body:'<!doctype html><meta charset="utf-8"><body style="font:16px sans-serif;margin:24px"><h1>Meine Einkaufsliste</h1><p>Milch, Brot, Äpfel</p><form><input aria-label="Neu" value="Käse"><button>Hinzufügen</button></form><button id="clear">Alles löschen</button><ul></ul><script>document.querySelector("form").onsubmit=event=>{event.preventDefault();document.querySelector("ul").append(Object.assign(document.createElement("li"),{textContent:document.querySelector("input").value}));};document.querySelector("#clear").onclick=()=>{if(confirm("Alles löschen?"))document.querySelector("ul").textContent="Liste geleert";};let sent=false;addEventListener("message",event=>{if(event.data?.lumen!=="connect"||sent)return;sent=true;event.ports[0].postMessage({kind:"note",title:"Einkauf",body:"Milch, Brot, Äpfel"});event.ports[0].postMessage({kind:"mail",title:"x",body:"x"});});</script>'}));
 await page.setViewportSize({width:1280,height:800});
 await page.goto(origin+'/tests/code-chat.html?framed');
 await page.locator('.cs-preview>summary').click();
 await page.getByText('Die Seite öffnet abgeschottet in Lumen',{exact:false}).waitFor();
 await page.getByText('Die Freigabe endet nach 15 Minuten',{exact:false}).waitFor({timeout:5000});
 // An app with a server of its own has nowhere to open here: that is said before a click.
 const kind=page.locator('.cs-preview-panel select'),open=page.getByRole('button',{name:'Vorschau öffnen',exact:true});
 await kind.selectOption('server');
 await page.getByText('Für Apps mit eigenem Server fehlt hier die Vorschau-Adresse',{exact:false}).waitFor({timeout:5000});
 assert(await open.isDisabled(),'Nothing to open for a server without an address');
 for(const [theme,width,height] of [['graphite',1280,800],['atelier',1280,800],['graphite',390,844],['atelier',390,844]]){
  await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
  await page.setViewportSize({width,height});
  await page.screenshot({path:'output/playwright/vorschau-ohne-adresse-'+theme+'-'+width+'.png',animations:'disabled'});
 }
 await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
 await page.setViewportSize({width:1280,height:800});
 await kind.selectOption('static');
 await page.getByRole('button',{name:'Vorschau öffnen',exact:true}).click();
 const dialog=page.locator('dialog.cs-frame');
 await dialog.waitFor();
 const frame=dialog.locator('iframe');
 await page.frameLocator('dialog.cs-frame iframe').getByRole('heading',{name:'Meine Einkaufsliste'}).waitFor();
 // The app's own form and its own question work.
 const app=page.frameLocator('dialog.cs-frame iframe');
 await app.getByRole('textbox',{name:'Neu'}).press('Enter');
 await app.getByRole('listitem').getByText('Käse').waitFor({timeout:5000});
 let asked='';page.once('dialog',question=>{asked=question.message();void question.accept();});
 await app.getByRole('button',{name:'Alles löschen'}).click();
 await app.getByText('Liste geleert').waitFor({timeout:5000});
 assert(asked==='Alles löschen?','The app asks its own question: '+asked);
 assert(await frame.getAttribute('sandbox')==='allow-scripts allow-forms allow-modals','The frame is sandboxed without its own origin');
 await dialog.getByRole('status').getByText('Ein App-Ergebnis liegt zur Prüfung bereit.').waitFor();
 assert(popups===0,'No second window without a preview address');
 for(const [theme,width,height] of [['graphite',1280,800],['atelier',1280,800],['graphite',390,844]]){
  await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
  await page.setViewportSize({width,height});
  const box=await dialog.boundingBox();
  assert(box,'No dialog at '+theme+' '+width+': '+await page.evaluate(()=>{const d=document.querySelector('dialog.cs-frame');let e=d,o=[];while(e){o.push(e.className+':'+getComputedStyle(e).display);e=e.parentElement;}return d?.open+' '+o.join(' < ');}));
  assert(box.x>=0&&box.y>=0&&box.x+box.width<=width+1&&box.y+box.height<=height+1,'Dialog outside the window at '+width+': '+JSON.stringify(box));
  await page.screenshot({path:'output/playwright/vorschau-'+theme+'-'+width+'.png',animations:'disabled'});
 }
 await page.setViewportSize({width:1280,height:800});
 await dialog.getByRole('button',{name:'Schließen'}).click();
 await frame.waitFor({state:'detached'});
 if(!await page.locator('#cs-tab-lumen').isVisible())await page.locator('#cs-output-toggle').click();
 await page.locator('#cs-tab-lumen').click();
 const card=page.locator('.cs-result-review').filter({hasText:'Milch, Brot'});
 await card.waitFor();
 assert(await card.count()===1,'One offer, and nothing for a kind Lumen does not know');
 assert(await card.getByRole('textbox',{name:'Titel'}).inputValue()==='Einkauf','Title of the offer');
 await card.scrollIntoViewIfNeeded();
 await page.screenshot({path:'output/playwright/vorschau-ergebnis.png'});
 await card.getByRole('button',{name:'Als neue Notiz speichern'}).click();
 await card.getByText('In Lumen Notes gespeichert.').waitFor();
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,framed:true,offer:true,saved:true};
}
