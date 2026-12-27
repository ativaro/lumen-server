async page => {
 const assert=(v,m)=>{if(!v)throw Error(m)};
 const requests=[],errors=[];
 let waiting=null;
 page.on('dialog',dialog=>dialog.accept());
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/api/**',async route=>{
  const r=route.request(),body=r.postDataJSON();
  if(body)requests.push({method:r.method(),url:r.url(),body});
  const trial=r.url().endsWith('/tool-test')||r.url().endsWith('/tasks/trial');
  const value=trial?(waiting?{id:'trial',state:'running',engine_trace:{provider:waiting}}:{id:'trial',state:'completed',result:'Wochenplan geprüft'}):r.method()==='GET'?[]:{...body,id:'saved',revision:2};
  await route.fulfill({json:value});
 });
 const url='http://127.0.0.1:18826/tests/tool-editor-craft.html';
 await page.goto(url);
 const input=page.getByRole('textbox',{name:'Was gibst du dem Werkzeug?',exact:true});
 await input.fill('Notizen, Termine und Projektdaten');
 await page.getByRole('textbox',{name:'Was kommt dabei heraus?',exact:true}).fill('Wochenplan mit offenen Aufgaben');
 for(let i=2;i<=12;i++){await page.getByRole('button',{name:'Regel ergänzen',exact:true}).click();await page.getByRole('textbox',{name:'Regel '+i,exact:true}).fill('Prüfe Punkt '+i+'.');}
 await page.getByRole('textbox',{name:'Beispieleingabe',exact:true}).fill('Projektstart Montag');
 await page.getByRole('button',{name:'Beispiel prüfen',exact:true}).click();
 await page.getByText('Wochenplan geprüft',{exact:true}).waitFor();
 assert(JSON.parse(requests.at(-1).body.spec).rules.length===12,'Twelve rules lost');
 const shots=[];
 for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [320,1280]){
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+theme+width);
  const path='../web-fixed/tool-'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});shots.push(path);
 }
 // A trial whose model does not answer says why it waits.
 waiting={state:'waiting',until:new Date(Date.now()+120000).toISOString(),quote:'Overloaded'};
 await page.getByRole('button',{name:'Beispiel prüfen',exact:true}).click();
 await page.locator('.provider-note').getByText('Wartet auf das Modell. Nächster Versuch:',{exact:false}).waitFor();
 await page.locator('.provider-note').scrollIntoViewIfNeeded();
 await page.screenshot({path:'output/playwright/tool-waits.png',animations:'disabled'});
 waiting=null;
 await page.getByText('Wochenplan geprüft',{exact:true}).waitFor();
 await page.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();
 await page.getByRole('button',{name:'Version speichern',exact:true}).click();
 await page.getByText('Prüffassung gespeichert',{exact:true}).waitFor();
 assert(JSON.parse(requests.filter(x=>x.method==='PUT').at(-1).body.definition.tool_spec).input==='Notizen, Termine und Projektdaten','Input lost');
 for(const raw of [false,true]){
  await page.goto(url+(raw?'?raw':''));
  await page.getByRole('textbox',{name:'Name',exact:true}).fill('Umbenannt');
  await page.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();
  await page.getByRole('button',{name:'Version speichern',exact:true}).click();
  await page.getByText('Prüffassung gespeichert',{exact:true}).waitFor();
  const saved=requests.filter(x=>x.method==='PUT').at(-1).body.definition;
  const original=JSON.stringify({input:'Text',output:'Zusammenfassung',rules:['Fasse die wichtigsten Punkte zusammen.']},null,2);
  assert(raw?!('tool_spec' in saved)&&saved.prompt==='Ein Auftrag ohne feste Vorlage.':saved.tool_spec===original,'Rename rewrote definition');
 }
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,twelveRules:true,generalDescriptions:true,renamePreserved:true,views:shots.length,errors};
}
