async (page, screenshot) => {
 // AGPL section 13: the link to the source code stands on the sign-in page and under Settings > Me > About Lumen, at desktop and
 // phone width, in a dark and a light theme. Every /api call is answered here with made-up data for one made-up account.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const errors=[],checks=[];
 const check=(passed,label)=>{checks.push({passed:!!passed,label});if(!passed)errors.push(label);};
 const user={id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false};
 const answer=path=>{
  if(path==='/me')return {user,can_create:true};
  if(path==='/sync-preferences')return {enabled:false,revision:1,profile:{language:state.language,appearance:'graphite'}};
  if(path==='/notifications/count')return {unread:0,next_change:null};
  if(path==='/notifications/feed')return {items:[],next:null};
  if(path==='/chats')return {chats:[],names:{}};
  if(path==='/conversations')return {items:[],next:null};
  return [];
 };
 // One page for all views (the runner's screenshots are of its own page): the language and the theme go into the
 // storage of the origin, the answers of the API follow `state`.
 const state={signedIn:false};
 page.on('pageerror',e=>errors.push('pageerror: '+e.message));
 await page.addInitScript(()=>{window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};});
 await page.route('**/api/**',route=>{
  const path=new URL(route.request().url()).pathname.slice(4);
  if(path==='/status')return route.fulfill({json:{ready:true}});
  if(!state.signedIn)return route.fulfill({status:401,json:{detail:'Anmeldung erforderlich.'}});
  return route.fulfill({json:answer(path)});
 });
 async function open(width,height,theme,language,signedIn,start){
  state.signedIn=signedIn; state.language=language;
  await page.setViewportSize({width,height});
  await page.evaluate(([theme,language])=>{localStorage.setItem('lumen-language',language);localStorage.setItem('lumen-appearance',theme);},[theme,language]);
  await page.goto(origin+start);
  return {context:{close:async()=>{}},p:page};
 }
 // The link: where it leads, that it opens apart (nobody loses a form), that it is whole inside the window, and that
 // a finger finds it (44 px).
 async function link(p,scope,name,label,width){
  const a=p.locator(scope).getByRole('link',{name});
  await a.waitFor({timeout:15000});
  check(await a.getAttribute('href')==='/notices/SOURCE.txt',label+': href');
  check(await a.getAttribute('target')==='_blank'&&/noopener/.test(await a.getAttribute('rel')),label+': opens apart');
  const box=await a.boundingBox();
  check(box&&box.x>=0&&box.x+box.width<=width&&box.height>=44-1,label+': box '+JSON.stringify(box));
  check(!(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth)),label+': no sideways scrolling');
 }
 for(const [width,height] of [[1280,800],[390,844]])for(const theme of ['graphite','atelier']){
  const tag=`${width}-${theme}`;
  {
   const {context,p}=await open(width,height,theme,'de',false,'/');
   await p.locator('input[name=email]').waitFor({timeout:15000});
   await link(p,'.auth-form footer','Quellcode','sign-in '+tag,width);
   const footer=await p.locator('.auth-form footer').innerText();
   check(footer.includes('Dein Bereich ist nur für dich sichtbar.')&&footer.includes('Quellcode'),'sign-in '+tag+': footer text '+footer);
   if(screenshot)await screenshot('anmeldung-'+tag);
   await context.close();
  }
  {
   const {context,p}=await open(width,height,theme,'de',true,'/?app=settings&section=about');
   await p.locator('.settings-main h1',{hasText:'Über Lumen'}).waitFor({timeout:15000});
   await link(p,'.settings-main','Quellcode','about '+tag,width);
   const row=p.locator('.settings-main .settings-row',{hasText:'Lizenz'});
   check(await row.getByText('AGPL-3.0',{exact:true}).count()===1,'about '+tag+': license row');
   check(await p.locator('.settings-main').innerText().then(t=>!/NOT-SET|ADDRESS/.test(t)),'about '+tag+': no placeholder on the page');
   const selected=width>=1000?'.settings-sidebar nav [aria-current=page]':'.settings-mobile select option:checked';
   check(await p.locator(selected).textContent()==='Ich','about '+tag+': current group is Ich');
   await p.locator('.settings-main').getByRole('button',{name:'Ich',exact:true}).click();
   await p.locator('.settings-overview').getByRole('button',{name:'Über Lumen',exact:true}).click();
   await p.locator('.settings-heading h1',{hasText:'Über Lumen'}).waitFor();
   await link(p,'.settings-main','Quellcode','via Ich '+tag,width);
   if(screenshot)await screenshot('ueber-'+tag);
   await context.close();
  }
 }
 {
  // English texts, and a search for "Quellcode" in Settings finds the section.
  const {context,p}=await open(1280,800,'graphite','en',true,'/?app=settings&section=about');
  await p.locator('.settings-main h1',{hasText:'About Lumen'}).waitFor({timeout:15000});
  await link(p,'.settings-main','Source code','about en',1280);
  await p.locator('.settings-main').getByText('Where the source code of this version is and how to get it.').waitFor();
  await p.locator('.settings-search input').fill('Quellcode');
  check(await p.locator('.settings-results').getByText('About Lumen').count()>=1,'settings search finds the section by "Quellcode"');
  if(screenshot)await screenshot('about-en-1280');
  await context.close();
 }
 {
  const {context,p}=await open(1280,800,'graphite','en',false,'/');
  await p.locator('input[name=email]').waitFor({timeout:15000});
  await link(p,'.auth-form footer','Source code','sign-in en',1280);
  await context.close();
 }
 if(errors.length)throw Error(errors.slice(0,12).join(' | '));
 return 'ok '+checks.length+' checks';
}
