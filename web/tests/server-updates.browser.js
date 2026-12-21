// The updates page around a switch: the way back names its target, a step is marked only while the server names it, a
// server that does not answer meanwhile is not shown as an error, the page loads itself anew once another version
// runs, and one version has one button.
async page => {
 const origin=new URL(page.url()).origin;
 await page.goto('about:blank');await page.unrouteAll({behavior:'wait'});
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto(origin+'/tests/server-updates.html');
 const mount=async server=>{
  await page.waitForFunction(()=>!!window.__mount);
  await page.evaluate(server=>{
   window.server=server;window.away=false;
   window.fetch=async(url,options)=>{
    if(window.away)throw new TypeError('Failed to fetch');
    if(options.method==='POST'){window.server={...window.server,busy:true};return Response.json({accepted:true});}
    return Response.json(window.server);
   };
   window.__mount();
  },server);
 };
 const release=(sequence,version)=>({sequence,version,revision:'a'.repeat(40),schema:1,notes:''});
 await mount({available:true,renews:true,manager:'docker',phase:'downloaded',message:'Version ist heruntergeladen und bereit zur Installation.',
  current:release(1,'eins'),previous:release(0,'null-null'),candidate:release(2,'zwei'),downloaded:2,rollback:true,busy:false});
 const check=(value,message)=>{if(!value)throw Error(message);};
 const box=page.locator('.server-updates');
 await box.getByRole('button',{name:'Zurück zu null-null',exact:true}).waitFor();
 await box.locator('.settings-row',{hasText:'Lizenz'}).getByText('AGPL-3.0',{exact:true}).waitFor();
 // The list of changes is English as it is written, but its heading, its fold and its dates are the page's own: in the
 // person's language, and only the entries' text is marked as English.
 await box.getByRole('heading',{name:'Neuigkeiten',exact:true}).waitFor();
 check(await box.locator('.update-news').first().evaluate(list=>[...list.querySelectorAll('time')].every(time=>/^\d{1,2}\. (Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember) \d{4}$/.test(time.textContent))),
  'The dates of the changes are written in German on the German page: '+await box.locator('.update-news time').first().innerText());
 await box.locator('summary',{hasText:'Frühere Änderungen'}).waitFor();
 check(await box.locator('.update-news p').first().getAttribute('lang')==='en','The text of an entry is marked as English');
 check(await box.getByRole('heading',{name:'Neuigkeiten',exact:true}).evaluate(heading=>heading.closest('[lang]').lang)==='de','The heading is not marked as English');
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('button',{name:'Sichern und installieren',exact:true}).click();
 await box.locator('[aria-current="step"]',{hasText:'Sichern'}).waitFor();
 await page.evaluate(()=>{window.away=true;});
 await box.getByText('Der Server wird gerade umgestellt').waitFor({timeout:10000});
 check(!(await box.innerText()).includes('Failed to fetch'),'Raw fetch error shown during the switch');
 check(await box.getByRole('alert').count()===0,'Expected silence raised an alert');
 check(await box.locator('[aria-current="step"]').count()===0,'A step stayed marked although nobody reports one');
 check(await box.locator('.update-progress li').count()===4,'The steps disappeared');
 await page.evaluate(()=>{window.server={...window.server,phase:'installing'};window.away=false;});
 await box.locator('[aria-current="step"]',{hasText:'Installieren'}).waitFor({timeout:10000});
 // Another version runs now, so this page is the old web app: it loads itself anew on the updates page.
 const done=await page.evaluate(()=>({...window.server,busy:false,phase:'complete',message:'Lumen wurde aktualisiert und ist bereit.',
  current:window.server.candidate,previous:window.server.current}));
 await Promise.all([page.waitForURL(/\?app=settings&section=updates$/,{timeout:10000}),
  page.evaluate(server=>{window.server=server;window.away=false;},done)]);
 await mount(done);
 await box.getByRole('button',{name:'Zurück zu eins',exact:true}).waitFor({timeout:10000});
 check(await box.locator('.update-progress').count()===0,'Progress stayed after the switch');
 await page.evaluate(()=>{window.away=true;});
 // Without a switch a lost server is still an error, said in the person's language.
 await box.getByRole('alert').filter({hasText:'Keine Verbindung zum Server.'}).waitFor({timeout:10000});
 // After a way back the version left is both the offer and the way "back": one button.
 await page.evaluate(()=>{const {current,previous}=window.server;window.server={...window.server,current:previous,previous:current,
  candidate:current,downloaded:current.sequence,held_sequence:current.sequence};window.away=false;});
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).waitFor({timeout:10000});
 check(await box.getByRole('button',{name:/^Zurück zu/}).count()===0,'Two buttons lead to the same version');
 // Without the download there is no install button, so the way back stays.
 await page.evaluate(()=>{window.server={...window.server,downloaded:null};});
 await box.getByRole('button',{name:'Zurück zu zwei',exact:true}).waitFor({timeout:10000});
 // The English page says the same in English, with the date the way English writes it.
 await page.addInitScript(()=>localStorage.setItem('lumen-language','en'));
 await page.goto(origin+'/tests/server-updates.html');
 await page.evaluate(()=>import('/src/i18n.tsx').then(module=>module.textsReady));
 await mount(done);
 await box.getByRole('heading',{name:'What’s new',exact:true}).waitFor();
 await box.locator('summary',{hasText:'Earlier changes'}).waitFor();
 const english=await box.locator('.update-news time').first().innerText();
 check(/^\d{1,2} (January|February|March|April|May|June|July|August|September|October|November|December) \d{4}$/.test(english),'English date: '+english);
 return 'ok';
}
