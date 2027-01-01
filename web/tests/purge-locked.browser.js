// Emptying the locked folder's protected trash: names only while open, and locking takes the dialog away.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const check = (value, msg) => { if (!value) throw Error(msg); };
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => localStorage.setItem("lumen-language", "de"));
  const button = name => page.getByRole("button", {name, exact: true});
  const dialog = page.locator(".lf-purge[open]");
  for (const [width, height, size] of [[1440, 960, "desktop"], [390, 844, "phone"]]) {
    await page.setViewportSize({width, height});
    await page.goto(origin.replace("127.0.0.1", "localhost") + "/tests/photo-locked.html");
    await page.getByRole("button", {name: /Wiederherstellungsschlüssel/}).click();
    const code = await page.evaluate(() => window.__lockedTest.recovery);
    await page.getByLabel("Wiederherstellungsschlüssel", {exact: true}).fill(code);
    await button("Entsperren").click();
    await button("Ausgewählte Fotos verschieben").click();
    await button("In den Papierkorb").click();
    await button("Geschützten Papierkorb öffnen").click();
    await button("Endgültig löschen").waitFor();
    await button("Papierkorb leeren").click(); await dialog.waitFor();
    check((await dialog.innerText()).includes("„Synthetic.png“ endgültig löschen?"), "name of the open folder");
    check(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth + 1), "narrow dialog");
    await screenshot("locked-" + size);
    await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
    await dialog.waitFor({state: "detached"});
    check(!(await page.content()).includes("Synthetic.png"), "no name after locking");
    await page.getByRole("button", {name: /Wiederherstellungsschlüssel/}).click();
    await page.getByLabel("Wiederherstellungsschlüssel", {exact: true}).fill(code);
    await button("Entsperren").click();
    await button("Endgültig löschen").click(); await dialog.waitFor();
    await dialog.getByRole("button", {name: "Endgültig löschen", exact: true}).click();
    await dialog.waitFor({state: "detached"});
    await button("Endgültig löschen").waitFor({state: "detached"});
    check(await page.evaluate(() => window.__lockedTest.purges.at(-1).confirmation === "reviewed" && window.__lockedTest.stored.size === 0), "only what was shown");
  }
  check(!errors.length, errors.join(" | "));
  return {passed: true};
}
