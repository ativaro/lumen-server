async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],writes=[];
  let diagnostics=0,failed=false,empty=false;
  const now=new Date().toISOString();
  let row={id:1,task_id:'10000000-0000-4000-8000-000000000001',title:'Geänderte Lieferung erkannt',body:'Die Lieferung kommt am **Dienstag**.',
    created:now,updated:now,kind:'suggestion',origin:{kind:'project',id:'20000000-0000-4000-8000-000000000001'},
    source_current:true,evidence:[{id:'30000000-0000-4000-8000-000000000001',kind:'note',revision:2,quote:'Die Lieferung kommt am Dienstag.'}],
    resolved:false,read:false,archived:false,snoozed_until:null,state_revision:1,attention:true,proactive:true};
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname;
    const send=json=>route.fulfill({json});
    if(request.method()!=='GET'){
      assert(path==='/api/notifications/1'&&request.method()==='POST','Unexpected write '+path);
      const body=request.postDataJSON();assert(body.revision===row.state_revision,'Current revision required');
      writes.push(body);row={...row,...body,state_revision:row.state_revision+1};return send(row);
    }
    if(path==='/api/day-watch')return send({routine:null,quiet:{from:22,until:7,timezone:'Europe/Zurich'},proactive_push:false,preferences_revision:0,today:{looks:0,quiet:0,seen:0,runs:0,held:0,last:null},cost:{input:0,output:0,reasoning:0,cache_read:0},model_budget:{remaining:94,limit:96},acts:{levels:[],house_service:null,houses:[],revision:0,switch:false},learned:[],notices:[],silent:[],initiatives:[]});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/notifications/feed'){
      if(failed)return route.fulfill({status:503,json:{detail:'Temporär nicht erreichbar'}});
      if(url.searchParams.get('view')==='proactive')assert(url.searchParams.get('limit')==='5','Today is bounded');
      return send({items:empty?[]:[row],next:null});
    }
    if(path==='/api/notifications/1/context')return send({prompt:'Besprich mit mir diese ausgewählte Lumen-Mitteilung. Geänderte Lieferung erkannt',parent_id:null,origin:row.origin});
    if(path==='/api/notifications')return send({items:[row],next:null,unread:1});
    if(path==='/api/devices'||path==='/api/system'){diagnostics++;return send(path.endsWith('devices')?[]:{unavailable:true})}
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/routines','/api/services','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  const main=page.locator('#main-content'),result=main.locator('.today-results');
  await result.getByRole('heading',{name:row.title,exact:true}).waitFor();
  assert(diagnostics===0,'Closed diagnostics must not poll');
  assert(await result.locator('.answer strong').innerText()==='Dienstag','Real result body is rendered');
  await result.getByText('Verwendete Quellen',{exact:false}).click();
  assert(await result.getByRole('blockquote').innerText()==='Die Lieferung kommt am Dienstag.','Versioned source quote visible');
  await result.getByRole('button',{name:'In einer Stunde',exact:true}).click();
  await result.locator('.notification-card').waitFor({state:'detached'});
  assert(writes.length===1&&writes[0].snoozed_until,'Snooze uses shared state mutation');
  row={...row,snoozed_until:null};await page.reload();await result.getByRole('heading',{name:row.title,exact:true}).waitFor();
  await result.getByRole('button',{name:'Erledigen',exact:true}).click();
  await result.locator('.notification-card').waitFor({state:'detached'});
  assert(row.resolved,'Completed on shared notification');
  row={...row,resolved:false};await page.reload();await result.getByRole('heading',{name:row.title,exact:true}).waitFor();
  await result.getByRole('button',{name:'Mit Lumen besprechen',exact:true}).click();
  await page.waitForURL(/app=conversations/);
  assert((await page.locator('.conversation-composer textarea').inputValue()).includes(row.title),'Discussion retains selected result');
  assert(writes.length===2,'Opening discussion must not submit a job');
  failed=true;await page.goto(origin+'/?app=home');await result.getByRole('alert').waitFor();
  assert(await result.getByText('Hier ist gerade alles ruhig.',{exact:true}).count()===0,'Failure must not claim quiet success');
  failed=false;empty=true;await result.getByRole('button',{name:'Erneut versuchen',exact:true}).click();
  await result.getByText('Hier ist gerade alles ruhig.',{exact:true}).waitFor();
  empty=false;row={...row,title:'Ergebnis nicht mehr aktuell',body:'Eine Quelle ist nicht mehr freigegeben.',source_current:false,origin:{},task_id:null,evidence:[]};
  await page.reload();await result.getByRole('heading',{name:row.title,exact:true}).waitFor();
  assert(await result.getByRole('button',{name:'Mit Lumen besprechen',exact:true}).isDisabled(),'Revoked source cannot enter a new conversation');
  for(const width of [1440,1024,390])for(const theme of ['glass','graphite','atelier','midnight']){
    await page.setViewportSize({width,height:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+width+theme);
  }
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,sourceQuote:true,snooze:true,resolved:true,discussion:true,errorRecovery:true,revoked:true,diagnosticsLazy:true,themes:4,widths:3,writes};
}
