async page => {
  // Audio Studio round 3 on the synthetic page web/tests/audio-studio.html: note in Notes, Lumen's summary, project material.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const errors=[],images=[];page.on('pageerror',error=>errors.push(error.message));
  page.setDefaultTimeout(15000);
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/tests/audio-studio.html');
  await page.getByRole('textbox',{name:'Titel der Aufnahme',exact:true}).waitFor();
  await page.getByText('Noch nicht verknüpft.',{exact:true}).waitFor();
  await page.evaluate(()=>{const mocked=window.fetch;window.__calls=[];window.fetch=(input,init={})=>{window.__calls.push({path:new URL(input,location.origin).pathname,method:init.method||'GET',body:typeof init.body==='string'?JSON.parse(init.body):null});return mocked(input,init);};});
  const calls=(path,method='POST')=>page.evaluate(([path,method])=>window.__calls.filter(call=>call.method===method&&call.path.endsWith(path)),[path,method]);
  const shoot=async name=>{const path='output/playwright/audio-notes/'+name+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);};
  const record='60000000-0000-4000-8000-000000000001',recording='40000000-0000-4000-8000-000000000001',kitchen='80000000-0000-4000-8000-000000000001';

  // The whole text as a note, in a collection and as project material; the time marks stay.
  await page.getByRole('button',{name:'Notiz anlegen',exact:true}).click();
  const note=page.getByRole('dialog',{name:'Notiz in Lumen Notes anlegen',exact:true});await note.waitFor();
  assert(await note.getByRole('radio',{name:'Ganzer Text',exact:true}).isChecked(),'The whole text is not the first choice');
  assert(await note.getByRole('checkbox',{name:/Zeitmarken behalten/}).isChecked(),'Time marks are not kept by default');
  const project=note.getByRole('combobox',{name:'Als Material zum Projekt',exact:true});
  await project.locator('option',{hasText:'Küche'}).waitFor({state:'attached'});
  assert((await project.locator('option').allInnerTexts()).join('|')==='Kein Projekt|Küche','A project the person may only read is offered');
  await note.getByRole('combobox',{name:'Sammlung in Notes',exact:true}).selectOption('Wohnung');
  await project.selectOption({label:'Küche'});
  for(const [theme,width] of [['graphite',1440],['atelier',390]]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:900});
    assert(await note.evaluate(node=>node.scrollWidth<=node.clientWidth),'Note dialog clips at '+theme+'/'+width);await shoot('note-dialog-'+theme+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await note.getByRole('button',{name:'Notiz anlegen',exact:true}).click();
  await note.waitFor({state:'hidden'});
  await page.getByText('Notiz angelegt: Küche: Angebote vergleichen',{exact:false}).waitFor();
  const [made]=await calls('/media/records/'+record+'/note');
  assert(made&&made.body.revision===1&&made.body.marks===true&&made.body.collection==='Wohnung'&&made.body.summary===null&&made.body.request_id,'Note request: '+JSON.stringify(made));
  const [material]=await calls('/project-collections/'+kitchen+'/links');
  assert(material&&material.body.kind==='note'&&material.body.revision===3,'Note did not become project material: '+JSON.stringify(material));
  const chip=page.getByRole('link',{name:'Notiz: Küche: Angebote vergleichen',exact:true});await chip.waitFor();
  assert(/\?app=note&document=[0-9a-f-]{36}$/.test(await chip.getAttribute('href')),'Note chip does not open the note');

  // The recording as material of a project; a project the person may only read is not offered.
  await page.getByRole('button',{name:'Zum Projekt',exact:true}).click();
  const projects=page.getByRole('dialog',{name:'Aufnahme als Material zum Projekt',exact:true});await projects.waitFor();
  const kitchenButton=projects.getByRole('button',{name:/^Küche/});await kitchenButton.waitFor();
  assert(!await projects.getByRole('button',{name:/Garten/}).count(),'A read-only project is offered');
  assert(await kitchenButton.getAttribute('aria-pressed')==='false','Recording counts as material already');
  await kitchenButton.click();
  await page.waitForFunction(()=>document.querySelector('.audio-project-list button')?.getAttribute('aria-pressed')==='true');
  const [file]=(await calls('/project-collections/'+kitchen+'/links')).slice(1);
  assert(file&&file.body.kind==='file'&&file.body.resource_id===recording&&file.body.revision===4,'Recording link: '+JSON.stringify(file));
  await projects.getByRole('button',{name:'Fertig',exact:true}).click();await projects.waitFor({state:'hidden'});
  await page.getByRole('link',{name:'Material im Projekt: Küche',exact:true}).waitFor();
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [390,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth),'Page scrolls sideways at '+theme+'/'+width);
    await shoot('linked-'+theme+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});

  // Lumen writes the summary first; the note follows once it is there, from exactly that summary.
  await page.getByRole('button',{name:'Notiz anlegen',exact:true}).click();await note.waitFor();
  await note.getByRole('radio',{name:/Zusammenfassung mit Beschlüssen/}).check();
  await note.getByText('Lumen schreibt sie dabei. Der Text geht dafür an deine eingerichtete Text-KI.',{exact:true}).waitFor();
  await note.getByRole('button',{name:'Notiz anlegen',exact:true}).click();await note.waitFor({state:'hidden'});
  await page.getByText('Lumen schreibt die Zusammenfassung. Danach entsteht die Notiz.',{exact:true}).waitFor();
  const [script]=await calls('/media/script');
  assert(script&&script.body.mode==='meeting'&&script.body.text.startsWith('[00:00] **Stimme 1:** Gut, dann fangen wir an.'),'Summary was not asked for this text');
  assert((await calls('/media/records/'+record+'/note')).length===1,'Note made before the summary was there');
  await page.getByText('Notiz angelegt: Küche: Angebote vergleichen – Zusammenfassung',{exact:false}).waitFor({timeout:40000});
  const [,fromSummary]=await calls('/media/records/'+record+'/note');
  assert(fromSummary&&/^[0-9a-f-]{36}$/.test(fromSummary.body.summary||''),'Note did not take the summary: '+JSON.stringify(fromSummary));
  await page.getByRole('link',{name:'Notiz: Küche: Angebote vergleichen – Zusammenfassung',exact:true}).waitFor();
  // A recording too large for one request goes up in parts, and the page says how far it is.
  await page.evaluate(()=>{const input=document.querySelector('input[aria-label="Aufnahme hochladen"]'),data=new DataTransfer();
    data.items.add(new File([new Uint8Array(65*1024**2)],'Lange Vorlesung.wav',{type:'audio/wav'}));input.files=data.files;input.dispatchEvent(new Event('change',{bubbles:true}));});
  await page.getByText(/^Wird übertragen … [1-9]\d? %$/).waitFor();
  await shoot('large-upload');
  await page.getByRole('textbox',{name:'Titel der Aufnahme',exact:true}).and(page.locator('[value="Lange Vorlesung"]')).waitFor();
  const sent=await page.evaluate(()=>window.__calls.filter(call=>call.path.startsWith('/api/drive/uploads/')&&call.method==='PUT').length);
  assert(sent===17&&!(await calls('/api/files')).length,'A large recording was not sent in parts: '+sent);
  assert(!errors.length,errors.join('\n'));
  return {passed:true,images,notes:2,projectMaterial:true};
}
