// The updates page for both kinds of installation: the same words, one button and one confirmation, a step is marked
// only while the server names it, a server that does not answer meanwhile is not shown as an error, the page loads
// itself anew once another version runs, one version has one button, what did not work is said only as far as the
// state carries it, and the server's notice leads here.
async (page, capture) => {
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
 const check=(value,message)=>{if(!value)throw Error(message);};
 const box=page.locator('.server-updates');
 const hero=box.locator('.su-hero');
 const says=async(title,...texts)=>{
  await hero.getByRole('heading',{name:title,exact:true}).waitFor({timeout:10000});
  for(const text of texts)await hero.getByText(text).first().waitFor({timeout:10000});
  // One word per thing: none of the former words is left, also not in the technical details.
  const seen=(await box.evaluate(node=>{const copy=node.cloneNode(true);copy.querySelector('.su-news')?.remove();return copy.textContent;}))
   .replaceAll('Cluster · Release-Verwaltung','');
  const old=seen.match(/Wechsel|wechsel|beauftrag|Release-Verwaltung|Lieferung|Serverstand|Stand\b|\bplanen\b/);
  check(!old,title+' still says „'+old?.[0]+'“: '+seen);
 };
 // A daily choice from before the two clocks shared a zone still means UTC, including midnight.
 await mount({available:true,manager:'docker',planning:true,renews:true,mode:'automatic',zone:null,hour:0,active:0,
  offer:'pin',current:{sequence:1,version:'one'},candidate:{sequence:2,version:'two'},downloaded:2});
 await box.getByText('00:00 (UTC)',{exact:false}).waitFor();
 await box.getByRole('button',{name:'Ändern',exact:true}).click();
 const oldClock=box.getByRole('dialog');
 check(await oldClock.locator('select').nth(1).inputValue()==='0','A saved midnight changed');
 if(await oldClock.locator('select').count()===3){
  check(await oldClock.locator('select').last().inputValue()==='UTC','A saved time changed its zone');
 }
 await page.keyboard.press('Escape');
 await box.getByRole('button',{name:'Später',exact:true}).click();
 check(!(await oldClock.innerText()).includes('Gerade läuft nichts'),'Task count cannot rule out a running backup');
 await page.keyboard.press('Escape');
 await page.goto(origin+'/tests/server-updates.html');
 // Something else runs than was reported: no "up to date", and the commit stays in the technical details.
 await mount({available:true,renews:true,manager:'helm',planning:true,phase:'changed',current:{sequence:0,version:'303582418',revision:'303582418'+'0'.repeat(31),schema:0,notes:''},previous:null,candidate:null,busy:false});
 await says('Auf dem Server läuft eine andere Version','Sie wurde nicht über diese Seite installiert. Du musst nichts tun.');
 check(!(await box.innerText()).includes('303582418'),'The commit shows outside the closed technical details');
 await box.locator('summary',{hasText:'Technische Details'}).click();
 check((await box.innerText()).includes('303582418'),'The commit is missing from the technical details');
 // The release management offers nothing: the running build is named all the same, as a technical detail.
 await page.goto(origin+'/tests/server-updates.html');
 await mount({available:false,manager:'helm',revision:'303582418'+'0'.repeat(31)});
 await page.getByText('Es liegt noch kein Update vor.').waitFor({timeout:6000});
 await box.locator('summary',{hasText:'Technische Details'}).click();
 await box.getByText('303582418',{exact:true}).waitFor({timeout:6000});
 await page.goto(origin+'/tests/server-updates.html');
 await mount({available:true,renews:true,manager:'docker',phase:'downloaded',message:'Version ist heruntergeladen und bereit zur Installation.',
  current:release(1,'eins'),previous:release(0,'null-null'),candidate:release(2,'zwei'),downloaded:2,rollback:true,busy:false});
 await box.getByRole('button',{name:'Zurück zu null-null',exact:true}).waitFor();
 await says('Neue Version da','Du nutzt Version eins');
 await box.locator('.settings-row',{hasText:'Lizenz'}).getByText('AGPL-3.0',{exact:true}).waitFor();
 // The headings follow the interface language. The dates keep the browser region on either page.
 const checkNewsDates = async () => {
  const dates = await box.locator('.update-news time').evaluateAll(times => {
   const format = new Intl.DateTimeFormat(undefined,{dateStyle:'long'});
   return times.map(t => [t.textContent, format.format(new Date(t.dateTime+'T12:00'))]);
  });
  check(dates.length && dates.every(([shown, expected]) => shown === expected),'Regional dates: '+JSON.stringify(dates));
 };
 await box.getByRole('heading',{name:'Neuigkeiten',exact:true}).waitFor();
 await checkNewsDates();
 await box.locator('summary',{hasText:'Frühere Änderungen'}).waitFor();
 check(await box.locator('.update-news p').first().getAttribute('lang')==='de','The newest entry is in German on the German page');
 check(await box.locator('details .update-news p').last().getAttribute('lang')==='en','An entry without German text, like the oldest, is marked as English');
 check(await box.getByRole('heading',{name:'Neuigkeiten',exact:true}).evaluate(heading=>heading.closest('[lang]').lang)==='de','The heading is not marked as English');
 // Two clicks: the button, then the one confirmation.
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 const dialog=box.getByRole('dialog');
 const backup='Lumen ist dabei kurz nicht erreichbar. Vorher sichert Lumen, was es für den Weg zurück braucht.';
 await dialog.getByText(backup).waitFor();
 await dialog.getByText('Läuft noch etwas, wird das Update verschoben.').waitFor();
 check(await dialog.getByRole('checkbox').count()===0,'A second confirmation stayed');
 await dialog.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.locator('[aria-current="step"]',{hasText:'Sichern'}).waitFor();
 await says('Update wird installiert');
 await page.evaluate(()=>{window.away=true;});
 await says('Update wird installiert','Lumen ist gerade kurz nicht erreichbar. Diese Seite macht von selbst weiter.');
 check(!(await box.innerText()).includes('Failed to fetch'),'Raw fetch error shown during the update');
 check(await box.getByRole('alert').count()===0,'Expected silence raised an alert');
 check(await box.locator('[aria-current="step"]').count()===0,'A step stayed marked although nobody reports one');
 check(await box.locator('.su-progress li').count()===3,'The steps disappeared');
 await page.evaluate(()=>{window.server={...window.server,phase:'installing'};window.away=false;});
 await box.locator('[aria-current="step"]',{hasText:'installieren'}).waitFor({timeout:10000});
 // Another version runs now, so this page is the old web app: it loads itself anew on the updates page.
 const done=await page.evaluate(()=>({...window.server,busy:false,phase:'complete',message:'Das Update ist installiert und Lumen ist bereit.',
  current:window.server.candidate,previous:window.server.current}));
 await Promise.all([page.waitForURL(/\?app=settings&section=updates$/,{timeout:10000}),
  page.evaluate(server=>{window.server=server;window.away=false;},done)]);
 await mount(done);
 await box.getByRole('button',{name:'Zurück zu eins',exact:true}).waitFor({timeout:10000});
 await says('Lumen ist aktuell','Das Update ist installiert.');
 check(await box.locator('.su-progress').count()===0,'Progress stayed after the update');
 await page.evaluate(()=>{window.away=true;});
 // Without an update a lost server is still an error, said in the person's language.
 await box.getByRole('alert').filter({hasText:'Keine Verbindung zum Server.'}).waitFor({timeout:10000});
 // After a way back the version left is both the offer and the way "back": one button.
 await page.evaluate(()=>{const {current,previous}=window.server;window.server={...window.server,current:previous,previous:current,
  candidate:current,downloaded:current.sequence,held_sequence:current.sequence,held_by_choice:true};window.away=false;});
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).waitFor({timeout:10000});
 await box.getByText('Du bist zur vorigen Version zurückgegangen.',{exact:false}).waitFor();
 check(await box.getByRole('button',{name:/^Zurück zu/}).count()===0,'Two buttons lead to the same version');
 // Without the download there is no install button, so the way back stays.
 await page.evaluate(()=>{window.server={...window.server,downloaded:null};});
 await box.getByRole('button',{name:'Zurück zu zwei',exact:true}).waitFor({timeout:10000});
 await box.getByRole('button',{name:'Herunterladen',exact:true}).waitFor();
 // What did not work, said as far as the reported state carries it.
 const one=release(1,'eins'),two=release(2,'zwei');
 const failed=async(manager,status,title,...texts)=>{
  await page.goto(origin+'/tests/server-updates.html');
  await mount({available:true,renews:true,planning:true,manager,current:one,candidate:two,busy:false,checked_at:1798100000,...status});
  await says(title,...texts);
 };
 await failed('docker',{phase:'recovered',outcome:'recovered',held_sequence:2,message:'Die vorige Version läuft wieder. Die neue Version wurde nicht installiert, weil sie nicht richtig gestartet ist.'},
  'Das Update hat nicht geklappt','Die vorige Version läuft wieder. Die neue Version wurde nicht installiert, weil sie nicht richtig gestartet ist.','Deine Daten sind da.');
 // A mended version may be out meanwhile: the search is there at once, not only with the service's next own check.
 await box.getByRole('button',{name:'Nach Updates suchen',exact:true}).waitFor({timeout:5000});
 // A check that did not get through switched nothing: no word of a previous version.
 await failed('docker',{phase:'failed',candidate:one,message:'Vorgang nicht abgeschlossen: Versionskanal ist nicht erreichbar.'},'Das hat nicht geklappt');
 check(!(await hero.innerText()).includes('vorige'),'A failed check claims a way back');
 await box.getByRole('button',{name:'Nach Updates suchen',exact:true}).waitFor();
 await failed('helm',{phase:'failed',outcome:undefined},'Das Update hat nicht geklappt','Lumen läuft mit der bisherigen Version.');
 check(await box.getByRole('button',{name:'Jetzt installieren'}).count()===0,'A cluster offers a retry it cannot run');
 await failed('helm',{phase:'failed',current:two},'Das Update ist noch nicht bestätigt','Die neue Version läuft.');
 // An offer that has run out meanwhile does not take the failure's place.
 await failed('helm',{phase:'failed',invalid:true,offer:null},'Das Update hat nicht geklappt','Lumen läuft mit der bisherigen Version.');
 await failed('helm',{phase:'recovered',candidate:null,current:one},'Die vorige Version läuft wieder','Du musst nichts tun.');
 const missing={de:'Die gewählte Sicherung fehlt. Lumen ist mit den vorhandenen Daten wieder erreichbar.',en:''};
 await failed('docker',{phase:'failed',reason:missing,message:missing.de},'Das hat nicht geklappt',missing.de);
 await failed('docker',{phase:'recovery_failed'},'Das Update hat nicht geklappt','Lumen bleibt vorerst geschlossen. Jemand muss am Server nachsehen.');
 check(!(await hero.innerText()).includes('Sicherung bleiben erhalten'),'A missing backup is promised');
 // Waiting says for what. The server keeps no last contact of the release computer; an order nobody took says it.
 const window_=start=>({phase:'scheduled',plan:{id:'w',start,end:start+3600}});
 const now=Math.floor(Date.now()/1000);
 // Where the state carries a reason, the page says it in place of a guess. Where it carries none, nothing is
 // guessed, and the technical details say where on the computer to look.
 // Without the news below them: those may name any kind of server.
 const shown=async()=>(await box.innerText()).split('\nNeuigkeiten\n')[0];
 const facts=async()=>{await box.locator('summary',{hasText:'Technische Details'}).click();return shown();};
 check((await facts()).includes('updater/diagnostic.json'),'No place to look without a reason');
 const reason={de:'In der Infrastruktur steht noch ein Rhythmus an einer Aufgabe. Nimm ihn dort weg und versuche es noch einmal.',
  en:'A task in Infrastructure still has a schedule. Remove it there and try again.'};
 const guess='Die neue Version wurde nicht installiert, weil sie nicht richtig gestartet ist.';
 await failed('docker',{phase:'recovered',outcome:'recovered',held_sequence:2,downloaded:2,reason,message:'Die vorige Version läuft wieder. '+guess},
  'Das Update hat nicht geklappt','Die vorige Version läuft wieder.',reason.de,'Deine Daten sind da.');
 check(!(await hero.innerText()).includes(guess),'The guess stays beside the reason');
 check(!(await facts()).includes('Mehr dazu'),'A place to look although the reason is said');
 await failed('docker',{phase:'failed',message:'Vorgang nicht abgeschlossen: internal words',reason},'Das hat nicht geklappt',reason.de,'Lumen läuft weiter wie bisher.');
 check(!(await hero.innerText()).includes('internal words'),'Another program speaks in the page');
 await failed('docker',{phase:'recovery_failed',reason},'Das Update hat nicht geklappt',reason.de,'Lumen bleibt vorerst geschlossen. Jemand muss am Server nachsehen.');
 await failed('helm',{phase:'failed',reason},'Das Update hat nicht geklappt',reason.de,'muss das Update danach neu anbieten.');
 await failed('helm',{phase:'failed'},'Das Update hat nicht geklappt','Lumen läuft mit der bisherigen Version.');
 check((await facts()).includes('ship-*.log'),'No place to look without a reason');
 await failed('helm',{phase:'missed',outcome:'missed',last_plan:{id:'w',start:1798100000,end:1798103600},reason},
  'Das Update wurde nicht installiert',reason.de,'Lumen ist unverändert.');
 check(!/Zeit ist vorbei|eingeschaltet/.test(await hero.innerText()),'A refused update is said to have run out of time');
 check(/Letzter Termin[\s\S]*Nicht installiert/.test(await facts()),'The details call it a time that passed');
 const busy={de:'Auf dem Server war noch nicht alles bereit.',en:'Not everything on the server was ready yet.',wait:true};
 // Installed daily, Lumen tries again by itself: a missed night is no problem. Why it was missed stays said.
 const saving={de:'Die Serversicherung läuft noch.',en:'Server backup is still running.'};
 for(const manager of ['docker','kubernetes']){
  await failed(manager,{...window_(now-60),phase:'waiting',reason:saving},'Das Update wartet noch',saving.de,'Bleibt danach noch Zeit, beginnt das Update von selbst.');
 }
 const night={phase:'missed',outcome:'missed',mode:'automatic',hour:3,offer:'pin',last_plan:{id:'w',start:1798100000,end:1798103600}};
 for(const why of [undefined,busy]){
  await failed('docker',{...night,reason:why},'Neue Version da',...(why?[why.de]:[]));
  check(await hero.locator('.su-warn').count()===0,'A missed daily installation shows a warning');
  check(!/nicht installiert|Zeit ist vorbei/.test(await hero.innerText()),'A missed daily installation is told as a failure');
 }
 await failed('helm',{...window_(now-60),phase:'waiting',reason:busy},'Das Update wartet noch',busy.de,'Danach geht es von selbst weiter.');
 await box.getByRole('button',{name:'Update abbrechen',exact:true}).waitFor();
 await failed('helm',window_(now-5),'Update beginnt gleich','Meist geht es innerhalb einer Minute los.','Der Rechner, der die Updates einspielt, muss dafür eingeschaltet sein.');
 // A cluster names one phase until its last check is through. What goes on moves, and once Lumen answers again the
 // page says that it is open: the new version answers, not the old one after a hitch before Lumen closed.
 await failed('helm',{phase:'installing',busy:true},'Update wird installiert','Das dauert meist wenige Minuten.');
 await box.locator('[aria-current="step"] .spin').waitFor();
 await page.evaluate(()=>{window.away=true;});
 await says('Update wird installiert','Lumen ist gerade kurz nicht erreichbar.');
 await hero.locator('h2 .spin').waitFor();
 await page.evaluate(()=>{window.away=false;});
 await says('Update wird installiert','Das dauert meist wenige Minuten.');
 await page.evaluate(()=>{window.server={...window.server,reopened:true};});
 await says('Lumen ist wieder offen','Du kannst weiterarbeiten. Die letzte Prüfung läuft noch.');
 await box.locator('[aria-current="step"]',{hasText:'Lumen wieder starten'}).waitFor();
 await failed('helm',window_(now-600),'Das Update hat noch nicht begonnen','ob der Rechner, der die Updates einspielt, eingeschaltet ist');
 await failed('helm',{...window_(now-600),phase:'waiting',active:2},'Lumen wartet, bis nichts mehr läuft','Es läuft noch etwas.');
 await failed('docker',window_(now-5),'Update beginnt gleich','Lumen fängt in wenigen Augenblicken an.');
 // A cluster with the update service: the steps and buttons of Docker, and nothing that only holds there.
 const onlyDocker=/sudo|\/srv\/lumen|wget|diagnostic\.json im Datenordner|Docker|eingeschaltet/;
 await failed('kubernetes',window_(now-600),'Update beginnt gleich','Lumen fängt in wenigen Augenblicken an.');
 check(!onlyDocker.test(await facts()),'Docker words while an update starts');
 await failed('kubernetes',{phase:'failed',renews:false},'Das hat nicht geklappt');
 const cluster=await facts();
 check(cluster.includes('Cluster · Lumen-Updater')&&cluster.includes('updater/diagnostic.json auf dem Datenträger des Update-Dienstes')&&
  !onlyDocker.test(cluster),'Wrong technical details in a cluster: '+cluster);
 await box.getByRole('button',{name:'Nach Updates suchen',exact:true}).waitFor();
 // Without a channel there is nothing to search: new versions are pushed to the service.
 await failed('kubernetes',{phase:'ready',candidate:one,channel:false},
  'Lumen ist aktuell','Neue Versionen erscheinen hier von selbst.','Letzte neue Version gemeldet');
 check(await box.getByRole('button',{name:'Nach Updates suchen',exact:true}).count()===0,'A search without a channel');
 await failed('kubernetes',{invalid:true,offer:null,channel:false},'Dieses Update lässt sich nicht installieren','Es ist abgelaufen.');
 await page.goto(origin+'/tests/server-updates.html');
 await mount({available:false,manager:'kubernetes'});
 await page.getByText('Es liegt noch kein Update vor.').waitFor({timeout:6000});
 check(!onlyDocker.test(await shown())&&!(await shown()).includes('einzurichten'),'Docker setup in a cluster');
 // Without the service one command to copy, and what to change where Lumen lies elsewhere or there is no sudo.
 await page.goto(origin+'/tests/server-updates.html');
 await mount({available:false,manager:'docker'});
 await page.getByText('Updates sind noch nicht eingerichtet.',{exact:false}).waitFor({timeout:6000});
 await box.locator('summary',{hasText:'Technische Details'}).click();
 const setup=await box.innerText();
 check(setup.includes('sudo /srv/lumen/lumen updates start')&&setup.includes('in einem anderen Ordner')&&
  setup.includes('als Administrator (root)')&&setup.includes('sudo /srv/lumen/lumen updates configure'),'Setup of the update service: '+setup);
 // Nothing new: said, with when Lumen last looked.
 await failed('docker',{phase:'ready',candidate:one},'Lumen ist aktuell','Zuletzt nachgesehen');
 // The same dates on the English page, with English headings.
 await page.addInitScript(()=>localStorage.setItem('lumen-language','en'));
 await page.goto(origin+'/tests/server-updates.html');
 await page.evaluate(()=>import('/src/i18n.tsx').then(module=>module.textsReady));
 await mount({available:true,manager:'helm',planning:true,phase:'missed',offer:'pin',current:one,candidate:two,reason});
 await says('The update was not installed',reason.en,'Lumen is unchanged.');
 check(!(await hero.innerText()).includes('Infrastruktur'),'German on the English page');
 await page.goto(origin+'/tests/server-updates.html');
 await mount(done);
 await box.getByRole('heading',{name:'What’s new',exact:true}).waitFor();
 await box.locator('summary',{hasText:'Earlier changes'}).waitFor();
 const news='Said in English.\nLumen-News-de: Auf Deutsch gesagt.\nLumen-News-de: Und noch eine Zeile.';
 // What an offered version brings is said in the person's language, where the signed notes carry it.
 const offered={available:true,manager:'helm',planning:true,offer:'pin',current:{sequence:1,version:'one'},candidate:{sequence:2,version:'two',notes:news}};
 await checkNewsDates();
 // Start the offer in its own page so the previous version and its timers are gone.
 await page.goto(origin+'/tests/server-updates.html');
 await page.evaluate(()=>import('/src/i18n.tsx').then(module=>module.textsReady));
 await mount(offered);
 await box.getByText('Said in English.',{exact:true}).first().waitFor();
 check(!/Lumen-News|Deutsch/.test(await box.innerText()),'German lines on the English page');
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto(origin+'/tests/server-updates.html');
 await mount(offered);
 await box.getByText('Auf Deutsch gesagt.',{exact:true}).first().waitFor();
 await box.getByText('Und noch eine Zeile.',{exact:true}).first().waitFor();
 check(!/Lumen-News|Said in English/.test(await box.innerText()),'English lines on the German page');
 // The installed manager supplies a pin. The UI cannot change the target, claim the
 // booking, or silently fall back to an immediate install on a scheduling error.
 for (const manager of ['docker','kubernetes','helm']) {
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.goto(origin+'/tests/server-updates.html');
  await page.waitForFunction(()=>!!window.__mount);
  await page.evaluate(manager=>{
   window.server={manager,available:true,planning:true,renews:true,active:1,mode:'download',zone:null,hour:0,
    offer:'pin',current:{sequence:1,version:'one'},candidate:{sequence:2,version:'two',notes:'Lumen-Desktop-Minimum: 1.2.0-270\nLumen-Desktop-Impact: Abgleich pausiert.'},
    downloaded:2,devices:[{name:'Demo',version:'1.2.0-269'}]};
   window.server.current.bridges={proton_mail:{version:"3.1"},proton_dav:{version:"1.0"}};
   window.server.candidate.bridges={proton_mail:{version:"3.2"},proton_dav:{version:"1.1"}};
   window.actions=[];
   window.fetch=async(url,options)=>{
    if(options.method==='PUT'){window.policy=JSON.parse(options.body);return Response.json({accepted:true});}
    if(options.method==='POST'){
     const body=JSON.parse(options.body);window.actions.push(body);
     if(body.action==='schedule'){const start=body.start??Math.floor(Date.now()/1000);window.server.plan={id:'test',start,end:start+3600};window.server.phase='scheduled';}
     if(body.action==='cancel'){window.server.plan=null;window.server.phase='cancelled';}
     return Response.json({accepted:true});
    }
    return Response.json(window.server);
   };
   window.__mount();
  },manager);
  const button=name=>box.getByRole('button',{name,exact:true});
  const dialog=box.getByRole('dialog'), confirm=name=>dialog.getByRole('button',{name,exact:true});
  // Both kinds of installation look the same and use the same words.
  await says('Neue Version da','Du nutzt Version one');
  await box.getByText('Ältere Version auf „Demo“',{exact:false}).first().waitFor();
  await box.getByText('Abgleich pausiert.',{exact:true}).first().waitFor();
  await box.locator('summary',{hasText:'Technische Details'}).click();
  await box.getByText('3.1 → 3.2',{exact:true}).waitFor();
  await box.getByText('1.0 → 1.1',{exact:true}).waitFor();
  // A version that names the Proton services is chosen like any other, the automatic installation included.
  if (manager!=='helm') {
   await button('Ändern').click();
   if(manager==='kubernetes') check((await dialog.innerText()).includes('Dateien werden nicht mitgesichert.'),'Cluster policy promises a file backup');
   check(await dialog.locator('option[value=automatic]').count()===1,'No automatic choice beside Proton services');
   check((await dialog.innerText()).includes('Vorher sichert Lumen, was es für den Weg zurück braucht.'),'Backup scope in update settings');
   await dialog.locator('select').first().selectOption('automatic');
   const zone=await page.evaluate(()=>Intl.DateTimeFormat().resolvedOptions().timeZone);
   check(await dialog.locator('select').last().inputValue()==='3','The two clocks should start at 03:00');
   await dialog.getByText(zone,{exact:true}).waitFor();
   await confirm('Einstellung speichern').click();
   await dialog.waitFor({state:'hidden'});
   const policy=await page.evaluate(()=>window.policy);
   check(policy.hour===3&&policy.zone===zone,'Wrong daily clock');
  }
  await button('Jetzt installieren').click();
  await dialog.getByText(backup).waitFor();
  if(manager!=='helm')await dialog.getByText('Eine laufende Serversicherung wird unterbrochen.').waitFor();
  if(manager==='kubernetes') check((await dialog.innerText()).includes('Dateien werden nicht mitgesichert.'),'Missing database-only warning');
  await dialog.getByText('Es läuft noch etwas.',{exact:false}).waitFor();
  check(!/E-Mail/.test(await dialog.innerText()),'The mail check that no longer happens is still promised');
  await confirm('Jetzt installieren').click();
  await button('Update abbrechen').click();
  await button('Später').click();
  if(manager!=='helm')await dialog.getByText('Das Update wartet, solange die Serversicherung läuft.').waitFor();
  await dialog.locator('input[type=time]').fill('00:00');
  await dialog.getByText('Bitte wähle eine spätere Uhrzeit für heute.').waitFor();
  check(await confirm('Dann installieren').isDisabled(),'A time in the past was accepted');
  await dialog.locator('input[type=time]').fill('23:59');
  await confirm('Dann installieren').click();
  await says('Update geplant','Lumen installiert die neue Version in dieser Zeit:');
  await button('Update abbrechen').click();
  await button('Jetzt installieren').waitFor();
  const calls=await page.evaluate(()=>window.actions);
  check(calls.length===4&&calls[0].action==='schedule'&&calls[0].offer==='pin'&&calls[0].confirmed===true&&calls[0].start===undefined&&
   calls[1].action==='cancel'&&calls[1].id==='test'&&calls[2].action==='schedule'&&calls[2].start>Date.now()/1000&&calls[3].action==='cancel',
   'Incorrect booking or cancellation: '+manager+' '+JSON.stringify(calls));
  await page.evaluate(()=>{window.server.phase='missed'});
  await says('Das Update wurde nicht installiert','Die gewählte Zeit ist vorbei');
  await button('Jetzt installieren').click();
  await page.evaluate(()=>{window.server.offer='different'});
  await dialog.getByRole('alert').waitFor();
  check(await confirm('Jetzt installieren').isDisabled(),'Stale confirmation must be refused');
  await page.keyboard.press('Escape');
  await page.evaluate(()=>{window.server.bridge_blocked=true;window.server.offer=null});
  await says('Dieses Update lässt sich nicht installieren','Mail- und Kalenderdiensten');
  check(await button('Jetzt installieren').count()===0,'Incompatible bridge accepted');
  await page.evaluate(()=>{window.server.bridge_blocked=false;window.server.invalid=true;window.server.offer=null});
  await says('Dieses Update lässt sich nicht installieren',manager==='helm'?'Es ist abgelaufen.':'Die Prüfung ist fehlgeschlagen.');
  check(await button('Jetzt installieren').count()===0&&await page.evaluate(()=>window.actions.length===4),'Invalid release accepted');
 }
 // The real settings page keeps the card while no answer comes at all: that says nothing about her role.
 // After reconnection, reload the new bundle once without booking again.
 let role='admin', documents=0, bookings=0;
 const pending={available:true,manager:'docker',planning:true,renews:true,mode:'download',zone:null,hour:0,offer:'fixture',
  current:{version:'one',sequence:1},candidate:{version:'two',sequence:2},downloaded:2,phase:'downloaded'};
 let status=pending;
 const url=origin+'/?app=settings&section=updates';
 await page.route('**/api/**',route=>{
  const req=route.request(), path=new URL(req.url()).pathname;
  if (path==='/api/me') return role ? route.fulfill({json:{user:{id:'10000000-0000-4000-8000-000000000001',
   name:'Demo',csrf:'fixture',admin:role==='admin',account_role:role}}}) : route.abort();
  if (path==='/api/server-updates') {
   if (req.method()==='POST') {
    bookings++;
    status={...pending,phase:'waiting',active:1,plan:{id:'one',start:1,end:4102444800}};
    return route.fulfill({json:{accepted:true}});
   }
   return role ? route.fulfill({json:status}) : route.abort();
  }
  if(path==='/api/notifications/feed')return route.fulfill({json:{next:null,unread:1,items:[{id:7,task_id:null,title:'Neue Lumen-Version: two',
   body:'Details unter Einstellungen → Verwaltung → Serverupdates. '+backup,source_key:'server-update:2',origin:{},
   created:'2026-01-01T00:00:00Z',kind:'message',read:false,archived:false,snoozed_until:null,state_revision:1,attention:false,proactive:false}]}});
  if(path==='/api/notifications/count')return route.fulfill({json:{unread:1,next_change:null}});
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  return route.fulfill({json:path==='/api/health'?{worker:true}:path==='/api/sync-preferences'?{enabled:false}:[]});
 });
 const count=req=>{if(req.resourceType()==='document'&&req.url()===url)documents++;};
 page.on('request',count);
 const focus=()=>page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await page.goto(url);
 await box.getByRole('button',{name:'Ändern',exact:true}).click();
 const policy=box.getByRole('dialog'), initial=page.viewportSize();
 await policy.locator('select').first().selectOption('automatic');
 for(const [theme,width] of [['graphite',1440],['atelier',375],['atelier',1440],['graphite',375]]){
  await page.setViewportSize({width,height:920});
  await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);
  await policy.getByText('Das Update wartet, solange die Serversicherung läuft.').waitFor();
  check(await policy.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Policy overflows at '+width);
  if(capture)await capture('policy-'+theme+'-'+width);
 }
 await page.keyboard.press('Escape');
 if(initial)await page.setViewportSize(initial);
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('dialog').getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('button',{name:'Update abbrechen'}).waitFor();
 role=null;
 const unanswered=page.waitForEvent('requestfailed',{predicate:req=>new URL(req.url()).pathname==='/api/me',timeout:10000});
 await focus();
 await unanswered;
 await says('Update wird installiert','Lumen ist gerade kurz nicht erreichbar. Diese Seite macht von selbst weiter.');
 await page.getByText('Verbindung unterbrochen. Lumen verbindet sich automatisch erneut.').waitFor();
 check(await hero.isVisible()&&page.url()===url,'Lost the card or its route while offline');
 status={...pending,phase:'complete',candidate:null,current:pending.candidate,message:'Das Update ist installiert und Lumen ist bereit.'};
 role='admin';
 await Promise.all([page.waitForEvent('load',{timeout:10000}),focus()]);
 await box.getByText('Das Update ist installiert.',{exact:true}).waitFor();
 check(documents===2&&bookings===1,'Expected one reload after a single booking');
 // She looks at another page of the settings while the server switches: coming back loads the new bundle too.
 status=pending;
 await page.goto(url);
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('dialog').getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('button',{name:'Update abbrechen'}).waitFor();
 await page.locator('.settings-back').click();
 await box.waitFor({state:'hidden'});
 status={...pending,phase:'complete',candidate:null,current:pending.candidate,message:'Das Update ist installiert und Lumen ist bereit.'};
 await Promise.all([page.waitForEvent('load',{timeout:10000}),
  page.locator('.settings-entry').filter({hasText:'Serverupdates'}).click()]);
 await box.getByText('Das Update ist installiert.',{exact:true}).waitFor();
 check(bookings===2,'Expected no further booking');
 // The notice of a new version leads straight to this page, although the server names no source for it.
 await page.goto(origin+'/?app=notifications');
 await page.locator('.notification-card',{hasText:'Neue Lumen-Version: two'}).getByRole('button',{name:'Öffnen',exact:true}).click();
 await page.waitForURL(u=>u.searchParams.get('app')==='settings'&&u.searchParams.get('section')==='updates');
 await box.waitFor();
 role='member';
 await focus();
 await box.waitFor({state:'detached'});
 await page.waitForURL(u=>u.searchParams.get('section')!=='updates');
 page.off('request',count);
 return 'ok';
}
