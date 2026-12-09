async page => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  page.setDefaultTimeout(8000);
  await page.unrouteAll({behavior:'wait'});
  const origin = new URL(page.url()).origin;
  page.removeAllListeners('dialog');page.removeAllListeners('pageerror');
  const phase = 'after';
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  const id = '10000000-0000-4000-8000-000000000001';
  const now = '2026-10-19T10:00:00Z';
  const project = {id,title:'Angebote und Grundlagen für eine nachvollziehbare Entscheidung',notes:'Originale bleiben an ihrem Ort.',revision:1,archived:false,role:'manager',updated:now};
  const blank = {notes:'',goal:'',attachments:[],depends:[],done:false,archived:false,revision:1,state:'open'};
  const initiative = {...blank,id:'10000000-0000-4000-8000-000000000002',parent_id:id,kind:'initiative',title:'Angebote prüfen'};
  const task = {...blank,id:'10000000-0000-4000-8000-000000000003',parent_id:initiative.id,kind:'manual',title:'Unterlagen vergleichen'};
  const writes = [], errors = [], fonts = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => { if (/\.woff2?(\?|$)/.test(response.url())) fonts.push({status:response.status(),url:response.url()}); });
  await page.route('**/api/**', async route => {
    const request=route.request(), path=new URL(request.url()).pathname, method=request.method(); let data=[];
    if (method !== 'GET') writes.push({path,body:request.postDataJSON()});
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if (path === '/api/me') data={user:{id:'fixture',name:'Alex',email:'projects@test.invalid',csrf:'fixture',admin:true},can_create:true};
    if (path === '/api/conversations') data={items:[],next:null};
    if (path === '/api/chats/linked') data={places:[],chats:[],names:{}};
    if (path === '/api/project-collections') data={items:[project],next_offset:null};
    if(path.endsWith('/question-sources'))data={project,items:[],next_offset:null};
    if(path.startsWith('/api/project-collections/')&&path.endsWith('/conversations'))data={items:[],next_offset:null};
    if (path === '/api/project-collections/'+id) {
      if (method === 'PUT') {
        const body=request.postDataJSON();
        if (body.revision !== project.revision) return route.fulfill({status:409,json:{detail:'Projekt inzwischen geändert. Bitte neu laden.'}});
        Object.assign(project,body,{revision:project.revision+1});
        data=project;
      } else data={project,links:[],next_offset:null};
    }
    if (path === '/api/projects/'+id) data={project:{...blank,...project,kind:'project',parent_id:null},role:'manager',items:[initiative,task],notes:[],files:[],tasks:[]};
    if(path==='/api/project-collections/'+id+'/tasks')data={items:task.archived===(new URL(request.url()).searchParams.get('trashed')==='true')?[task]:[]};
    if (path === '/api/project-collections/'+id+'/tasks/'+task.id+'/archive') {
      const body=request.postDataJSON();
      if (body.revision !== task.revision) return route.fulfill({status:409,json:{detail:'Eintrag inzwischen geändert.'}});
      Object.assign(task,body,{revision:task.revision+1});data=task;
    }
    await route.fulfill({json:data});
  });
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+'/?app=projects&project='+id);
  const content = page.locator('.lpc-detail>article');
  await content.getByRole('heading',{name:project.title,exact:true}).waitFor();
  await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
  await content.locator('.lpn-project-menu > summary').click();
  const before=writes.length;
  if (phase === 'after') {
  await content.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
  let dialog=page.getByRole('dialog',{name:'Lumen Projekte · Papierkorb',exact:true});
  await page.screenshot({path:'output/playwright/project-parity/after-dialog-graphite-de-1440.png',fullPage:true});
  assert(await dialog.getByRole('button',{name:'Abbrechen',exact:true}).evaluate(element=>element===document.activeElement),'Cancel is not the default focus');
  await page.keyboard.press('Escape');
  assert(writes.length===before&&!project.archived,'Escape changed project');
  await content.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
  await dialog.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
  await content.getByText('Im Papierkorb – Originalinhalte bleiben erhalten.',{exact:true}).waitFor();
  assert(project.archived,'Project was not trashed');
  await content.getByRole('button',{name:'Wiederherstellen',exact:true}).click();
  await page.getByRole('dialog',{name:'Lumen Projekte · Wiederherstellen',exact:true}).getByRole('button',{name:'Wiederherstellen',exact:true}).click();
  await content.getByRole('button',{name:'In den Papierkorb',exact:true}).waitFor();
  assert(!project.archived&&project.notes==='Originale bleiben an ihrem Ort.','Restore changed source data');
  }
  await page.evaluate(()=>document.fonts.ready);
  const matrix=[];
  for (const theme of ['glass','graphite','atelier','midnight']) {
    await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
    for (const language of ['de','en']) {
      await page.getByLabel('Sprache / Language',{exact:true}).selectOption(language);
      for (const width of [390,1440]) {
        await page.setViewportSize({width,height:960});
        await page.evaluate(()=>document.fonts.ready);
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow '+theme+language+width);
        const font=await page.evaluate(()=>({family:getComputedStyle(document.body).fontFamily,loaded:[...document.fonts].filter(face=>face.family.includes('DM Sans')&&face.status==='loaded').length,check:document.fonts.check('14px "DM Sans"'),window:getComputedStyle(document.documentElement).getPropertyValue('--window')}));
        assert(font.family.includes('DM Sans')&&font.loaded>0&&font.check,'Original DM Sans font not loaded');
        const tokens=await page.evaluate(()=>{const root=getComputedStyle(document.documentElement),project=getComputedStyle(document.querySelector('.lpc-page'));return ['--text','--muted','--accent','--line'].map(name=>({name,root:root.getPropertyValue(name).trim(),project:project.getPropertyValue(name).trim()}));});
        assert(phase==='before'||tokens.every(token=>token.root===token.project),'Project overrides central theme '+theme);
        const path='output/playwright/project-parity/'+phase+'-'+theme+'-'+language+'-'+width+'.png';
        await page.screenshot({path,fullPage:true});
        matrix.push({theme,language,width,font,tokens,path});
        if(phase==='after'&&theme==='atelier'&&language==='en'&&width===390){
          await content.getByRole('button',{name:'Move to trash',exact:true}).click();
          const modal=page.getByRole('dialog',{name:'Lumen Projects · Trash',exact:true});
          await modal.waitFor();await page.screenshot({path:'output/playwright/project-parity/after-dialog-atelier-en-390.png',fullPage:true});
          const visible=await modal.getByRole('button',{name:'Move to trash',exact:true}).boundingBox();
          assert(visible&&visible.x>=0&&visible.x+visible.width<=390&&visible.y+visible.height<=960,'Confirmation action clipped');
          await modal.getByRole('button',{name:'Cancel',exact:true}).click();await modal.waitFor({state:'hidden'});
        }
      }
    }
  }
  await page.getByLabel('Sprache / Language',{exact:true}).selectOption('de');
  await page.setViewportSize({width:1440,height:960});
  if (phase === 'after') {
  await page.locator('.lpj-tabs').getByRole('button',{name:'Aufgaben',exact:true}).click();
  const detail=page.getByRole('complementary',{name:'Aufgabe bearbeiten',exact:true});
  await detail.getByRole('button',{name:'In Papierkorb',exact:true}).click();
  assert(task.archived&&!initiative.archived,'Task trash changed parent');
  await page.getByRole('button',{name:'Papierkorb',exact:true}).click();
  await detail.getByRole('button',{name:'Wiederherstellen',exact:true}).click();
  assert(!task.archived,'Task restore failed');
  }
  assert(!errors.length,errors.join('\n'));
  return {passed:true,writes:writes.length,project_revision:project.revision,task_revision:task.revision,font_responses:fonts,matrix};
}
