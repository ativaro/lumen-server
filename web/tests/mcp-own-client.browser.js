// A service that signs up no program, against synthetic responses: Settings → Dienstzugänge shows the redirect
// address to copy and two fields; a refused secret keeps them; afterwards another identifier can be entered.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const callback = "https://lumen.example/api/services/mcp/oauth/callback";
  const id = "60000000-0000-4000-8000-000000000050";
  const entry = {id, revision: 1, title: "Dateidienst", origin: "https://files.example", enabled: true, has_headers: false,
    allow_plaintext: false, allow_tools: true, target_approval_required: false, oauth: true, oauth_ready: false};
  const sent = [];
  let flow = {status: "client_required", url: null, redirect: callback};
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === `/services/mcp/${id}/oauth`) {
      if (method === "POST") {
        const body = request.postDataJSON(); sent.push(body);
        // A mistyped identifier: the service shows its own error page and never sends the person back.
        if (body.client_secret === "synthetic-typo") flow = {status: "waiting", url: "https://accounts.example/authorize", redirect: callback};
        else if (body.client_secret === "synthetic-wrong") flow = {status: "failed", url: null, redirect: callback};
        else if (body.client_secret) {
          flow = {status: "ready", url: null};
          Object.assign(entry, {oauth_ready: true, oauth_own: true, oauth_redirect: callback});
        }
        return send({status: "starting"});
      }
      return send(flow);
    }
    if (path === "/services/mcp") return send([entry]);
    if (path === "/events/stream") return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    if (path === "/services" || path === "/services/calls") return send([]);
    if (path === "/services/origins") return send([{origin: entry.origin, host_managed: false}]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=settings&section=connections");
  await page.evaluate(() => {
    window.copied = "";
    Object.defineProperty(navigator, "clipboard", {configurable: true, value: {writeText: async text => { window.copied = text; }}});
  });
  const login = page.locator(".remote-mcp-login"), form = login.locator("form");
  assert(await form.count() === 0, "Nothing new before the service says it needs an own client");
  await login.getByRole("button", {name: "Beim Dienst anmelden", exact: true}).click();
  const address = form.getByLabel("Rücksprungadresse", {exact: true});
  await address.waitFor();
  assert(await address.inputValue() === callback && await address.getAttribute("readonly") !== null, "The redirect address, not editable");
  await form.getByRole("button", {name: "Adresse kopieren", exact: true}).click();
  await form.getByRole("status").filter({hasText: "Rücksprungadresse kopiert."}).waitFor();
  assert(await page.evaluate(() => window.copied) === callback, "Copied");

  // Light and dark, wide and narrow.
  for (const theme of ["atelier", "graphite"]) for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 900});
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await page.evaluate(() => document.fonts.ready);
    await form.scrollIntoViewIfNeeded();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "No horizontal overflow " + theme + " " + width);
    if (screenshot) { await page.waitForTimeout(300); await screenshot(theme + "-" + width); }
  }

  const client = form.getByLabel("Kennung (Client-ID)", {exact: true});
  const secret = form.getByLabel("Geheimnis (Client-Secret), falls der Dienst eines ausgibt", {exact: true});
  assert(await secret.getAttribute("type") === "password", "The secret is hidden");
  await client.fill("synthetic-mistyped");
  await secret.fill("synthetic-typo");
  await form.getByRole("button", {name: "Mit dieser Kennung anmelden", exact: true}).click();
  await login.getByRole("link", {name: "Anmeldung öffnen"}).waitFor();
  assert(await form.count() === 0, "While the sign-in waits the fields are closed");
  await login.getByRole("button", {name: "Andere Kennung eintragen", exact: true}).click();
  assert(await form.getByText("Die bisherige Kennung bleibt", {exact: false}).count() === 0, "Nothing is saved yet");

  await client.fill("synthetic-client.apps.example");
  await secret.fill("synthetic-wrong");
  await form.getByRole("button", {name: "Mit dieser Kennung anmelden", exact: true}).click();
  await login.getByRole("status").filter({hasText: "Prüfe Kennung, Geheimnis, Rücksprungadresse und Zielzulassung"}).waitFor();
  assert(sent.length === 3 && sent[2].client_id === "synthetic-client.apps.example" && sent[2].client_secret === "synthetic-wrong",
    "Sent once: " + JSON.stringify(sent));
  assert(await secret.inputValue() === "", "The secret does not stay in the page");

  await client.fill("synthetic-client.apps.example");
  await secret.fill("synthetic-right");
  await form.getByRole("button", {name: "Mit dieser Kennung anmelden", exact: true}).click();
  await form.waitFor({state: "detached"});
  await page.getByText("Beim Dienst angemeldet", {exact: false}).waitFor();
  const changed = "https://main.invalid/api/services/mcp/oauth/callback";
  entry.oauth_redirect = changed;
  await page.reload();
  await login.getByRole("button", {name: "Andere Kennung eintragen", exact: true}).waitFor();
  assert(await login.getByLabel("Rücksprungadresse", {exact:true}).inputValue({timeout:3000}) === changed,
    "A saved client shows the new main address without having to change its identifier");
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {configurable:true,
    value:{writeText:async text=>{window.copied=text;}}}));
  await login.getByRole("button",{name:"Adresse kopieren",exact:true}).click();
  assert(await page.evaluate(()=>window.copied)===changed,"New address copied");

  await login.getByRole("button", {name: "Andere Kennung eintragen", exact: true}).click();
  await form.getByText("Die bisherige Kennung bleibt", {exact: false}).waitFor();
  assert(await address.inputValue() === changed && await client.inputValue() === "" && await secret.inputValue() === "", "Empty fields, same address");
  await form.getByRole("button", {name: "Abbrechen", exact: true}).click();
  assert(await form.count() === 0 && sent.length === 4, "Closed without sending");
  return "Redirect address, two fields, refused secret, change of identifier";
}
