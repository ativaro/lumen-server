async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/events/stream')return route.fulfill({status:204});
    // A null entry in the note list is a display error of exactly one view.
    const data={'/api/me':{user:{id:'test',name:'Probe',admin:true,csrf:'fixture'},can_create:true},'/api/conversations':{items:[],next:null},
      '/api/chats/linked':{places:[],chats:[],names:{}},'/api/documents':[null]}[path]??[];
    return route.fulfill({json:data});
  });
  await page.goto(origin+'/?app=note');
  const failed=page.getByRole('alert').filter({hasText:'Diese Ansicht konnte nicht angezeigt werden.'});
  await failed.getByRole('button',{name:'Neu laden',exact:true}).waitFor({timeout:12000});
  await page.screenshot({path:'output/playwright/error-boundary/note.png',animations:'disabled'});
  await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Gespräche',exact:true}).click();
  await page.getByRole('textbox',{name:'Nachricht an Lumen'}).waitFor({timeout:12000});
  if(await failed.count())throw Error('The display error follows into another view');
  return {passed:true,synthetic:true};
}
