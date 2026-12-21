// Synthetic loopback: header navigation, theme symbols, and draft protection.
const { execFileSync } = require('node:child_process');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI, origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || '')) throw Error('Loopback and Playwright CLI required');
const code=String.raw`async page => {
 page.setDefaultTimeout(8000);
 await page.unrouteAll({behavior:'wait'});
 page.removeAllListeners('dialog');
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 const now='2026-10-18T12:00:00Z';
 const note={id:'note',title:'Workshopnotizen',body:'## Nächste Schritte\n\nMaterial prüfen und gemeinsam besprechen.',kind:'note',collection:'',revision:1,updated:now,can_write:true,ai_allowed:true};
 const conversations=Array.from({length:7},(_,i)=>({id:'task-'+i,conversation_id:'chat-'+i,conversation_title:'Gespräch '+(i+1),title:'Gespräch '+(i+1),kind:'assistant',state:'completed',prompt:'Was ist der nächste Schritt?',result:'Wir prüfen zuerst das Material.',created:now,can_write:true}));
 await page.route('**/api/**',async route=>{
  const url=new URL(route.request().url()),p=url.pathname; let value=[];
  if(p==='/api/note-drafts/tags')return route.fulfill({json:{tags:[]}});
  if(route.request().method()!=='GET')throw Error('Unexpected mutation in visual check: '+p);
  if(p.endsWith('/events/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')value={user:{id:'panorama-fixture',name:'Panorama',email:'fixture@example.test',admin:true,csrf:'fixture',desktop_app:'projects',capabilities:['projects','drive','notes','conversations']},can_create:true};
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

 const widths=[1800,1024,760,390,320], results=[];
 for(const theme of ['atelier','graphite','glass','midnight']) {
  await page.addInitScript(value=>localStorage.setItem('lumen-appearance',value),theme);
  await page.setViewportSize({width:1800,height:950});
  await page.goto('ORIGIN/?app=projects');
  await page.locator('.header-navigation').waitFor();
  await page.evaluate(()=>document.fonts.ready);
  for(const width of widths) {
   await page.setViewportSize({width,height:950});
   await page.waitForTimeout(120);
   const geometry=await page.locator('.server-nav').evaluate(header=>({
    width:header.scrollWidth, viewport:innerWidth, theme:document.documentElement.dataset.theme,
    visible:[...header.querySelectorAll('.panorama-apps button:not([hidden])')].map(button=>button.textContent),
    current:header.querySelector('.panorama-apps [aria-current]')?.getBoundingClientRect().width,
    icon:getComputedStyle(header.querySelector('.lumen-symbol'),'::after').backgroundColor,
    mask:getComputedStyle(header.querySelector('.lumen-symbol'),'::after').maskImage,
    pageOverflow:document.documentElement.scrollWidth>innerWidth+1,
   }));
   if(geometry.width>width+1 || geometry.pageOverflow)throw Error(theme+'/'+width+' overflow '+JSON.stringify(geometry));
   if(geometry.theme!==theme)throw Error('Wrong theme '+geometry.theme);
   if(!geometry.current)throw Error('Current app hidden '+theme+'/'+width);
   if(!geometry.mask.includes('/app-icons/ui/'))throw Error('Missing symbol mask');
   const contrast=await page.evaluate(()=>{
    const css=getComputedStyle(document.documentElement);
    const luminance=hex=>{const rgb=hex.match(/[a-f0-9]{2}/gi).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;};
    let minimum=Infinity;
    for(const fg of ['--icon-shine','--icon-ring','--icon-edge','--icon-ink'])for(const bg of ['--key-face','--key-inset','--window']){
     const a=luminance(css.getPropertyValue(fg).trim()),b=luminance(css.getPropertyValue(bg).trim());
     minimum=Math.min(minimum,(Math.max(a,b)+.05)/(Math.min(a,b)+.05));
    }
    return minimum;
   });
   if(contrast<3)throw Error('Symbol contrast below3: '+theme+'/'+contrast);
   geometry.minimumIconContrast=contrast;

   const picker=page.locator('.app-navigation-popover');
   const trigger=page.getByRole('button',{name:'Alle Apps',exact:true}).first();
   if(width===320){await trigger.focus();await page.keyboard.press('Enter');}else await trigger.click();
   if(await picker.locator('nav button').count()!==9)throw Error('Missing apps');
   if(!(await picker.isVisible()))throw Error('Picker did not open');
   await page.keyboard.press('Escape');
   if(await picker.isVisible())throw Error('Escape did not close picker');
   if(!await trigger.evaluate(button=>button===document.activeElement))throw Error('Focus did not return to app picker');
   results.push({theme,width,...geometry});
   if(['atelier','graphite'].includes(theme)&&[1800,320].includes(width))await page.screenshot({path:'.runtime/tastenleiste/'+theme+'-'+width+'.png',fullPage:true});
  }
 }
 await page.setViewportSize({width:1024,height:950});
 await page.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await page.locator('.app-navigation-popover').getByRole('button',{name:'Drive',exact:true}).click();
 await page.locator('.shell[data-page=files]').waitFor();
 if(await page.locator('.lf-brand img').count())throw Error('Drive still uses a launcher tile');
 if(await page.locator('.app-navigation-popover').isVisible())throw Error('Selection did not close picker');
 await page.locator('.header-navigation').getByRole('button',{name:'Gespräche',exact:true}).click();
 const composer=page.locator('.composer textarea');
 await composer.fill('Synthetischer Entwurf bleibt erhalten');
 const halo=await page.locator('.composer .lumen-halo').evaluate(el=>({width:el.getBoundingClientRect().width,height:el.getBoundingClientRect().height}));
 if(halo.width<18||halo.height<18)throw Error('Conversation halo collapsed');
 await page.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await page.locator('.app-navigation-popover').getByRole('button',{name:'Notes',exact:true}).click();
 await page.locator('.shell[data-page=note]').waitFor();
 await page.locator('.header-navigation').getByRole('button',{name:'Gespräche',exact:true}).click();
 if(await composer.inputValue()!=='Synthetischer Entwurf bleibt erhalten')throw Error('Conversation draft lost');
 await composer.fill('');
 await page.setViewportSize({width:320,height:950});
 await page.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await page.locator('.app-navigation-popover').getByRole('button',{name:/Gespräch 1/}).click();
 await page.getByRole('heading',{name:'Gespräch 1',exact:true}).waitFor();
 if(await page.locator('.app-navigation-popover').isVisible())throw Error('Conversation selection did not close picker');
 await page.setViewportSize({width:1024,height:950});
 await page.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await page.locator('.app-navigation-popover').getByRole('button',{name:'Notes',exact:true}).click();
 await page.getByRole('button',{name:/Workshopnotizen/}).click();
 await page.getByRole('textbox',{name:'Notiztitel',exact:true}).fill('Ungespeicherte synthetische Notiz');
 let confirms=0;page.on('dialog',async dialog=>{if(dialog.type()==='beforeunload')await dialog.accept();else{confirms++;await dialog.dismiss();}});
 await page.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await page.locator('.app-navigation-popover').getByRole('button',{name:'Drive',exact:true}).click();
 if(confirms!==1 || await page.getByRole('textbox',{name:'Notiztitel',exact:true}).inputValue()!=='Ungespeicherte synthetische Notiz')throw Error('Unsaved note protection failed');
 if(!await page.locator('.app-navigation-popover').isVisible())throw Error('Cancelled navigation dismissed picker');
 await page.keyboard.press('Escape');
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
 await page.waitForTimeout(150);
 await page.locator('.header-navigation').getByRole('button',{name:'All apps',exact:true}).click();
 if(await page.locator('.app-navigation-popover nav button').count()!==9)throw Error('English apps missing');
 await page.keyboard.press('Escape');
 for(const presentation of ['desktop','mobile']) {
  await page.goto('ORIGIN/?app=projects&presentation='+presentation);
  await page.locator('.shell[data-page=projects]').waitFor();
  if(await page.locator('.server-nav').count())throw Error('Extra app bar in '+presentation);
 }
 if(errors.length)throw Error(errors.join('; '));
 return {status:'PASS',results,confirms,pageErrors:errors};
}`;
try {
 const result=execFileSync('bash',[cli,'-s=lumen-tastenleiste','run-code',code.replaceAll('ORIGIN',origin)],{encoding:'utf8'});
 console.log(result.split('### Ran Playwright code')[0]);
 if(result.includes('### Error')||!result.includes('### Result'))process.exit(1);
} catch(error) { console.error(error.stdout || error.message);process.exit(1); }
