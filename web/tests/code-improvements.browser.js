async page=>{
 const origin=new URL(page.url()).origin;
 if(!['http://127.0.0.1:45924','https://lumen-staging.example.com'].includes(origin))throw Error('Designated staging only');
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 const assert=(v,m)=>{if(!v)throw Error(m);};
 const fixture=await page.evaluate(async()=>{
  const me=await(await fetch('/api/me')).json();if(!me.user.email.endsWith('@test.invalid'))throw Error('Synthetic user required');
  const send=async(path,body)=>{const r=await fetch('/api'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Lumen-CSRF':me.user.csrf},body:JSON.stringify(body)});if(!r.ok)throw Error(path+': '+r.status);return r.json();};
  const html='<!doctype html><meta name="viewport" content="width=device-width"><style>body{font:16px system-ui;padding:20px;color:#25362f;background:#f9fbf8}input,textarea{display:block;margin:8px 0 20px;padding:8px;max-width:90%;box-sizing:border-box}output{display:block;padding:12px;background:#e9f1e9}textarea{width:90%;height:90px}</style><h1>Preischeck</h1><label>Preis <input id="amount" type="number" value="2"></label><label>Dokument <textarea id="document"></textarea></label><output id="total"></output><script>oninput=()=>total.textContent="Ergebnis: "+Number(amount.value)*2;oninput()</script>';
  const app=await send('/code-library/import',{format:'lumen-tool/1',kind:'app',title:'Browser Preischeck',description:'',definition:{html}});
  const note=await send('/documents',{title:'Ausgewählte Browserquelle',body:'Bewusst ausgewählter Text',ai_allowed:true});
  return {app:app.id,note:note.id,html};
 });
 const exportTitle='Geprüfter Browserexport '+fixture.app.slice(0,8);
 // Finish the separately tested creation review before changing views.
 if(await page.getByRole('button',{name:'Entwurf anlegen',exact:true}).count())await page.getByRole('button',{name:'Entwurf anlegen',exact:true}).click();
 await page.goto(origin+'/?app=code&entry='+fixture.app);
 const editor=page.locator('.lc-app-editor');await editor.getByRole('button',{name:'Bearbeiten',exact:true}).click();
 const preview=page.frameLocator('iframe[title="Lumen App-Vorschau"]').frameLocator('iframe');
 await preview.locator('#amount').fill('42');await preview.locator('#total').filter({hasText:'84'}).waitFor();
 await editor.locator('summary').filter({hasText:/^Prüfbeispiele$/}).click();
 const checks=editor.locator('details.lc-app-checks').filter({has:page.locator('summary').filter({hasText:/^Prüfbeispiele$/})});
 await checks.getByRole('textbox',{name:'Name des Beispiels',exact:true}).fill('42 verdoppeln');await checks.getByRole('textbox',{name:'Erwarteter Text im Ergebnis',exact:true}).fill('Ergebnis: 84');
 await checks.getByRole('button',{name:'Aktuelle Eingaben als Beispiel speichern',exact:true}).click();await checks.getByRole('heading',{name:'42 verdoppeln',exact:true}).waitFor();
 await preview.locator('#amount').fill('2');await checks.getByRole('button',{name:'Beispiel prüfen',exact:true}).click();await checks.getByText('Erwartung erfüllt',{exact:true}).waitFor();
 assert(await preview.locator('#amount').inputValue()==='42','actual fixture replay');
 await editor.getByText('App-Code bearbeiten',{exact:true}).click();const code=editor.getByRole('textbox',{name:'App-Inhalt (HTML)',exact:true});
 await code.fill(fixture.html+'<p id="changed">Geänderte Fassung</p>');await preview.locator('#changed').waitFor();await checks.getByText('Fassung geändert · erneut prüfen',{exact:true}).waitFor();
 await editor.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();const review=page.getByRole('dialog',{name:'Neue App-Fassung übernehmen',exact:true});await review.getByRole('button',{name:'Version speichern',exact:true}).click();await review.waitFor({state:'detached'});
 await editor.locator('summary').filter({hasText:/^Frühere App-Fassungen$/}).click();await editor.getByRole('button',{name:'Als Entwurf laden',exact:true}).first().click();await preview.locator('#changed').waitFor({state:'detached'});
 assert(await page.evaluate(async id=>(await(await fetch('/api/code-library/'+id)).json()).definition.html.includes('changed'),fixture.app),'restore cannot silently overwrite saved code');
 await editor.locator('summary').filter({hasText:/^Mit Lumen-Daten arbeiten$/}).click();
 const data=editor.locator('details.lc-app-checks').filter({has:page.locator('summary').filter({hasText:/^Mit Lumen-Daten arbeiten$/})});
 await data.getByRole('button',{name:'Quelle und Eingabefeld auswählen',exact:true}).click();
 await data.getByRole('combobox',{name:'Quelle',exact:true}).selectOption('note'+fixture.note);
 await data.getByRole('combobox',{name:'Textfeld in deiner App',exact:true}).selectOption('1');await data.getByRole('button',{name:'In App übernehmen',exact:true}).click();
 await data.getByText('Übernommene Quelle: Ausgewählte Browserquelle',{exact:true}).waitFor();assert(await preview.locator('#document').inputValue()==='Bewusst ausgewählter Text','explicit source copy');
 await data.getByRole('button',{name:'App-Ergebnis für Notes prüfen',exact:true}).click();await data.getByRole('textbox',{name:'Titel',exact:true}).fill(exportTitle);await data.getByRole('textbox',{name:'Notizinhalt',exact:true}).fill('Geprüftes Ergebnis: 84');
 await data.getByRole('button',{name:'Als neue Notiz speichern',exact:true}).click();await data.getByRole('link',{name:'In Lumen Notes öffnen',exact:true}).waitFor();assert(await data.getByRole('button',{name:'Als neue Notiz speichern',exact:true}).isDisabled(),'prevent duplicate save');
 const exported=await page.evaluate(async title=>{const docs=await(await fetch('/api/documents?kind=note')).json();return docs.filter(d=>d.title===title);},exportTitle);
 assert(exported.length===1&&exported[0].body==='Geprüftes Ergebnis: 84'&&!exported[0].ai_allowed,'reviewed private new note');
 for(const width of [360,768,1440]){await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+width);}
 await page.setViewportSize({width:1440,height:1100});await page.screenshot({path:'code-improvements-de.png',fullPage:true});
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');await editor.getByText('Work with Lumen data',{exact:true}).waitFor();await editor.getByText('Test examples',{exact:true}).waitFor();await page.screenshot({path:'code-improvements-en.png',fullPage:true});
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');await data.getByRole('link',{name:'In Lumen Notes öffnen',exact:true}).click();
 await page.getByRole('textbox',{name:'Notiztitel',exact:true}).waitFor();assert(await page.getByRole('textbox',{name:'Notiztitel',exact:true}).inputValue()===exportTitle,'note deep link selected the exported note');
 assert(errors.length===0,'page exceptions: '+errors.join(';'));
 return {passed:true,realBackend:true,realOfflineJS:true,repeatableExamples:true,staleResult:true,historyAsDraft:true,explicitSource:true,reviewedPrivateNote:true,noteLink:true,widths:[360,768,1440],languages:['de','en'],fixture,errors};
}
