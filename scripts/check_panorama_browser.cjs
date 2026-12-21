// Synthetic loopback only: exercise the built UI without reading personal data.
const {execFileSync} = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || '')) throw Error('Loopback and Playwright CLI required');
const code = String.raw`async page => {
 page.setDefaultTimeout(8000);
 await page.unrouteAll({behavior:'wait'});
 const errors=[]; page.on('pageerror',e=>errors.push(e.message));
 const now='2026-10-18T12:00:00Z';
 const note={id:'note',title:'Workshopnotizen',body:'## Nächste Schritte\n\nMaterial prüfen und gemeinsam besprechen.',kind:'note',collection:'',revision:1,updated:now,can_write:true,ai_allowed:true};
 const conversations=Array.from({length:7},(_,i)=>({id:'task-'+i,conversation_id:'chat-'+i,conversation_title:'Gespräch '+(i+1),title:'Gespräch '+(i+1),kind:'assistant',state:'completed',prompt:'Was ist der nächste Schritt?',result:'Wir prüfen zuerst das Material.',created:now,can_write:true}));
 await page.route('**/api/**',async route=>{
  const url=new URL(route.request().url()),p=url.pathname; let value=[];
  if(p==='/api/note-drafts/tags')return route.fulfill({json:{tags:[]}});
  if(route.request().method()!=='GET')throw Error('Unexpected mutation in visual check: '+p);
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')value={user:{id:'panorama-fixture',name:'Panorama',email:'fixture@example.test',admin:true,csrf:'fixture'},can_create:true};
  if(p==='/api/health')value={worker:true};
  if(p==='/api/system')value={unavailable:true};
  if(p==='/api/notifications')value={items:[],unread:0,next:null};
  if(p==='/api/persona')value={presets:[],profile:{}};
  if(p==='/api/sync-preferences')value={enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}};
  if(p==='/api/conversations')value={items:conversations.slice(url.searchParams.has('before')?5:0,url.searchParams.has('before')?7:5),next:url.searchParams.has('before')?null:'task-4'};
  if(p.startsWith('/api/conversations/'))value=conversations.find(x=>x.conversation_id===p.split('/').pop());
  if(p==='/api/tasks')value=conversations;
  if(p.endsWith('/tools'))value=[{id:'step',name:'lumen_notes_read',label:'Notiz lesen',state:'completed',error:null}];
  if(p.endsWith('/sources'))value={items:[],unavailable:0};
  if(p==='/api/documents')value=[note];
  if(p==='/api/documents/note')value=note;
  if(p==='/api/drive/inventory')value={items:[],folders:[],next:null};
  if(p==='/api/files-storage')value={used:0,limit:100000,files:0,application:0};
  if(p==='/api/project-collections')value={items:[],next_offset:null};
  if(p==='/api/code-library')value={items:[],next:null};
  if(p==='/api/photos/settings')value={libraries:[{id:'library',enabled:true,available:true,folder_id:'photo-folder',revision:1,can_manage:true}],enabled:true,available:true,can_create:false};
  if(p==='/api/photos/albums'||p==='/api/photos/places')value={items:[],next_cursor:null};
  if(p==='/api/photos/collections')value={library:0,favorites:0,trash:0};
  if(p==='/api/photos')value={items:[],next_cursor:null,processor_ready:true};
  if(p==='/api/speech/status'||p==='/api/voice/status')value={ready:false};
  if(p==='/api/vault/storage')value={ready:true,legacy:0};
  if(p==='/api/vault/personal')return route.fulfill({status:404,json:{detail:'No synthetic vault'}});
  return route.fulfill({json:value});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 const themes={graphite:'#222529',glass:'#20343f',atelier:'#f2efe8',midnight:'#10151f'};
 const views=['conversations','note','projects','code','media','routines','files','photos','vault','backups','inbox','settings'];
 let checks=0;
 for(const [theme,color] of Object.entries(themes)) {
  await page.setViewportSize({width:1440,height:1000});
  await page.goto('ORIGIN/?app=settings');
  await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
  for(const view of views) {
   await page.goto('ORIGIN/?app='+view);
   await page.locator('.shell[data-page="'+view+'"]').waitFor();
   await page.waitForLoadState('networkidle');
   await page.evaluate(()=>document.fonts.ready);
   const actual=await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--window').trim());
   if(actual!==color)throw Error(theme+'/'+view+' palette mismatch '+actual);
   for(const width of [1440,390,320]) {
    await page.setViewportSize({width,height:1000});
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1))throw Error(theme+'/'+view+' overflow '+width);
    checks++;
   }
   await page.setViewportSize({width:1440,height:1000});
   await page.screenshot({path:'.runtime/panorama/'+theme+'-'+view+'.png',fullPage:true});
  }
 }
 await page.goto('ORIGIN/?app=conversations');
 const recent=page.getByRole('region',{name:'Letzte Gespräche'});
 await recent.getByRole('button',{name:/Gespräch 1/}).waitFor();
 if(await recent.getByRole('button').count()!==6)throw Error('Expected five conversations and More');
 await recent.getByRole('button',{name:'Mehr laden',exact:true}).click();
 await recent.getByRole('button',{name:/Gespräch 7/}).waitFor();
 if(await recent.getByRole('button').count()!==7)throw Error('History did not expand');
 await page.getByRole('button',{name:'Arbeitsschritte',exact:true}).click();
 if(await page.locator('#conversation-steps').isVisible())throw Error('Steps did not close');
 await page.getByRole('button',{name:'Arbeitsschritte',exact:true}).click();
 if(!await page.locator('#conversation-steps').isVisible())throw Error('Steps did not reopen');
 if(errors.length)throw Error('Browser errors: '+errors.join('; '));
 return {status:'PASS',layoutChecks:checks,themes:4,views:views.length};
}`;
let result;
try { result=execFileSync('bash',[cli,'-s=lumen-panorama-20261018','run-code',code.replaceAll('ORIGIN',origin)],{encoding:'utf8'}); }
catch(error) { console.error(error.stdout || error.message); process.exit(1); }
console.log(result.split('### Ran Playwright code')[0]);
if(result.includes('### Error')||!result.includes('### Result'))process.exit(1);
