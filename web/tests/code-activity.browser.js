async page=>{
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 await page.goto(origin+'/tests/code-chat.html?activity');await page.getByLabel('Sprache / Language').selectOption('de');
 const turn=page.locator('.cs-turn-assistant'),steps=turn.locator('.cs-steps');
 await turn.locator('.answer').getByText('Ich ergänze die Spielregeln und prüfe die geänderten Dateien.',{exact:true}).waitFor();
 if(await turn.getByText('Überlegungen',{exact:true}).count())throw Error('Repeated reasoning labels still displayed');
 if((await turn.textContent()).includes('INTERNAL_REASONING_FIXTURE'))throw Error('Private reasoning is rendered');
 if(!(await steps.locator(':scope>summary').textContent()).includes('13'))throw Error('Reasoning must not count as a tool action');
 if(!(await steps.locator(':scope>summary').textContent()).includes('Datei lesen'))throw Error('Current tool not visible while collapsed');
 if(await steps.getAttribute('open')!==null)throw Error('Tool detail should start collapsed');
 if(!await turn.evaluate(node=>node.querySelector('.answer').compareDocumentPosition(node.querySelector('.cs-steps'))&Node.DOCUMENT_POSITION_FOLLOWING))throw Error('Commentary moved after tools');
 await steps.locator(':scope>summary').press('Enter');await steps.locator(':scope>ol>li').last().locator('summary').first().click();
 await steps.getByText('/project/src/spielregeln-mit-einem-sehr-langen-dateinamen.js',{exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('complete');
 await turn.getByText('Die Spielregeln sind ergänzt. Externe Tests wurden nicht ausgeführt.',{exact:true}).waitFor();
 if(await turn.locator('.cs-no-answer').count())throw Error('Finished answer incorrectly missing');
 if(await turn.locator('.answer').count()!==2)throw Error('Commentary or final answer duplicated');
 await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('cancelled');await turn.locator('.cs-no-answer').getByText(/Keine abschließende Antwort/).waitFor();await steps.getByText('Nicht abgeschlossen',{exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('error');
 if(!(await steps.locator(':scope>summary').textContent()).includes('Fehlgeschlagen'))throw Error('Collapsed tool failure hidden');
 await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('failures');
 const failures=steps.locator(':scope>ol>li');
 await failures.last().waitFor({state:'attached'});
 if(await failures.count()!==12)throw Error('Missing failed tool');
 if(await steps.getAttribute('open')===null)await steps.locator(':scope>summary').press('Enter');
 for(let i=0;i<12;i++){
  const detail=failures.nth(i).locator(':scope>details');
  if(await detail.getAttribute('open')===null)await detail.locator(':scope>summary').press('Enter');
  const notice=detail.getByRole('alert');
  const expected=['Klartext','Fehler <b>als Text</b>','Nicht erneut ausgeführt.'][i]??'Werkzeug fehlgeschlagen.';
  if(await notice.textContent()!==expected||await notice.locator('*').count())throw Error('Incorrect tool error '+i);
 }
 await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('reasoning');await turn.getByRole('status').getByText('OpenCode arbeitet …',{exact:true}).waitFor();
 if((await turn.textContent()).includes('INTERNAL_REASONING_FIXTURE'))throw Error('Reasoning-only response leaked');
 for(const width of [390,1440]){await page.setViewportSize({width,height:900});await page.getByRole('combobox',{name:'Aktivitätsfall'}).selectOption('running');const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth);if(overflow)throw Error('Activity overflows viewport at '+width);}
 return {passed:true,chronologicalText:true,compactTools:true,liveTool:true,noPrivateReasoning:true,finalOnce:true,missingAnswer:true,errors:true,keyboard:true,narrow:true};
}
