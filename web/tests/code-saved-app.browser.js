async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 await page.goto(origin+'/tests/code-chat.html?saved-app');
 await page.getByRole('heading',{name:'4 gewinnt',exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('de');
 const preview=page.locator('.cs-preview>summary');
 await preview.focus();await preview.press('Enter');
 const samples=[];
 for(const [width,height] of [[1440,900],[1024,720],[768,720],[390,844],[320,640]]){
  await page.setViewportSize({width,height});
  await page.getByRole('button',{name:'Vorschau öffnen',exact:true}).waitFor();
  await page.getByRole('button',{name:'Vorschau öffnen',exact:true}).scrollIntoViewIfNeeded();
  const geometry=await page.locator('.cs-private-app').evaluate(app=>{
   const pane=app.querySelector('.cs-pane'),panel=app.querySelector('.cs-preview-panel'),build=app.querySelector('.cs-pane>details:last-child'),button=panel.querySelector('button');
   const p=pane.getBoundingClientRect(),d=panel.getBoundingClientRect(),b=button.getBoundingClientRect(),next=build.getBoundingClientRect();
   return {width:innerWidth,pane:p.height,panel:d.height,inside:d.bottom<=p.bottom+1&&d.left>=p.left&&d.right<=p.right,button:document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)===button||button.contains(document.elementFromPoint(b.x+b.width/2,b.y+b.height/2)),flow:next.top>=d.bottom,horizontal:document.documentElement.scrollWidth<=innerWidth,scroll:pane.scrollHeight-pane.clientHeight};
  });
  assert(geometry.inside,'Preview content clipped at '+width+': '+JSON.stringify(geometry));
  assert(geometry.button,'Preview button is not reachable at '+width);
  assert(geometry.flow,'Preview overlaps Build & Test at '+width);
  assert(geometry.horizontal,'Horizontal overflow at '+width);
  assert(geometry.scroll<=1,'Unexpected internal scrolling at '+width);
  const heading=await page.locator('.cs-heading').evaluate(header=>{
   const content=header.firstElementChild.getBoundingClientRect(),actions=header.lastElementChild.getBoundingClientRect(),title=header.querySelector('h1');
   return title.scrollWidth<=title.clientWidth+1&&(content.bottom<=actions.top+1||content.right<=actions.left+1);
  });
  assert(heading,'App title clipped or covered by actions at '+width);
  samples.push(geometry);
 }
 await page.setViewportSize({width:1280,height:720});
 await preview.focus();await page.keyboard.press('Tab');
 assert(await page.getByRole('combobox',{name:'Anwendung',exact:true}).evaluate(node=>node===document.activeElement),'Preview selector keyboard order');
 await page.keyboard.press('Tab');
 const open=page.getByRole('button',{name:'Vorschau öffnen',exact:true});
 assert(await open.evaluate(node=>node===document.activeElement),'Open preview keyboard order');
 await page.evaluate(()=>{const clear=window.clearInterval.bind(window);window.cleared=0;window.clearInterval=id=>{window.cleared++;clear(id);};});
 const popupPromise=page.waitForEvent('popup');await open.press('Enter');
 const popup=await popupPromise;
 await popup.getByRole('heading',{name:'Synthetische App-Vorschau',exact:true}).waitFor();
 assert(await popup.evaluate(()=>window.opener===null),'Preview must not retain opener');
 const before=await page.evaluate(()=>window.cleared);
 await popup.close();
 // Nothing keeps calling a window that is gone.
 await page.waitForFunction(count=>window.cleared>count,before,{timeout:5000});
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,samples,keyboard:true,previewOpened:true,openerIsolated:true,errors};
}
