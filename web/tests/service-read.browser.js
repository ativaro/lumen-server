// With an arbitrary service even an accepted sign-in and an available list prove no tool access.
async (page, capture) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  await page.goto(origin+"/tests/service-setup.html?view=settings&theme=graphite");
  const button = name=>page.getByRole("button",{name,exact:true});
  await button("Verbindung hinzufügen").click();
  await button("Beispieldienst verbinden").click();
  await button("Adressen erlauben").click();
  await button("Anmeldung beginnen").click();
  await page.getByRole("link",{name:"Jetzt anmelden"}).waitFor();
  await page.evaluate(()=>window.fixture.approve());
  await page.locator(".service-setup").waitFor({state:"detached"});
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor({timeout:4000});
  const posted=await page.evaluate(()=>window.fixture.posted);
  if(posted.filter(p=>p.path.endsWith("/check")).length!==1 || posted.some(p=>p.path.includes("/call"))) throw Error("Only a list may be read");
  if(!(await page.locator("body").innerText()).includes("Zugriff auf Daten ungeprüft")) throw Error("Unproven data access");
  if(capture)await capture("list-only");
}
