// The bundled fixtures handle all service requests locally. Only the start reply differs here.
async page => {
  const base = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base)) throw Error("Loopback required");
  const button = name => page.getByRole("button", {name, exact:true});
  for (const mcp of [false, true]) {
    await page.goto(base + (mcp ? "/tests/service-setup.html?area=accounts&lang=de" : "/tests/inbox-connect.html?oauth=1"));
    await button("Konto hinzufügen").click();
    await page.evaluate(() => {
      const original = window.fetch;
      window.fetch = (input, init) => {
        const path = new URL(input.url || input, location.origin).pathname;
        if (path.endsWith("/oauth") || path.endsWith("/start"))
          return Promise.resolve(Response.json({status:"main_address", main_address:"https://main.invalid"}));
        return original(input, init);
      };
    });
    await page.getByLabel("E-Mail-Adresse", {exact:true}).fill(mcp ? "test@gmail.com" : "test@outlook.com");
    if (mcp) {
      await button("Google-Konto verbinden").click();
      await button("Adressen erlauben").click();
      await button("Anmeldung beginnen").click();
    } else {
      await button("Mit Microsoft anmelden").click();
    }
    const link = page.getByRole("link", {name:"https://main.invalid",exact:true});
    await link.waitFor({timeout:5000});
    if (await link.getAttribute("href") !== "https://main.invalid") throw Error("Wrong address");
  }
}
