// Only the loopback Inbox fixture. A public tool list is no evidence of a working mailbox.
async (page, capture) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  const button = name => page.getByRole("button", {name, exact:true});
  for (const [theme,width] of [["graphite",1440],["atelier",390]]) {
    await page.setViewportSize({width,height:900});
    await page.goto(origin+"/tests/service-setup.html?area=accounts&theme="+theme);
    await button("Konto hinzufügen").waitFor();
    await page.evaluate(() => {
      const f=window.fixture;
      f.connections.push({id:"one",title:"Mail",url:"https://mail.example",headers:{},enabled:true});
      f.nextCheck={state:"checking"};
    });
    await button("Konto hinzufügen").click();
    await page.getByLabel("E-Mail-Adresse",{exact:true}).fill("me@gmail.com");
    await page.getByRole("combobox",{name:"Dienstzugang"}).selectOption("one");
    await button("Gmail-Postfach verbinden").click();
    await page.locator(".li-row").filter({hasText:"me@gmail.com"}).waitFor();
    const text = () => page.locator("body").innerText();
    if ((await text()).includes("me@gmail.comGmail")) throw Error("No separation between the account and the service");
    if (!(await text()).includes("Lumen sieht gerade nach") || (await text()).includes("Postfach verbunden.")) throw Error("Mailbox declared connected before a read");
    await page.evaluate(() => {window.fixture.nextCheck={state:"failed",reason:"Der Dienst hat abgelehnt: Invalid page size. <b>test</b>",later:false,since:"2026-12-01T09:00:00Z"};});
    await page.getByText(/Invalid page size/).waitFor({timeout:5000});
    for (const part of ["Der Dienst meldet","Prüfe beim Anbieter Zugang und Rechte."]) if (!(await text()).includes(part)) throw Error("Missing "+part);
    if (!(await text()).includes("Seit") || !(await text()).includes("<b>test</b>")) throw Error("Unattributed failure or unsafe markup");
    if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw Error("Overflow");
    if(capture)await capture("failure-"+theme+width);
    await page.evaluate(()=>{window.fixture.retry={state:"ok",count:24,more:true,latest:new Date().toISOString()};});
    await button("Noch einmal prüfen: me@gmail.com").press("Enter");
    await page.getByText(/Mindestens 24 Mails gefunden.*heute/).waitFor({timeout:5000});
    if ((await text()).includes("Invalid page size") || !await page.evaluate(()=>window.fixture.posted.some(p=>p.path.startsWith("/inbox/read-checks/mail/"))))throw Error("Retry not reflected");
    if(capture)await capture("success-"+theme+width);
  }
  // Lumen's own reason is translated and not put into the service's mouth; a page of contacts is no count.
  await page.setViewportSize({width:390,height:900});
  await page.goto(origin+"/tests/service-setup.html?area=accounts&mailbox=1&lang=en&theme=atelier");
  await page.getByText("Connected. Data retrieved.").waitFor({timeout:5000});
  const english = await page.locator("body").innerText();
  for (const part of ["The service isn’t responding right now.","Try again later.","Sign in again needed. Since"])
    if (!english.includes(part)) throw Error("Missing "+part+" in "+english);
  if (english.includes("The service reports") || english.includes("10 contacts")) throw Error("Wrongly attributed or counted: "+english);
  const manage = await page.locator(".li-row").filter({hasText:"Contacts"}).getByRole("link",{name:"Manage"}).boundingBox();
  if (manage.height < 32) throw Error("Manage is too small to hit: "+manage.height);
  if (await page.getByRole("button",{name:"Check again: old@gmail.com"}).count()) throw Error("An ended sign-in offers a check");
  if (await page.getByRole("button",{name:"Check again: me@gmail.com",exact:true}).count() !== 1) throw Error("Buttons are not told apart");
  if (await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw Error("Overflow");
  if(capture)await capture("english");
}
