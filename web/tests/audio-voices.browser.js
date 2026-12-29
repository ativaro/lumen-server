async page => {
  // Audio Studio round 4 on the synthetic page web/tests/audio-studio.html: the voices of a recording get names.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const errors=[],images=[];page.on('pageerror',error=>errors.push(error.message));
  page.setDefaultTimeout(15000);
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/tests/audio-studio.html');
  const voices=page.getByRole('region',{name:'Stimmen',exact:true});await voices.waitFor();
  await page.evaluate(()=>{const mocked=window.fetch;window.__calls=[];window.fetch=(input,init={})=>{window.__calls.push({path:new URL(input,location.origin).pathname,method:init.method||'GET',body:typeof init.body==='string'?JSON.parse(init.body):null});return mocked(input,init);};});
  const saved=async()=>{for(let i=0;i<50;i++){const put=(await page.evaluate(()=>window.__calls.filter(c=>c.method==='PUT'&&c.path.startsWith('/api/media/records/')))).at(-1);if(put)return put.body;await page.waitForTimeout(50);}};
  const shoot=async name=>{const path='output/playwright/audio-voices/'+name+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);};
  await voices.getByText('Lumen hört 2 Stimmen. Hör je eine Probe und gib ihnen Namen.',{exact:true}).waitFor();
  assert((await page.locator('.audio-transcript-segment .audio-speaker').allInnerTexts()).slice(0,3).join('|')==='Stimme 1|Stimme 2|Stimme 1','Speakers are not shown at their Stellen');
  assert(!/\*\*/.test(await page.locator('.audio-transcript-reading').innerText()),'The marker of a speaker is shown as text');

  // A sample plays where the voice speaks longest.
  await voices.getByRole('button',{name:'Probe von Stimme 2 anhören',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('audio.audio-native').currentTime>=9);
  await page.evaluate(()=>document.querySelector('audio.audio-native').pause());

  // A name for Stimme 2: it stands in every Stelle and is saved with the recording at once.
  await voices.getByRole('button',{name:/^Stimme 2/}).click();
  const dialog=page.getByRole('dialog',{name:'Wer ist Stimme 2?',exact:true});await dialog.waitFor();
  await dialog.getByText('„Brenner liegt bei 14.800 Euro, mit Einbau. Holzwerk Nord bei 13.200, aber ohne die Arbeitsplatte aus Eiche.“',{exact:true}).waitFor();
  await dialog.getByRole('textbox',{name:'Name',exact:true}).fill('Anna: Chefin');
  await dialog.getByRole('button',{name:'Zuordnen',exact:true}).click();
  await dialog.getByRole('alert').getByText('Bitte einen Namen ohne Sternchen, Doppelpunkt oder eckige Klammern eingeben.',{exact:true}).waitFor();
  for(const [theme,width] of [['graphite',1440],['atelier',390]]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:900});
    assert(await dialog.evaluate(node=>node.scrollWidth<=node.clientWidth),'Name dialog clips at '+theme+'/'+width);await shoot('name-dialog-'+theme+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await dialog.getByRole('textbox',{name:'Name',exact:true}).fill('Anna');
  await dialog.getByRole('button',{name:'Zuordnen',exact:true}).click();await dialog.waitFor({state:'hidden'});
  await page.getByText('Stimme 2 heißt jetzt Anna. Der Name steht in 5 Stellen.',{exact:true}).waitFor();
  let body=await saved();
  assert(body&&body.text.includes('[00:09] **Anna:** Brenner')&&!body.text.includes('**Stimme 2:**')&&body.revision===1,'Name not saved with the recording: '+JSON.stringify(body)?.slice(0,200));
  await voices.getByRole('button',{name:/^Anna/}).waitFor();

  // Ben for the other voice; then all voices have a name.
  await voices.getByRole('button',{name:/^Stimme 1/}).click();
  await page.getByRole('dialog',{name:'Wer ist Stimme 1?',exact:true}).getByRole('textbox',{name:'Name',exact:true}).fill('Ben');
  await page.getByRole('dialog',{name:'Wer ist Stimme 1?',exact:true}).getByRole('button',{name:'Zuordnen',exact:true}).click();
  await voices.getByText('Alle Stimmen haben einen Namen.',{exact:true}).waitFor();
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [390,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth),'Page scrolls sideways at '+theme+'/'+width);
    await shoot('voices-'+theme+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});

  // Correcting: one Stelle moves to the other voice; the time marks and the other Stellen stay.
  await page.getByRole('button',{name:'Korrigieren',exact:true}).click();
  await page.getByRole('combobox',{name:'Stimme der Stelle 00:00',exact:true}).selectOption('Anna');
  await page.getByRole('button',{name:'Fertig',exact:true}).click();
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  for(let i=0;i<50&&!(await saved())?.text.startsWith('[00:00] **Anna:** Gut');i++)await page.waitForTimeout(50);
  body=await saved();
  assert(body.text.startsWith('[00:00] **Anna:** Gut, dann fangen wir an.')&&body.text.includes('\n\n[00:21] **Ben:** Die Arbeitsplatte'),'Moving a Stelle changed more than its voice');

  // The same name for both voices makes them one; with one voice left there is nothing to tell apart.
  await voices.getByRole('button',{name:/^Ben/}).click();
  const ben=page.getByRole('dialog',{name:'Ben',exact:true});
  await ben.getByRole('textbox',{name:'Name',exact:true}).fill('Anna');await ben.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByText('Anna gab es schon. Beide Stimmen sind jetzt eine.',{exact:true}).waitFor();
  await voices.waitFor({state:'detached'});
  body=await saved();
  assert(!body.text.includes('**Ben:**')&&(body.text.match(/\*\*Anna:\*\*/g)||[]).length===9,'Merged voices left another name');
  // Where this server cannot speak, the reason stands there instead of the download; the administration also reads
  // where the limit is set.
  const why='Die Sprachausgabe geht auf diesem Server noch nicht: Lumen darf hier weniger als die nötigen 6 GB Arbeitsspeicher nutzen.';
  for(const admin of [false,true]){
    await page.goto(origin+'/tests/audio-studio.html'+(admin?'?admin=1':''));
    await page.getByRole('button',{name:'Hörstücke & Radio',exact:true}).click();
    const voice=page.locator('details.audio-voice');await voice.locator('summary').click();
    await voice.getByText(why,{exact:true}).waitFor({timeout:5000});
    assert(!await voice.getByRole('button',{name:'Stimme installieren',exact:true}).count(),'A voice is offered that cannot speak');
    assert(await voice.getByText('LUMEN_WORKER_MEMORY').count()===(admin?1:0),'Who reads where the limit is set, admin '+admin);
    await shoot('cannot-speak'+(admin?'-admin':''));
  }
  assert(!errors.length,errors.join('\n'));
  return {passed:true,images};
}
