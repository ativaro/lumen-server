// No provider account or real mailbox. Open the production client in a fresh callback tab.
async (page, capture) => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
  const account={id:'71000000-0000-4000-8000-000000000001',title:'Mein Outlook',address:'fixture@example.test',auth_provider:'microsoft',preferences:{},revision:1};
  const flow={id:'71000000-0000-4000-8000-000000000002',provider:'microsoft',purpose:'mail',account_id:account.id,address:account.address,state:'ready'};
  const errors=[],writes=[];
  let confirmed=false,authorized=true;
  page.on('pageerror',e=>errors.push(e.message));await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const req=route.request(),path=new URL(req.url()).pathname,send=json=>route.fulfill({json});
    if(req.method()!=='GET')writes.push([path,req.postDataJSON()]);
    if(path==='/api/inbox/oauth/callback/microsoft')return route.fulfill({status:303,headers:{location:'/?app=inbox&area=accounts&oauth=review','referrer-policy':'no-referrer'}});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': test\n\n'});
    if(path==='/api/me')return send({user:{id:'test',name:'Test',email:'test@example.invalid',csrf:'synthetic',admin:true},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/inbox/accounts')return send([confirmed?{...account,read_check:{state:'ok',count:1}}:account]);
    if(path==='/api/inbox/preferences')return send({});
    if(path==='/api/conversations')return send({items:[],next:null});
    if(path==='/api/inbox/oauth/ready')return send(authorized&&!confirmed?[flow]:[]);
    if(path==='/api/inbox/oauth/flows/'+flow.id+'/confirm'){confirmed=true;return send(account);}
    return send([]);
  });
  await page.goto(origin+'/api/inbox/oauth/callback/microsoft?code=synthetic&state=synthetic');
  const button=page.getByRole('button',{name:'Verbindung erneuern',exact:true});
  await button.waitFor();if(writes.some(([p])=>p.includes('/confirm')))throw Error('Implicit confirmation');
  await page.reload();await button.waitFor();
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900}); await page.evaluate(()=>document.fonts.ready);
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Overflow');
    await capture(width);
  }
  await button.click();await page.getByRole('status').filter({hasText:'Verbunden. Eine Mail gefunden.'}).waitFor();
  const confirmations=writes.filter(([p])=>p.endsWith('/confirm'));
  if(confirmations.length!==1||confirmations[0][1].title!==account.title||confirmations[0][1].store_credentials!==true)throw Error('Wrong confirmation');
  confirmed=false;authorized=false;await page.goto(origin+"/?app=inbox&area=accounts&oauth=review");
  await page.getByText(/In dieser Sitzung ist keine Anmeldung/).waitFor();
  if(await button.count()||errors.length)throw Error('Unexpected access or browser error: '+errors.join(','));
}
