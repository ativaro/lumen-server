// Changing a stored service access against synthetic responses: from Settings → Dienstzugänge and through the link
// that names one access, as the system page of Infrastruktur gives it. The stored token is never on the page.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const access = (n, title, auth, header, text) => ({id: `6000000${n}-0000-4000-8000-000000000001`, title, origin: "https://dienst.example",
    revision: 3, revoked: false, always_on: true, unlocked: true, operations: [{id: "status", title: "Status", method: "GET", path: "/api/status"}],
    sent: {auth, header, prefix: "Token", text}});
  const entries = [access(1, "Lesekonto Speicher", "api_key", "Authorization", true), access(2, "Lesekonto Gerät", "bearer", "Authorization", false)];
  const sent = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/services" && method === "POST") {
      const input = request.postDataJSON(); sent.push(input);
      if (input.check && input.token_secret) return send({detail: "Der Dienst hat den Schlüssel nicht angenommen. Der bisherige bleibt gespeichert."}, 424);
      const row = entries.find(entry => entry.id === input.id);
      row.title = input.title;
      return send({...row, ...(input.check ? {checked: "accepted"} : {})});
    }
    if (path === "/services") return send(entries);
    if (path === "/services/calls" || path === "/services/mcp") return send([]);
    if (path === "/services/origins") return send([{origin: "https://dienst.example", host_managed: false}, {origin: "https://anders.example", host_managed: false}]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const form = page.locator("form.service-form");
  const field = name => form.getByLabel(name, {exact: true});
  const posted = async n => { for (let i = 0; i < 50 && sent.length < n; i++) await page.waitForTimeout(100); return sent[n - 1]; };
  // As a link on another page of the app: handled in the page, without a new load.
  const follow = href => page.evaluate(to => { const link = document.createElement("a"); link.href = to; document.body.append(link); link.click(); link.remove(); }, href);

  const english = await page.evaluate(() => localStorage.getItem("lumen-language") === "en");
  const words = english
    ? {stays: "stays with the old address", change: "Change access", revoke: "Revoke access", head: "Change service access", as: "As before (header “Authorization”)", token: "Token / secret", save: "Check and save", anyway: "Save anyway", cancel: "Cancel", name: "Name"}
    : {stays: "bleibt bei der alten Adresse", change: "Zugang ändern", revoke: "Zugriff widerrufen", head: "Dienstzugang ändern", as: "Wie bisher (Kopfzeile „Authorization“)", token: "Token / Secret", save: "Prüfen und speichern", anyway: "Trotzdem speichern", cancel: "Abbrechen", name: "Name"};

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=settings&section=connections");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  const first = page.locator("details.service-card, details").filter({hasText: "Lesekonto Speicher"}).first();
  await first.locator("summary").click();
  // The two actions of an access stand apart.
  const [change, revoke] = [await first.getByRole("button", {name: words.change}).boundingBox(), await first.getByRole("button", {name: words.revoke}).boundingBox()];
  assert(revoke.x - (change.x + change.width) >= 8 || revoke.y - (change.y + change.height) >= 8, "The two actions run into each other: " + JSON.stringify([change, revoke]));
  await first.getByRole("button", {name: words.change}).click();
  await form.getByRole("heading", {name: words.head + ": Lesekonto Speicher"}).waitFor();
  assert(await field(words.name).inputValue() === "Lesekonto Speicher", "The name is filled in");
  assert(await field(words.token).inputValue() === "" && await page.evaluate(() => document.activeElement?.getAttribute("name") === "token_secret"),
    "The token field is empty and has the focus");
  assert((await form.locator("select[name=origin]").inputValue()) === "https://dienst.example", "The address is chosen");
  // The words of the chosen entry: `innerText` of the form holds them in one browser and not in the others.
  const chosen = await form.locator("select").nth(1).evaluate(list => list.selectedOptions[0].textContent);
  assert(chosen === words.as, "The way it is sent stays by default: " + chosen);
  await field(words.token).fill("synthetic-expired-token");
  await shot("zugang-aendern");
  await form.getByRole("button", {name: words.save}).click();
  const tried = await posted(1);
  assert(tried.id === entries[0].id && tried.revision === 3 && tried.keep === true && tried.check === true && tried.auth === "" && tried.token_id === "" && tried.lead === "",
    "A change keeps what was permitted and tries the key: " + JSON.stringify(tried));
  await form.getByRole("alert").waitFor();
  assert(await field(words.token).inputValue() === "synthetic-expired-token", "A refused change stays in the form");
  await shot("zugang-abgelehnt");
  await form.getByRole("button", {name: words.anyway}).click();
  const stored = await posted(2);
  assert(stored.check === false && stored.token_secret === "synthetic-expired-token" && stored.revision === 3, "Stored all the same by the person's word: " + JSON.stringify(stored));
  await form.waitFor({state: "detached"});
  await page.getByRole("status").filter({hasText: english ? "without checking" : "ohne den Schlüssel zu prüfen"}).waitFor();

  // The link that names an access opens it, one after the other, also after leaving the settings in between.
  for (const [entry, n] of [[entries[1], 0], [entries[0], 1], [entries[1], 2]]) {
    await page.goto(origin + "/?app=infrastructure");
    await page.locator("main").first().waitFor();
    await page.waitForTimeout(300);
    await follow("/?app=settings&section=connections&connection=" + entry.id);
    await form.getByRole("heading", {name: words.head + ": " + entry.title}).waitFor();
    assert(new URL(page.url()).searchParams.get("connection") === entry.id && sent.length === 2, "Opened by the link, nothing sent");
    if (n === 2) {
      await form.getByRole("button", {name: words.cancel}).click();
      assert(await form.count() === 0 && !new URL(page.url()).searchParams.has("connection"), "Closed, the address no longer names it: " + page.url());
    }
  }
  // Only the name: no key is entered, the stored one stays.
  await page.goto(origin + "/?app=settings&section=connections&connection=" + entries[1].id);
  await form.getByRole("heading", {name: words.head + ": Lesekonto Gerät"}).waitFor();
  await field(words.name).fill("Lesekonto Gerät neu");
  await form.getByRole("button", {name: words.save}).click();
  const renamed = await posted(3);
  assert(renamed.title === "Lesekonto Gerät neu" && renamed.token_secret === "" && renamed.check === true, "Only the name: " + JSON.stringify(renamed));
  await form.waitFor({state: "detached"});
  // Another address: the stored text before the token stays with the old one. The field for the new one is offered, not
  // demanded: an address may take its token without a text.
  await page.goto(origin + "/?app=settings&section=connections&connection=" + entries[0].id);
  await form.getByRole("heading", {name: words.head + ": Lesekonto Speicher"}).waitFor();
  const lead = form.locator("input[name=lead]"), address = form.locator("select[name=origin]");
  assert(await lead.count() === 0, "As before, nothing to type");
  await address.selectOption("https://anders.example");
  await lead.waitFor();
  assert(!await lead.evaluate(input => input.required) && (await form.innerText()).includes(words.stays), "The text is offered anew: " + await form.innerText());
  await address.selectOption("https://dienst.example");
  assert(await lead.count() === 0 && await form.locator("select").nth(1).inputValue() === "", "Back at its address it stays as before");
  await address.selectOption("https://anders.example");
  await field(words.token).fill("synthetic-new-address-token");
  await shot("zugang-neue-adresse");
  await form.getByRole("button", {name: words.save}).click();
  const bare = await posted(4);
  assert(bare?.origin === "https://anders.example" && bare.auth === "api_key" && bare.header === "Authorization" && bare.lead === "", "Saved without a text: " + JSON.stringify(bare));
  // The made-up service refuses the token, so the form stays; with a text it is sent the same way.
  await form.getByRole("alert").waitFor();
  await lead.fill("Key ");
  await form.getByRole("button", {name: words.save}).click();
  const moved = await posted(5);
  assert(moved?.origin === "https://anders.example" && moved.auth === "api_key" && moved.header === "Authorization" && moved.lead === "Key ", "Entered anew: " + JSON.stringify(moved));
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + "/?app=settings&section=connections&connection=" + entries[0].id);
  await form.getByRole("heading", {name: words.head + ": Lesekonto Speicher"}).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling");
  await page.setViewportSize({width: 1440, height: 900});
}
