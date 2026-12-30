async (page) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  page.setDefaultTimeout(4500);
  await page.route('**/api/photos/*/{thumbnail,preview}*',r=>r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 3"><path fill="#638faf" d="M0 0h4v3H0z"/></svg>'}));
  await page.setViewportSize({width:1440,height:960});
  const wrong=[];
  const check=async(name,run)=>{
    await page.evaluate(()=>localStorage.setItem('lumen-language','de'));
    await page.goto(origin+'/tests/photo-feed.html?mode=jump');
    await page.locator('#photo-0').waitFor();
    try{await run();}catch(e){wrong.push(name+': '+e.message.split('\n')[0]);}
  };
  const jump=month=>page.locator('.photos-month-jump select').selectOption(month);
  const heading=name=>page.getByRole('heading',{name,exact:true}).waitFor();
  const reload=async()=>{await page.getByRole('button',{name:'Fixture: reload'}).click();await page.waitForTimeout(500);};
  const bottom=()=>page.evaluate(()=>scrollTo(0,document.documentElement.scrollHeight));
  const more=count=>page.waitForFunction(count=>__feed.reads.filter(s=>s.includes('after=')).length>=count,count);
  await check('Papierkorb mit Suchbegriff',async()=>{
    await page.getByRole('button',{name:/^Papierkorb/}).click();
    const input=page.locator('.photos-search input');
    await input.fill('Lake');await input.press('Enter');
    await page.waitForFunction(()=>__feed.reads.at(-1).includes('q=Lake'));
    const query=new URLSearchParams(await page.evaluate(()=>__feed.reads.find(s=>s.includes("q=Lake"))));
    if(query.has('sense') || !query.has('months') || await input.getAttribute('placeholder')!=='Dateiname oder Bildtext')throw Error(query.toString());
    await jump('2019-08');await heading('August 2019');
  });
  await check('Nach dem Sprung laedt unten nach',async()=>{
    await bottom();await more(1);await page.waitForTimeout(500);
    await page.evaluate(()=>scrollTo(0,0));
    await jump('2019-08');await heading('August 2019');
    // The rest of August: 60 of its 70 pictures are one page, as many as the list held before the jump.
    await bottom();await page.locator('#photo-217').waitFor();
  });
  await check('Auswahl ueber Monate bleibt',async()=>{
    await page.getByRole('button',{name:'Mehrere auswählen'}).click();
    await page.locator('#photo-0').click();await page.locator('#photo-1').click();
    await jump('2019-08');await heading('August 2019');
    await page.locator('#photo-148').click();
    await reload();
    const text=await page.locator('.photo-bulk p').first().innerText();
    if(!text.startsWith('3 '))throw Error(text);
  });
  await check('Pfeile bleiben in der Spalte',async()=>{
    const columns=await page.locator('.photos-card').evaluateAll(nodes=>{const first=nodes.find(n=>n.id==='photo-8').getBoundingClientRect().top;return nodes.filter(n=>n.getBoundingClientRect().top===first).length;});
    const walk=async(from,key,...ids)=>{
      await page.locator('#photo-'+from).focus();
      for(const id of ids){await page.keyboard.press(key);await page.waitForFunction(id=>document.activeElement?.id==='photo-'+id,id,{timeout:1500}).catch(async()=>{throw Error(`${key} von ${from}: ${await page.evaluate(()=>document.activeElement?.id)} statt photo-${id}`);});}
    };
    await walk(0,'ArrowDown',5,6,8,8+columns);
    await walk(4,'ArrowDown',5);
    await walk(9+columns,'ArrowUp',9,7,5,0);
    await walk(3,'ArrowUp',0);
  });
  await check('Der angesprungene Monat wird leer',async()=>{
    await jump('2019-08');await heading('August 2019');
    await page.evaluate(()=>__feed.remove('2019-08'));
    await reload();
    await heading('Juli 2025');
  });
  await check('Alle Fotos fuehrt nach einem Sprung zurueck',async()=>{
    await jump('2019-08');await heading('August 2019');
    await page.getByRole('button',{name:/^Alle Fotos/}).first().click();
    await heading('Juli 2025');
    await reload();
    await heading('Juli 2025');
  });
  await check('Datum ohne lesbare Uhrzeit bleibt stehen',async()=>{
    const shown=await page.evaluate(()=>import('/src/photo-dates.ts').then(m=>m.captureTitle('2019:08:04',false)));
    if(!shown)throw Error('leer');
  });
  if(wrong.length)throw Error(wrong.join(' || '));
}
