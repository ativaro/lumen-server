// Synthetic project conversation, with the same API shapes as the server tests.
async (page, capture) => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
  const project='40000000-0000-4000-8000-000000000001',turn='40000000-0000-4000-8000-000000000002';
  const base={id:turn,conversation_id:turn,can_write:true,kind:'assistant',state:'completed',revision:2,generation:1,
    prompt:'Vergleiche die bisherigen Offerten.',result:'Die beiden bisherigen Offerten unterscheiden sich im Liefertermin.',
    title:'Offerten vergleichen',created:'2026-11-01T12:00:00Z',updated:'2026-11-01T12:01:00Z',attachments:[],
    project_context:{id:project,title:'Renovierung',revision:2}};
  let task=base,files=[{id:'40000000-0000-4000-8000-000000000003',revision:1,title:'Offerte C.pdf',deferred:false}];
  const errors=[],sent=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname,method=route.request().method();
    const send=json=>route.fulfill({json});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/me')return send({user:{id:'qa',name:'QA',email:'qa@example.invalid',csrf:'qa'},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/conversations')return send({items:[task],next:null});
    if(path==='/api/tasks'&&method==='POST'){
      const body=route.request().postDataJSON();sent.push(body);
      task={...base,id:'40000000-0000-4000-8000-000000000005',parent_id:turn,prompt:body.prompt,result:'Die dritte Offerte ist berücksichtigt.'};
      files=[];return send(task);
    }
    if(path.endsWith('/file-updates')){
      if(method==='POST'){
        const body=route.request().postDataJSON(),ids=body.files.map(f=>f.id);
        files=body.action==='skip'?files.filter(f=>!ids.includes(f.id)):files.map(f=>ids.includes(f.id)?{...f,deferred:true}:f);
      }
      return send({files});
    }
    if(path.endsWith('/history'))return send([task]);
    if(path.endsWith('/sources'))return send({items:[],unavailable:0});
    if(path==='/api/conversations/'+turn||path==='/api/tasks/'+task.id)return send(task);
    if(path==='/api/tasks')return send([task]);
    return send([]);
  });
  await page.goto(origin+'/?app=conversations&task='+turn);
  const box=page.getByRole('complementary',{name:'Neue Projektdateien'});
  await box.getByText('Offerte C.pdf').waitFor();
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    await page.evaluate(()=>document.fonts.ready);
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Page overflows');
    await capture(width);
  }
  await box.getByRole('button',{name:'Später',exact:true}).click();
  await page.reload();
  await box.getByRole('button',{name:'Zurückgestellte Dateien (1)'}).waitFor();
  files.push({id:'40000000-0000-4000-8000-000000000004',revision:1,title:'Anhang.pdf',deferred:false});
  await page.evaluate(()=>window.dispatchEvent(new Event('lumen-project-files')));
  await box.getByText('Anhang.pdf').waitFor();
  await box.getByRole('button',{name:'Überspringen'}).click();
  await box.getByRole('button',{name:'Zurückgestellte Dateien (1)'}).click();
  const prompt='Vergleiche jetzt alle drei Termine.';
  await page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true}).fill(prompt);
  await box.getByRole('button',{name:'Frage mit Dateien senden'}).click();
  await page.locator('.conversation-transcript p').filter({hasText:/^Die dritte Offerte ist berücksichtigt.$/}).first().waitFor();
  if(sent.length!==1||sent[0].prompt!==prompt||sent[0].parent_id!==turn||sent[0].attachments.length!==1||sent[0].attachments[0].id!=='40000000-0000-4000-8000-000000000003')throw Error('Wrong sources or prompt');
  if(errors.length)throw Error(errors.join('\n'));
}
