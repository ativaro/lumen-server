async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  page.setDefaultTimeout(5000);
  await page.route("**/api/photos/2/thumbnail",route=>route.fulfill({status:404,body:""}));
  await page.setViewportSize({width:1440,height:900});
  await page.goto(origin+"/tests/photo-feed.html?mode=places");
  const errors=[];
  async function check(name,count){
    const tiles=page.locator(".photos-album .photos-tile");
    await tiles.nth(count-1).waitFor();
    await page.waitForFunction(n=>Array.from(document.querySelectorAll(".photos-album .photos-tile img")).filter(img=>img.complete&&!img.naturalWidth).length===n,count);
    await screenshot(name);
    if(await tiles.locator("svg:visible").count()!==count || await tiles.locator("img:visible").count())errors.push(name);
  }
  await check("Orte",1);
  await page.getByRole("button",{name:"Rückblicke",exact:true}).click();
  await check("Jahre",2);
  if(errors.length)throw Error("No fallback for "+errors.join(", "));
  return {passed:true};
}
