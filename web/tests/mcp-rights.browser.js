// The rights of a sign-in and her client of another connection, against synthetic responses: Settings → Dienstzugänge
// shows the rights in plain words, she unticks one and takes the saved client without typing it again.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const callback = "https://lumen.example/api/services/mcp/oauth/callback";
  const id = "60000000-0000-4000-8000-000000000051", other = "60000000-0000-4000-8000-000000000052";
  const rights = ["https://mail.example/", "https://api.example/auth/mail.readonly", "https://api.example/auth/mail.send",
    "https://api.example/auth/mail.settings.basic", "calendar.events"];
  const entry = {id, revision: 1, title: "Postdienst", origin: "https://mail.example", enabled: true, has_headers: false,
    allow_plaintext: false, allow_tools: true, target_approval_required: false, oauth: true, oauth_ready: false};
  const sent = [];
  let flow = {status: "client_required", url: null, redirect: callback, scopes: rights, chosen: null,
    reuse: [{id: other, title: "Kalenderdienst"}], issuer: "https://accounts.example"};
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === `/services/mcp/${id}/oauth`) {
      if (method === "POST") {
        sent.push(request.postDataJSON());
        if (sent.at(-1).reuse) {
          flow = {status: "ready", url: null};
          Object.assign(entry, {oauth_ready: true, oauth_own: true, oauth_redirect: callback,
            oauth_scopes: rights, oauth_chosen: sent.at(-1).scopes});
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
  const login = page.locator(".remote-mcp-login"), form = login.locator("form");
  await login.getByRole("button", {name: "Beim Dienst anmelden", exact: true}).click();
  const group = form.getByRole("group", {name: "Das darf Lumen dann bei diesem Dienst"});
  await group.waitFor();
  const words = await group.locator("label.checkbox-label").allInnerTexts();
  const scopes = await group.locator("input[readonly]").evaluateAll(inputs=>inputs.map(input=>input.value));
  assert(await group.getByRole("button",{name:"Kopieren",exact:true}).count()===rights.length,"Every right can be copied");
  assert(JSON.stringify(words.map((text,i) => [text.trim(),scopes[i]])) === JSON.stringify([
    ["Alles bei mail.example", rights[0]], ["mail: nur lesen", rights[1]], ["mail: senden", rights[2]],
    ["mail basic: Einstellungen", rights[3]], ["calendar events (nicht näher beschrieben)", rights[4]]]), "Plain words: " + JSON.stringify(words));
  assert(await group.locator("input:checked").count() === 5, "Without a choice everything the service names");
  await form.getByText("Bei accounts.example ist schon eine Kennung von dir hinterlegt", {exact: false}).waitFor();

  for (const theme of ["atelier", "graphite"]) for (const width of [1440, 390]) {
    await page.setViewportSize({width, height: 1100});
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await page.evaluate(() => document.fonts.ready);
    await group.scrollIntoViewIfNeeded();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "No horizontal overflow " + theme + " " + width);
    if (screenshot) { await page.waitForTimeout(300); await screenshot(theme + "-" + width); }
  }

  // Enter in a field sends what she typed, not the saved client that stands above it.
  await form.getByLabel("Kennung (Client-ID)").fill("typed-client");
  await form.getByLabel("Geheimnis (Client-Secret), falls der Dienst eines ausgibt").fill("typed-secret");
  const posted = page.waitForRequest(request => request.method() === "POST" && request.url().endsWith(`/services/mcp/${id}/oauth`));
  // The form goes while the sign-in is prepared and comes back anew with the next answer.
  const answered = page.waitForResponse(response => response.request().method() === "GET" && response.url().endsWith(`/services/mcp/${id}/oauth`));
  await form.getByLabel("Kennung (Client-ID)").press("Enter");
  const typed = (await posted).postDataJSON();
  await answered;
  assert(JSON.stringify(typed) === JSON.stringify({client_id: "typed-client", client_secret: "typed-secret", scopes: rights}), "Enter sends the typed client: " + JSON.stringify(typed));
  await group.waitFor();

  const take = form.getByRole("button", {name: "Mit der Kennung aus „Kalenderdienst“ anmelden", exact: true});
  for (const box of await group.locator("input[type=checkbox]").all()) await box.uncheck();
  await take.click();
  await login.getByRole("alert").filter({hasText: "Lass mindestens ein Häkchen stehen."}).waitFor();
  assert(sent.length === 2, "Nothing sent without a right");
  await group.getByRole("checkbox", {name: "mail: nur lesen"}).check();
  await group.getByRole("checkbox", {name: "mail: senden"}).check();
  await take.click();
  await form.waitFor({state: "detached"});
  assert(JSON.stringify(sent.at(-1)) === JSON.stringify({reuse: other, scopes: [rights[1], rights[2]]}), "Her client and the choice: " + JSON.stringify(sent.at(-1)));

  await page.reload();
  await login.getByRole("button", {name: "Andere Kennung eintragen", exact: true}).click();
  assert(await group.locator("input[type=checkbox]").count() === 5 && await group.locator("input:checked").count() === 2, "Her choice is shown again");
  return "Rights in plain words, one choice, saved client taken without typing";
}
