async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  page.setDefaultTimeout(8000);
  const errors=[];
  const check = (ok, label) => { if (!ok) errors.push(label); };
  for (const [width, theme] of [[1440,"graphite"],[390,"atelier"]]) {
    await page.setViewportSize({width,height:900});
    await page.goto(origin+"/tests/photo-feed.html?mode=search");
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    const search=page.getByPlaceholder("Suchen, wie du redest");
    await search.fill("Anna Geburtstag");
    await search.press("Enter");
    await page.getByText(/Suche dem Sinn nach startet/).waitFor();
    await page.getByRole("heading",{name:"Dem Sinn nach",exact:true}).waitFor();
    await page.getByRole("heading",{name:"Treffer",exact:true}).waitFor();
    const reads=await page.evaluate(()=>window.__feed.search);
    check(await page.evaluate(()=>window.__feed.reads.every(s=>new URLSearchParams(s).get("sense")==="true")),"Opt in on every gallery page");
    check(reads.warmed && reads.retries.length===2 && reads.retries[1]-reads.retries[0]>=200,"Warm and pause before retry");
    check(await page.locator(".photos-card").count()===3, "No duplicate across groups");
    check(!await page.locator(".photos-month-jump").count(),"No month picker in a search");
    await page.getByText(/2 von 3.*vorbereitet/).waitFor();
    check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),"Search fits");
    await screenshot(theme);
    await page.locator("#photo-1").click();
    await page.getByRole("button",{name:"Lumen fragen",exact:true}).first().click();
    const args=await page.evaluate(()=>window.__feed.ask);
    check(args[1]==="" && args[0].length===1 && args[0][0].id==="1" && args[0][0].revision===7 &&
      args[0][0].mode==="reference" && args[0][0].kind==="file" && args[0][0].title==="Photo 1.png","File reference and empty prompt");
    await page.keyboard.press("Escape");
    await page.locator("#photo-2").click();
    check(!await page.getByRole("button",{name:"Lumen fragen",exact:true}).count(),"Not offered for video");
    await page.keyboard.press("Escape");
    await search.fill("fertig");
    await search.press("Enter");
    await page.locator("#photo-4").waitFor();
    check(!await page.getByText(/3 von 3.*vorbereitet/).count(),"Complete library");
  }
  await page.goto(origin+"/tests/photo-feed.html?mode=picker");
  await page.getByRole("button",{name:"Fotos hinzufügen"}).click();
  await page.getByRole("searchbox").fill("Anna Geburtstag");
  await page.getByRole("button",{name:"Mehr laden"}).click();
  await page.getByRole("button",{name:/Photo 3.png/}).click();
  check(await page.locator(".photo-material-grid button").count()===3,"No repeated project material");
  check(await page.evaluate(()=>!window.__feed.search.warmed && window.__feed.reads.every(s=>!new URLSearchParams(s).has("sense"))),"Literal project picker");
  await page.getByRole("button",{name:"Foto als Material anheften"}).click();
  check(await page.evaluate(()=>window.__feed.added.id==="3" && window.__feed.added.kind==="photo"),"Normal project photo");
  if(errors.length)throw Error(errors.join(", "));
  return {passed:true};
}
