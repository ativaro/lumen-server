// The languages of scans and photos on the settings page: remove one, add one by keyboard, German and English, dark and
// light, wide and narrow. Every /api reply is made up.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  await page.unrouteAll({behavior: "wait"});
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const errors = [], sent = [];
  page.on("pageerror", error => errors.push(error.message));
  const offered = [{code: "deu", tag: "de"}, {code: "fra", tag: "fr"}, {code: "rus", tag: "ru"}, {code: "chi_sim", tag: "zh-Hans"}];
  let languages = ["fra", "deu"];
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/api/events/stream") return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    if (path === "/api/me/text-languages") {
      if (request.method() === "PUT") { languages = request.postDataJSON().languages; sent.push(languages); }
      return route.fulfill({json: {languages, offered}});
    }
    if (request.method() !== "GET") return route.fulfill({json: {ok: true}});
    const data = {
      "/api/me": {user: {id: "u", name: "Alex Beispiel", email: "alex@lumen.invalid", csrf: "fixture"}},
      "/api/health": {worker: true}, "/api/status": {ready: true},
      "/api/notifications": {items: [], next: null, unread: 0},
      "/api/sync-preferences": {enabled: false, revision: 0, profile: {appearance: "graphite"}},
    };
    return route.fulfill({json: data[path] ?? []});
  });
  await page.addInitScript(() => {
    localStorage.setItem("lumen-language", new URLSearchParams(location.search).get("lang") || "de");
    localStorage.setItem("lumen-appearance", new URLSearchParams(location.search).get("theme") || "graphite");
  });
  const row = page.locator(".text-languages");
  const chosen = async () => (await row.locator("li").allInnerTexts()).map(text => text.split("\n")[0].replace(/(Entfernen|Remove)$/, "").trim());
  const shot = async name => { await page.screenshot({path: `output/playwright/text-languages-${name}.png`, fullPage: true}); };
  async function view(width, height, theme, lang) {
    await page.setViewportSize({width, height});
    await page.goto(`${origin}/?app=settings&section=general&theme=${theme}&lang=${lang}`);
    await row.locator("li").first().waitFor();
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${theme} ${width}: the page scrolls sideways`);
    const box = await row.boundingBox();
    check(box.x >= 0 && box.x + box.width <= width, `${theme} ${width}: the row leaves the page`);
  }

  await view(1440, 1000, "graphite", "de");
  check(JSON.stringify(await chosen()) === JSON.stringify(["Französisch", "Deutsch"]), "German names " + JSON.stringify(await chosen()));
  await row.getByText("Englisch liest Lumen immer dazu.").waitFor();
  await shot("dark");
  await row.getByRole("button", {name: "Deutsch entfernen"}).click();
  await row.locator("li").nth(1).waitFor({state: "detached"});
  const choice = row.getByRole("combobox", {name: "Sprache hinzufügen"});
  const at = () => choice.evaluate(element => element === document.activeElement);
  check(await at(), "after removing, the keyboard is at the choice");
  // Walking through the list with the arrow keys saves nothing; the button does.
  await choice.press("ArrowDown");
  await choice.press("ArrowDown");
  await choice.selectOption("rus");
  check(sent.length === 1, "choosing alone saved " + JSON.stringify(sent));
  await row.getByRole("button", {name: "Hinzufügen", exact: true}).click();
  await row.getByText("Russisch").first().waitFor();
  check(await at(), "after adding, the keyboard is at the choice");
  check(JSON.stringify(sent) === JSON.stringify([["fra"], ["fra", "rus"]]), "sent " + JSON.stringify(sent));
  const left = await row.locator("option:not([disabled])").allTextContents();
  check(JSON.stringify(left) === JSON.stringify(["Chinesisch (vereinfacht)", "Deutsch"]), "offered " + JSON.stringify(left));

  await view(390, 844, "atelier", "en");
  check(JSON.stringify(await chosen()) === JSON.stringify(["French", "Russian"]), "English names " + JSON.stringify(await chosen()));
  await row.getByText("Lumen always reads English as well.").waitFor();
  await row.getByRole("combobox", {name: "Add language"}).waitFor();
  const target = await row.getByRole("button", {name: "Add", exact: true}).boundingBox();
  check(target.height >= 44, "the button is too small for a finger: " + target.height);
  await row.scrollIntoViewIfNeeded();
  await shot("light-narrow");
  check(!errors.length, "page errors " + JSON.stringify(errors));
  return {sent};
}
