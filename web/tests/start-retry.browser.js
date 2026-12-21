async page => {
 // The page does not stay on "Lumen …" when some of its files do not arrive. The browser drops the requests that are under
 // way when the network changes (another WLAN, a phone that wakes up), and a file that failed stays failed until the page is
 // loaded again. So the page loads again, up to three times, and then says so, with a button. Here the scripts and style
 // sheets of the app fail with the error of a lost connection; the API answers with made-up data. The same file runs on the
 // development server and on the built page (the files of a build are named /assets/..., those of Vite /src/...).
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),errors=[];
 const check=(passed,label)=>{if(!passed)throw Error(label+' '+JSON.stringify({errors}));};
 // Every part reports on its own, so that one red part does not hide the others.
 const failures=[];
 const part=async(name,run)=>{try{await run();}catch(error){failures.push(name+': '+String(error.message||error).split('\n')[0].slice(0,400));}};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 // The English words of the page, as the page itself reads them.
 const english=await page.evaluate(()=>import('/src/en.json').then(module=>module.default));
 const now='2026-12-08T12:00:00Z',key='lumen-start-tries';
 // `broken`: the list of notes holds a null, which is a display error of exactly one view (the error boundary).
 const api=broken=>route=>{
  const path=new URL(route.request().url()).pathname.slice(4);
  if(path==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true}});
  if(path==='/status')return route.fulfill({json:{ready:true}});
  if(path==='/health')return route.fulfill({json:{worker:true}});
  if(path==='/chats')return route.fulfill({json:{chats:[],names:{}}});
  if(path==='/documents'&&broken)return route.fulfill({json:[null]});
  if(path==='/documents'||path==='/note-collections')return route.fulfill({json:[]});
  if(path==='/note-drafts/tags')return route.fulfill({json:{tags:[],body:''}});
  if(path==='/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
  if(path==='/conversations')return route.fulfill({json:{items:[{id:'t2',title:'Gespraech-A',state:'completed',created:now,conversation_id:'c1',can_write:true}],next:null}});
  if(path==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
  if(path==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
  return route.fulfill({json:[]});
 };
 // lose 'none': everything arrives. 'some': the entry arrives, the next three scripts that are asked for fail once.
 // 'all': every script and style sheet fails, every time. 'hang': no script answers.
 // 'sheet': the first style sheet that is asked for fails once. 'sheets': every style sheet fails, every time, but the one that
 // holds the notice's own look (style.css: appearance-….css in a build; with Vite that look comes with the script, not with a sheet).
 // 'nosheets': every style sheet fails, every time, without exception (the scripts arrive). 'scripts': every script fails, every time
 // (the style sheets arrive: in a build the notice has the look of the page).
 // `stored` is what an earlier start left in the tab. `foreign`: a style sheet of another site stands in the head (what an extension
 // adds) and fails. `path`: the page to open; `broken`: see `api`.
 async function open(lose,{language='de',stored='',phone=false,foreign=false,path='/',broken=false}={}){
  // No service worker: once the app has started it keeps the page's files on the device and serves them from there, so that a file
  // that fails on the network (what these parts make fail) no longer fails the next load.
  const context=await browser.newContext({serviceWorkers:'block',...(phone?{viewport:{width:375,height:812},hasTouch:true,isMobile:true}:{viewport:{width:1440,height:900}})}),p=await context.newPage();
  const documents=[],failed=new Set(),asked=[];
  // (A built page that loses a style sheet of a script it loads later says so with an error of its own, and an app that finds no root
  // because the page lost files says so too: that is the loss, not a fault.)
  p.on('pageerror',e=>{if(!/^Unable to preload CSS |Target container is not a DOM element|Minified React error #299/.test(e.message))errors.push(e.message);});
  p.on('request',r=>{if(r.isNavigationRequest()&&r.frame()===p.mainFrame())documents.push(r.url());asked.push(new URL(r.url()).pathname);});
  await p.addInitScript(([language,key,stored,foreign])=>{
   localStorage.setItem('lumen-language',language);localStorage.setItem('lumen-appearance','graphite');
   if(stored)sessionStorage.setItem(key,stored);
   window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),400);}close(){}addEventListener(){}};
   if(foreign)new MutationObserver((_,observer)=>{if(!document.head)return;observer.disconnect();const link=document.createElement('link');link.rel='stylesheet';link.href='https://extension.invalid/inject.css';document.head.append(link);}).observe(document,{childList:true,subtree:true});
  },[language,key,stored,foreign]);
  await p.route('https://extension.invalid/**',route=>route.abort('internetdisconnected'));
  await p.route('**/api/**',api(broken));
  await p.route(url=>/^\/(src|assets|node_modules)\//.test(url.pathname)||lose==='nosheets'&&/\.css$/.test(url.pathname),route=>{
   const request=route.request(),type=request.resourceType(),href=request.url(),file=new URL(href).pathname;
   if(!['script','stylesheet'].includes(type))return route.continue();
   if(lose==='nosheets')return type==='stylesheet'?route.abort('internetdisconnected'):route.continue();
   if(lose==='scripts')return type==='script'&&/^\/(src|assets)\//.test(file)?route.abort('internetdisconnected'):route.continue();
   // (Not the development server's own scripts: they come before the guard and would hold it back, which a built page does not have.)
   if(lose==='hang'&&type==='script'&&/^\/(src|assets)\//.test(file))return;
   if(lose==='hang'||lose==='none')return route.continue();
   if(lose==='all')return route.abort('internetdisconnected');
   if(lose==='sheets')return type==='stylesheet'&&!/^\/assets\/appearance-[^/]*\.css$/.test(file)?route.abort('internetdisconnected'):route.continue();
   if(lose==='sheet')return type==='stylesheet'&&!failed.size&&failed.add(href)?route.abort('internetdisconnected'):route.continue();
   // The page's own entry arrives; what it needs fails, as in the incident (only the files that were under way).
   if(type!=='script'||/\/(src\/main\.tsx|assets\/main-[^/]*\.js)$/.test(file)||failed.has(href)||failed.size>=3)return route.continue();
   failed.add(href);return route.abort('internetdisconnected');
  });
  await p.goto(origin+path,{waitUntil:'commit'});
  return {context,p,documents,failed,asked};
 }
 const notice=p=>p.locator('.lumen-startup .error.notice');
 // Every own style sheet of the page has arrived and holds rules.
 const styled=p=>p.evaluate(()=>[...document.querySelectorAll('link[rel=stylesheet]')].filter(link=>link.href.startsWith(location.origin+'/')).every(link=>{try{return link.sheet.cssRules.length>0;}catch{return false;}}));
 const stored=p=>p.evaluate(key=>sessionStorage.getItem(key),key);

 // 1. Three files fail once: the page loads again and starts. A count that an earlier start left more than a minute ago does not count.
 // On a desktop with a mouse and on a phone with touch.
 const lost=[];
 await part('1 three scripts lost once',async()=>{
  for(const phone of [false,true]){
   const run=await open('some',{stored:'3:'+(Date.now()-120000),phone});
   await run.p.waitForSelector('.panorama-rail',{state:'attached',timeout:20000});
   check(run.failed.size===3,'the files did not fail as meant: '+run.failed.size);
   lost.push([...run.failed].map(href=>new URL(href).pathname));
   check(run.documents.length===2,'the page loaded '+run.documents.length+' times, not twice');
   check(!await notice(run.p).count(),'the notice stands although the page started');
   await run.context.close();
  }
 });

 // 2. Every file fails every time: three more loads, then the notice with the button, and nothing more by itself.
 await part('2 everything lost',async()=>{
  const run=await open('all');
  await notice(run.p).waitFor({state:'visible',timeout:30000});
  check(run.documents.length===4,'the page loaded '+run.documents.length+' times, not four times');
  check((await notice(run.p).innerText()).includes('Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.'),'the German text is not there');
  check(await notice(run.p).getByRole('button',{name:'Neu laden',exact:true}).count()===1,'the button "Neu laden" is not there');
  check(!await run.p.locator('.lumen-startup .lumen-loading').count(),'the loading lines stand next to the notice');
  await sleep(4000);
  check(run.documents.length===4,'the page went on loading by itself: '+run.documents.length);
  // The button loads the page once more; when it fails again the notice stands again, without another round.
  await notice(run.p).getByRole('button',{name:'Neu laden',exact:true}).click();
  await notice(run.p).waitFor({state:'visible',timeout:15000});
  await sleep(4000);
  check(run.documents.length===5,'the button did not load the page exactly once: '+run.documents.length);
  await run.context.close();
 });

 // 3. The same in English, with the words of the English texts of the page.
 await part('3 English',async()=>{
  const run=await open('all',{language:'en',stored:'3:'+Date.now(),phone:true});
  await notice(run.p).waitFor({state:'visible',timeout:15000});
  const text=await notice(run.p).innerText();
  check(text.includes(english['Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.']),'the English text is not the one of en.json: '+text);
  check(await notice(run.p).getByRole('button',{name:english['Neu laden'],exact:true}).count()===1,'the English button is not the one of en.json');
  check(run.documents.length===1,'the page loaded again although the tries were used up');
  const box=await notice(run.p).boundingBox();
  check(box&&box.x>=0&&box.x+box.width<=375,'the notice does not fit the phone: '+JSON.stringify(box));
  await run.context.close();
 });

 // 4. A normal start loads once, keeps nothing in the tab, and asks for the guard once.
 await part('4 a normal start',async()=>{
  const run=await open('none');
  await run.p.waitForSelector('.panorama-rail',{state:'attached',timeout:30000});
  await sleep(1500);
  check(run.documents.length===1,'a start without a failure loaded the page '+run.documents.length+' times');
  check(run.asked.filter(path=>path==='/lumen-start.js').length===1,'the page did not ask for its start guard once');
  check(await stored(run.p)===null,'a start without a failure left a count in the tab');
  check(await styled(run.p),'a start without a failure is not styled');
  await run.context.close();
 });

 // 5. A script that is not the page's own fails (what an extension adds, blocked by the page's rules) while the page is still
 // loading: it is not the page's files, nothing starts again.
 await part('5 a foreign script',async()=>{
  const run=await open('hang');
  await run.p.waitForSelector('.lumen-startup',{state:'attached'});
  await run.p.evaluate(()=>{const script=document.createElement('script');script.src='https://extension.invalid/inject.js';document.head.append(script);script.dispatchEvent(new Event('error'));});
  await sleep(3000);
  check(run.documents.length===1,'a foreign script that failed made the page load again');
  check(!await notice(run.p).count(),'a foreign script that failed made the notice appear');
  await run.context.close();
 });

 // 6. Only a style sheet fails, once (the scripts all arrive): the page loads again and starts, styled. On a desktop and on a phone.
 await part('6 a style sheet lost once',async()=>{
  for(const phone of [false,true]){
   const run=await open('sheet',{stored:'3:'+(Date.now()-120000),phone});
   await run.p.waitForSelector('.panorama-rail',{state:'attached',timeout:20000});
   await sleep(3000);
   check(run.failed.size===1,'the style sheet did not fail as meant: '+run.failed.size);
   check(run.documents.length===2,'the page loaded '+run.documents.length+' times, not twice (phone: '+phone+')');
   check(await run.p.locator('.panorama-rail').count(),'the page stopped after the second load');
   check(!await notice(run.p).count(),'the notice stands although the page started');
   check(await styled(run.p),'the page that started again is not styled');
   await run.context.close();
  }
 });

 // 7. The style sheets fail every time (the scripts arrive, but a page that lost files does not start): three more loads, then the
 // notice with the button, in sight, and the app has not started under it; nothing more by itself, and the count stays.
 await part('7 style sheets lost for good',async()=>{
  for(const phone of [false,true]){
   const run=await open('sheets',{phone});
   await notice(run.p).waitFor({state:'visible',timeout:30000});
   check(run.documents.length===4,'the page loaded '+run.documents.length+' times, not four times (phone: '+phone+')');
   check((await notice(run.p).innerText()).includes('Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.'),'the German text is not there');
   await sleep(5000);
   check(await notice(run.p).isVisible(),'the notice is gone');
   const [at,view]=[await notice(run.p).boundingBox(),run.p.viewportSize()];
   check(at.y>=0&&at.y+at.height<=view.height,'the notice is not in sight: '+JSON.stringify(at));
   check(!await run.p.locator('.panorama-rail').count(),'the app started on a page that lost its style sheets');
   check(run.documents.length===4,'the page went on loading by itself: '+run.documents.length);
   check(await stored(run.p)!==null,'the count was wiped: a lost style sheet would load the page again without end');
   await notice(run.p).getByRole('button',{name:'Neu laden',exact:true}).click();
   await notice(run.p).waitFor({state:'visible',timeout:15000});
   await sleep(4000);
   check(run.documents.length===5,'the button did not load the page exactly once: '+run.documents.length);
   await run.context.close();
  }
 });

 // 8. A style sheet that is not the page's own fails while the page is loading (what an extension adds): not the page's files.
 await part('8 a foreign style sheet',async()=>{
  const run=await open('none',{foreign:true});
  await run.p.waitForSelector('.panorama-rail',{state:'attached',timeout:20000});
  await sleep(3000);
  check(await run.p.evaluate(()=>!!document.querySelector('link[href^="https://extension.invalid/"]')),'the foreign style sheet was not added');
  check(run.documents.length===1,'a foreign style sheet that failed made the page load again');
  check(!await notice(run.p).count(),'a foreign style sheet that failed made the notice appear');
  await run.context.close();
 });

 // 9. A start that went well forgets the tries of an earlier loss: a new loss within the minute gets all three tries again.
 // (The tab forgets a few seconds after the start, not at once: until then a script that fails late still counts.)
 await part('9 the count after a good start',async()=>{
  const run=await open('none',{stored:'2:'+Date.now()});
  await run.p.waitForSelector('.panorama-rail',{state:'attached',timeout:20000});
  await sleep(5500);
  check(await stored(run.p)===null,'the count of an earlier loss stays in the tab after a good start: '+await stored(run.p));
  check(run.documents.length===1,'a good start loaded the page '+run.documents.length+' times');
  await run.context.close();
 });

 // 10. The button of a notice (here the one of the error boundary, as all notices of this kind): a touch area of at least 44 px,
 // and the notice does not look bigger for it. With a mouse on a desktop and with touch on a phone.
 await part('10 the button of a notice',async()=>{
  for(const phone of [false,true]){
   const run=await open('none',{phone,path:'/?app=note',broken:true});
   const alert=run.p.getByRole('alert').filter({hasText:'Diese Ansicht konnte nicht angezeigt werden.'});
   const button=alert.getByRole('button',{name:'Neu laden',exact:true});
   await button.waitFor({timeout:20000});
   await sleep(300);
   const [at,box]=[await button.boundingBox(),await alert.boundingBox()];
   // The text and the padding make a notice of about 50 px (70 px with two lines of text); 44 px of button plus the padding would be 74 px.
   check(at.height>=44,'the button is only '+at.height+' px high (phone: '+phone+')');
   check(box.height<72,'the notice grew to '+box.height+' px (phone: '+phone+')');
   check(await run.p.evaluate(({x,y})=>document.elementFromPoint(x,y)?.closest('button')?.textContent==='Neu laden',{x:at.x+at.width/2,y:at.y+2}),'the top of the button area does not hit the button');
   await (phone?button.tap():button.click());
   await sleep(1500);
   check(run.documents.length===2,'the button did not load the page once: '+run.documents.length);
   await run.context.close();
  }
 });

 // 11. None of the style sheets arrives, every time: the notice has a look of its own, small and readable, without any rule of the page:
 // the type is not the serif of the browser, the notice has its box and colors that can be read, and the button is a touch area
 // of at least 44 px. With a mouse on a desktop (German) and with touch on a phone (English).
 await part('11 a notice without any style sheet',async()=>{
  for(const phone of [false,true]){
   const run=await open('nosheets',{phone,language:phone?'en':'de'});
   await notice(run.p).waitFor({state:'visible',timeout:30000});
   check(run.documents.length===4,'the page loaded '+run.documents.length+' times, not four times (phone: '+phone+')');
   check(!await styled(run.p),'a style sheet of the page has rules although none was meant to arrive');
   const look=await notice(run.p).evaluate(box=>{
    const style=getComputedStyle(box),button=box.querySelector('button').getBoundingClientRect(),rect=box.getBoundingClientRect();
    const channels=color=>(color.match(/[\d.]+/g)||[]).slice(0,3).map(Number),light=color=>{const [r,g,b]=channels(color).map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4;});return .2126*r+.7152*g+.0722*b;};
    const [a,b]=[light(style.color),light(style.backgroundColor)].sort((x,y)=>y-x);
    return {family:style.fontFamily,padding:parseFloat(style.paddingLeft),border:parseFloat(style.borderLeftWidth),radius:parseFloat(style.borderTopLeftRadius),background:style.backgroundColor,contrast:(a+.05)/(b+.05),button:button.height,rect:[rect.x,rect.y,rect.right,rect.bottom],inView:rect.x>=0&&rect.right<=innerWidth&&rect.y>=0&&rect.bottom<=innerHeight};
   });
   check(/sans-serif|system-ui/.test(look.family),'the type of the notice is the serif of the browser: '+look.family+' (phone: '+phone+')');
   check(look.padding>=12&&look.border>=1&&look.radius>0,'the notice has no box of its own: '+JSON.stringify(look)+' (phone: '+phone+')');
   check(look.background!=='rgba(0, 0, 0, 0)'&&look.background!=='rgb(255, 255, 255)','the notice has no color of its own: '+look.background+' (phone: '+phone+')');
   check(look.contrast>=4.5,'the text of the notice has a contrast of '+look.contrast.toFixed(2)+' (phone: '+phone+')');
   check(look.inView,'the notice is not in sight: '+JSON.stringify(look.rect)+' (phone: '+phone+')');
   const name=phone?english['Neu laden']:'Neu laden',button=notice(run.p).getByRole('button',{name,exact:true}),at=await button.boundingBox();
   check(at.height>=44,'the button is only '+at.height+' px high (phone: '+phone+')');
   check(await run.p.evaluate(({x,y,name})=>document.elementFromPoint(x,y)?.closest('button')?.textContent===name,{x:at.x+at.width/2,y:at.y+2,name}),'the top of the button area does not hit the button');
   await (phone?button.tap():button.click());
   await sleep(1500);
   check(run.documents.length===5,'the button did not load the page exactly once: '+run.documents.length);
   await run.context.close();
  }
 });

 // 12. The notice of a page that has its style sheets (the scripts fail): the page's own rules give it its look, and what the notice
 // carries for the case of no style sheet changes nothing of it, in any property. (A build: with Vite the look of the notice comes
 // with a script, so there is no sheet that holds it.)
 let normalLook='not a build: no sheet holds the look of the notice';
 await part('12 the look of a notice that has its style sheets',async()=>{
  for(const phone of [false,true]){
   const run=await open('scripts',{phone});
   await notice(run.p).waitFor({state:'visible',timeout:30000});
   const everything=()=>run.p.evaluate(()=>Object.fromEntries(['.lumen-startup','.lumen-startup .error.notice','.lumen-startup .error.notice > button','body','html'].map(selector=>{
    const style=getComputedStyle(document.querySelector(selector));return [selector,Object.fromEntries([...style].map(name=>[name,style.getPropertyValue(name)]))];
   })));
   const with_=await everything(),carried=await run.p.evaluate(()=>document.adoptedStyleSheets.length);
   check(carried>=1,'the notice carries no look of its own, so there is nothing to compare (phone: '+phone+')');
   await run.p.evaluate(()=>{document.adoptedStyleSheets=[];});
   const without=await everything();
   // Under Vite no sheet holds the look of the notice (it comes with a script): the notice has only its own look, nothing to compare.
   if(without['.lumen-startup .error.notice'].display!=='flex'){await run.context.close();continue;}
   normalLook='checked, a build';
   const changed=[];
   for(const [selector,properties] of Object.entries(with_))for(const [name,value] of Object.entries(properties))if(without[selector][name]!==value)changed.push(selector+' '+name+': '+without[selector][name]+' -> '+value);
   check(!changed.length,'the look of the notice carried for the case of no style sheet changes the look it has with them (phone: '+phone+'): '+changed.slice(0,6).join('; '));
   await run.context.close();
  }
 });

 await part('page errors',async()=>check(!errors.length,'page errors'));
 if(failures.length)throw Error('\n'+failures.join('\n'));
 return {lost,loadsAfterLostScripts:2,loadsAfterALostStyleSheet:2,loadsWhenAllIsLost:'4, 5 with the button',loadsOfANormalStart:1,normalLook};
}
