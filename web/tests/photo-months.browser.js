async (page,screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  page.setDefaultTimeout(4500);
  await page.route('**/api/photos/*/{thumbnail,preview}*',r=>{
    const n=Number(r.request().url().split('/').at(-2));
    const palettes=[['#fbd9af','#b46b62','#683f52'],['#cce5ea','#638faf','#385668'],['#c3dcce','#4e9982','#2d5448'],['#ffdeba','#cd8960','#6a4f4c']];
    const [sky,hill,shore]=palettes[n%4], x=40+(n*47)%190;
    return r.fulfill({contentType:'image/svg+xml',body:`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 240"><path fill="${sky}" d="M0 0h300v240H0z"/><circle cx="${x}" cy="78" r="27" fill="#fffae0"/><path fill="${hill}" d="M0 140L${300-x} 48 300 160V240H0Z"/><path fill="${shore}" d="M0 102Q${x} 218 300 125V240H0Z"/></svg>`});
  });
  for(const [width,theme,lang] of [[1440,'graphite','de'],[390,'atelier','de'],[390,'graphite','en'],[1440,'atelier','en']]){
    await page.setViewportSize({width,height:width===390?844:960});
    await page.evaluate(([theme,lang])=>{localStorage.setItem('lumen-language',lang);document.documentElement.dataset.theme=theme;},[theme,lang]);
    await page.goto(origin+'/tests/photo-feed.html?mode=months');
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await page.getByRole('heading',{name:lang==='de'?'Juli 2025':'July 2025',exact:true}).waitFor();
    await page.locator('.photos-card img').first().waitFor();
    const tiles=page.getByRole('button',{name:'Am See.jpg',exact:true});
    await tiles.first().waitFor();
    if(width===390){
      const jumpTop=(await page.locator('.photos-month-jump').boundingBox()).y;
      const detailsTop=(await page.locator('.photos-detail-toggle').boundingBox()).y;
      if(Math.abs(jumpTop-detailsTop)>5)throw Error('Month jump wraps onto its own line');
      const count=await page.locator('.photos-card').evaluateAll(nodes=>nodes.filter(n=>n.offsetTop===nodes[0].offsetTop&&n.getBoundingClientRect().top===nodes[0].getBoundingClientRect().top).length);
      if(count!==3||await page.locator('.photos-card strong').first().isVisible())throw Error('Three image-only columns');
    }
    else if(!await page.locator('.photos-card strong').first().evaluate(n=>getComputedStyle(n).opacity==='1'))throw Error('Names missing at desktop width');
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Horizontal overflow');
    if(screenshot)await screenshot(theme+'-'+width);
    if(width>390){
      await page.locator('.photos-detail-toggle').click();
      await tiles.first().click();
      await page.locator('.photos-detail dd').filter({hasText:lang==='de'?'14. Juli 2025, 10:32':'July 14, 2025'}).waitFor();
      await page.getByText(lang==='de'?'Aus der Kamera':'From the camera',{exact:true}).waitFor();
      await page.locator('.photos-detail header button').first().click();
    }
    const jump=page.locator('.photos-month-jump select');
    await jump.selectOption("2019-08");
    await page.getByRole('heading',{name:'August 2019',exact:true}).waitFor();
    await page.locator('#photo-18').focus();
    await page.keyboard.press('ArrowRight');
    await page.waitForFunction(()=>document.activeElement?.id==='photo-19');
    if(width===390){
      await page.locator('#photo-18').click();
      await page.locator('dialog.photo-lightbox[open]').waitFor();
      await page.keyboard.press('ArrowLeft');
      await page.locator('.photo-lightbox-header strong').filter({hasText:'Spaziergang.jpg'}).waitFor();
      await page.keyboard.press('Escape');
      await page.waitForFunction(()=>document.activeElement?.id==='photo-17');
    } else {
      await page.locator('.photos-newer').click();
    }
    await page.locator('#photo-0').waitFor();
    await page.getByRole('button',{name:lang==='de'?'Mehrere auswählen':'Select multiple'}).click();
    await page.locator('#photo-0').click();
    await jump.selectOption('2019-08');
    await page.locator('#photo-18').click();
    if(!/^2 /.test(await page.locator('.photo-bulk p').first().innerText()))throw Error('Selection lost during month jump');
  }

  // An arrow key at the edge of what is loaded leads to the newer photo, whenever she presses it.
  await page.setViewportSize({width:390,height:844});
  await page.evaluate(()=>localStorage.setItem('lumen-language','de'));
  const header=name=>page.locator('.photo-lightbox-header strong').filter({hasText:name}).waitFor();
  const august=async()=>{
    await page.goto(origin+'/tests/photo-feed.html?mode=months');
    await page.locator('.photos-month-jump select').selectOption('2019-08');
    await page.getByRole('heading',{name:'August 2019',exact:true}).waitFor();
  };
  // In the moment a refresh of the open photo has just been drawn.
  await august();
  await page.evaluate(()=>{
    const fetched=window.fetch;
    window.fetch=async(input,options)=>{const answer=await fetched(input,options);return String(input).endsWith('/api/photos/18')?Response.json({...await answer.json(),name:'Am See, neu.jpg'}):answer;};
    new MutationObserver((_,observer)=>{
      if(document.querySelector('.photo-lightbox-header strong')?.textContent!=='Am See, neu.jpg')return;
      observer.disconnect();
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}));
    }).observe(document.body,{subtree:true,childList:true,characterData:true});
  });
  await page.locator('#photo-18').click();
  await header('Spaziergang.jpg').catch(()=>{throw Error('ArrowLeft right after a refresh is lost');});
  // While the list is being read again.
  await august();
  await page.locator('#photo-18').click();
  await header('Am See.jpg');
  await page.evaluate(()=>{
    const fetched=window.fetch;
    window.fetch=async(input,options)=>{
      if(String(input).includes('months=true'))await new Promise(done=>{window.__read=done;});
      return fetched(input,options);
    };
    window.__feed.arrive();
  });
  await page.waitForFunction(()=>window.__read);
  await page.keyboard.press('ArrowLeft');
  await page.evaluate(()=>window.__read());
  await header('Spaziergang.jpg').catch(()=>{throw Error('ArrowLeft while the list is read again is lost');});
  // In the very moment the reading anew begins, before the page shows that it is reading.
  await august();
  await page.locator('#photo-18').click();
  await header('Am See.jpg');
  await page.evaluate(()=>{
    const fetched=window.fetch; let pressed=false;
    window.fetch=(input,options)=>{
      if(!pressed&&String(input).includes('months=true')){pressed=true;document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}));}
      return fetched(input,options);
    };
    window.__feed.arrive();
  });
  await header('Spaziergang.jpg').catch(()=>{throw Error('ArrowLeft as the reading begins is lost');});
}
