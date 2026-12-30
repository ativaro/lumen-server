async page => {
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 const paragraph='Langer Absatz zum Lesen.\n\n'.repeat(60);
 await page.route('**/api/**',route=>{
   const path=new URL(route.request().url()).pathname;
   route.fulfill({json:path.endsWith('/history')?[{id:'old',prompt:'Frühere Frage',result:paragraph,state:'completed'}]:(path.endsWith("/proposals")||path.endsWith("/tools")||path.endsWith("/acts"))?[]:{items:[],changes:[],sources:[],events:[]}});
 });
 await page.goto(origin+'/tests/chat-scroll.html');
 await page.locator('.conversation-current-turn').waitFor();
 const geometry=()=>page.evaluate(()=>{
   const v=document.querySelector('.conversation-transcript'),t=document.querySelector('.conversation-current-turn');
   return {top:t.getBoundingClientRect().top-v.getBoundingClientRect().top,y:v.scrollTop,height:v.clientHeight,padding:parseFloat(getComputedStyle(v).paddingTop)};
 });
 await page.waitForTimeout(200);
 assert(await page.evaluate(()=>{const v=document.querySelector(".conversation-transcript"),t=document.querySelector(".conversation-current-turn");return Math.abs(t.getBoundingClientRect().top-v.getBoundingClientRect().top-parseFloat(getComputedStyle(v).paddingTop))<2}),'initial user prompt anchored after history');
 await page.evaluate(text=>window.chatFixture.stream(text),paragraph);await page.waitForTimeout(100);
 assert(await page.evaluate(()=>{const v=document.querySelector(".conversation-transcript"),t=document.querySelector(".conversation-current-turn");return Math.abs(t.getBoundingClientRect().top-v.getBoundingClientRect().top-parseFloat(getComputedStyle(v).paddingTop))<2}),'answer does not drag viewport down');
 const button=page.getByRole('button',{name:'Zur neuesten Nachricht',exact:true});await button.waitFor();
 assert(await button.evaluate(b=>b.getBoundingClientRect().top>=document.querySelector('.conversation-transcript').getBoundingClientRect().bottom),'latest button must not cover the response');
 await page.locator('.conversation-transcript').hover();await page.mouse.wheel(0,-400);await page.waitForTimeout(900);
 const reading=(await geometry()).y;
 await page.evaluate(text=>window.chatFixture.stream(text),paragraph+'\n| A | B |\n|---|---|\n'+'| one | two |\n'.repeat(80));await page.waitForTimeout(100);
 assert(Math.abs((await geometry()).y-reading)<2,'manual reading survives streamed table');
 await button.click();await page.waitForTimeout(50);assert(!await button.isVisible(),'latest reached');
 const latest=(await geometry()).y;
 await page.evaluate(text=>window.chatFixture.stream(text),paragraph+'\n| A | B |\n|---|---|\n'+'| one | two |\n'.repeat(80)+paragraph.repeat(4));await page.waitForTimeout(100);
 assert(Math.abs((await geometry()).y-latest)<2,'explicit latest does not restart chasing stream '+JSON.stringify({latest,now:await geometry()}));
 await page.evaluate(()=>window.chatFixture.next());await page.waitForTimeout(100);
 assert(await page.evaluate(()=>{const v=document.querySelector(".conversation-transcript"),t=document.querySelector(".conversation-current-turn");return Math.abs(t.getBoundingClientRect().top-v.getBoundingClientRect().top-parseFloat(getComputedStyle(v).paddingTop))<2}),'new prompt anchored');
 await page.getByRole('textbox',{name:'Nachricht'}).fill('Zeile\n'.repeat(4));await page.waitForTimeout(100);
 assert(await page.evaluate(()=>{const v=document.querySelector(".conversation-transcript"),t=document.querySelector(".conversation-current-turn");return Math.abs(t.getBoundingClientRect().top-v.getBoundingClientRect().top-parseFloat(getComputedStyle(v).paddingTop))<2}),'composer growth keeps prompt');
 for(const width of [390,1024]){await page.setViewportSize({width,height:720});await page.waitForTimeout(100);assert(await page.evaluate(()=>{const v=document.querySelector(".conversation-transcript"),t=document.querySelector(".conversation-current-turn");return Math.abs(t.getBoundingClientRect().top-v.getBoundingClientRect().top-parseFloat(getComputedStyle(v).paddingTop))<2}),'resize preserves turn '+width);}
 await page.getByRole('button',{name:'Arbeitsschritte',exact:true}).click();
 await page.locator('.conversation-context').waitFor({state:'visible'});
 await page.setViewportSize({width:390,height:720});
 await page.locator('.conversation-context').waitFor({state:'hidden'});
 await page.getByRole('textbox',{name:'Nachricht',exact:true}).click();
 return {passed:true,scenarios:8,compactResizeKeepsComposerAccessible:true};
}
