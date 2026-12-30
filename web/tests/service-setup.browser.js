// Known services, from nothing to a connected mailbox, calendar and contacts against a made-up server and provider
// (service-setup.html reads the real server/service_directory.json). Wide and narrow, German and English.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  const assert = (value, message) => { if (!value) throw Error(message); };
  const base = origin + "/tests/service-setup.html";
  const state = read => page.evaluate(read);
  const fits = async label => assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "horizontal overflow: " + label);
  const shot = async label => {
    await page.evaluate(() => document.fonts.ready); await fits(label);
    if (screenshot) { await page.waitForTimeout(250); await screenshot(label); }
  };
  const words = {
    de: {add: "Konto hinzufügen", address: "E-Mail-Adresse", connect: "Google-Konto verbinden", allow: "Adressen erlauben", begin: "Anmeldung beginnen",
      next: "Erledigt, weiter", step: "Schritt 1 von 6", redirect: "Rücksprungadresse", id: "Kennung (Client-ID)", secret: "Geheimnis (Client-Secret), falls der Dienst eines ausgibt",
      own: "Mit dieser Kennung anmelden", sign: "Jetzt anmelden", done: "Verbunden. 3 Mails gefunden.", kind: "Gmail über einen Dienstzugang", tools: "alle Werkzeuge"},
    en: {add: "Add account", address: "Email address", connect: "Connect Google account", allow: "Allow addresses", begin: "Start sign-in",
      next: "Done, next", step: "Step 1 of 6", redirect: "Redirect URI", id: "Client ID", secret: "Client secret, if the service issues one",
      own: "Sign in with this client ID", sign: "Sign in now", done: "Connected. Found 3 emails.", kind: "Gmail through a service connection", tools: "all tools"},
  };
  const redirect = "https://lumen.example/api/services/mcp/oauth/callback";
  const guide = () => page.locator(".service-setup");
  const button = name => guide().getByRole("button", {name, exact: true});
  const signInAndApprove = async w => {
    const link = guide().getByRole("link", {name: w.sign});
    await link.waitFor();
    assert((await link.getAttribute("href")).startsWith("https://accounts.example/"), "the provider's sign-in page");
    await state(() => window.fixture.approve());
  };

  // Mail: the empty inbox, the address, one button, the steps.
  async function mail(lang, width, theme) {
    const w = words[lang], label = lang + "-" + theme + "-" + width;
    await page.setViewportSize({width, height: 900});
    await page.goto(base + "?area=accounts&theme=" + theme + "&lang=" + lang);
    await page.getByRole("button", {name: w.add, exact: true}).click();
    await page.getByLabel(w.address, {exact: true}).fill("person@gmail.com");
    const section = page.locator(".li-form-section").filter({hasText: w.kind});
    await section.getByRole("button", {name: w.connect, exact: true}).click();
    await guide().getByText("https://gmailmcp.googleapis.com", {exact: true}).waitFor();
    const notice = await guide().innerText();
    assert(notice.includes("External") && notice.includes("Gemini"), "Only external Google accounts in testing, not Gemini API keys");
    assert(lang === "de" ? /IP-Adresse.*Heimnetz.*sieben Tagen/s.test(notice) : /IP address.*home network.*seven days/s.test(notice), "Google prerequisites before granting access");
    assert(await guide().locator("li").count() === 3, "the three targets are named");
    await shot(label + "-targets");
    await button(w.allow).click();
    assert(!(await guide().textContent()).includes(w.tools), "an app's connection gives runs no tools, so the guide says nothing of it");
    await button(w.begin).click();
    await guide().getByText(w.step, {exact: true}).waitFor();
    const saved = await state(() => window.fixture.posted.find(p => p.path === "/services/mcp").body);
    assert(saved.url === "https://gmailmcp.googleapis.com/mcp/v1" && saved.oauth === true && saved.allow_tools === false
      && saved.scopes.join() === "https://www.googleapis.com/auth/gmail.modify", "a connection for the apps alone, with the entry's rights: " + JSON.stringify(saved));
    assert(await guide().locator("input").count() === 0, "no fields before the last step");
    await shot(label + "-step1");
    await button(w.next).click();
    assert(await guide().locator('input[readonly]').inputValue()==='Lumen','A copy field for the project name');
    await button(w.next).click();
    assert(await guide().getByLabel(w.redirect, {exact: true}).inputValue() === redirect, "the redirect address to copy");
    const fields=await guide().locator('input[readonly]').evaluateAll(inputs=>inputs.map(el=>el.value));
    for(const value of ['Lumen',redirect,'Gmail API','gmailmcp.googleapis.com',...saved.scopes])
      assert(fields.includes(value),'Missing Google copy field '+value);
    assert(await guide().getByRole('button',{name:lang==='de'?'Kopieren':'Copy',exact:true}).count()===fields.length,'Each value has a copy button');
    await shot(label + "-step3");
    for (let i = 0; i < 3; i++) await button(w.next).click();
    assert(await button(w.next).count() === 0, "the last step ends at the fields");
    await guide().getByLabel(w.id, {exact: true}).fill("synthetic-client.apps.example");
    const pending=lang==="de"?"Der geheime Clientschlüssel fehlt noch.":"The client secret is still missing.";
    assert((await guide().innerText()).includes(pending),"Only the client secret is missing");
    await guide().getByLabel(w.secret, {exact: true}).fill("synthetic-client-secret");
    assert(!(await guide().innerText()).includes(pending),"The client secret is present");
    await shot(label + "-fields");
    await button(w.own).click();
    await guide().getByRole("link", {name: w.sign}).waitFor();
    assert(!await page.content().then(html => html.includes("synthetic-client-secret")), "the secret stays nowhere on the page");
    await shot(label + "-waiting");
    await signInAndApprove(w);
    await page.getByText(w.done, {exact: true}).waitFor();
    const account = await state(() => window.fixture.accounts[0]);
    assert(account.address === "person@gmail.com" && account.service_id === saved.id, "the mailbox uses the chosen account");
    await shot(label + "-connected");
  }

  await mail("de", 1440, "graphite");
  // Calendar, in the same page: the client is there already, so no steps and no typing.
  await page.getByRole("button", {name: words.de.add, exact: true}).click();
  await page.locator(".li-connect-details > summary", {hasText: "Kalender verbinden"}).click();
  await page.locator(".li-connect-calendar").getByRole("button", {name: words.de.connect, exact: true}).click();
  await button(words.de.allow).click();
  await button(words.de.begin).click();
  await button("Mit der Kennung aus „Google Mail“ anmelden").waitFor();
  assert(await guide().locator("input").count() === 0, "nothing to type a second time");
  await shot("de-graphite-1440-calendar-reuse");
  await button("Mit der Kennung aus „Google Mail“ anmelden").click();
  await signInAndApprove(words.de);
  await page.getByText("Google über einen Dienstzugang", {exact: false}).waitFor();
  // Contacts, from the Inbox settings: chosen and saved, without pressing „Speichern“.
  await page.getByText("Einrichten", {exact: true}).click();
  await page.getByRole("button", {name: "Einstellungen", exact: true}).click();
  await page.getByRole("button", {name: words.de.connect, exact: true}).click();
  await button(words.de.allow).click();
  await button(words.de.begin).click();
  await button("Mit der Kennung aus „Google Mail“ anmelden").click();
  await signInAndApprove(words.de);
  await page.getByText("Verbunden. Abruf gelungen.", {exact: true}).waitFor();
  const contacts = await state(() => ({chosen: window.fixture.preferences.contact_service_id, saved: window.fixture.connections[2].id, count: window.fixture.connections.length}));
  assert(contacts.chosen === contacts.saved && contacts.count === 3, "contacts chosen and saved: " + JSON.stringify(contacts));
  const select = page.getByLabel("Google-Kontakte beim Schreiben", {exact: true});
  assert(await select.inputValue() === contacts.saved, "the chosen account shows");
  assert(await page.getByRole("button", {name: words.de.connect, exact: true}).count() === 0, "no second way in once it is chosen");
  assert((await state(() => window.fixture.unknown)).length === 0, "unexpected requests: " + await state(() => window.fixture.unknown.join()));

  // The same way narrow, in the light theme and in English.
  await mail("de", 390, "atelier");
  await mail("en", 1440, "atelier");
  await mail("en", 390, "graphite");

  // Who does not run the server is told what to ask for and gets no button that would allow it.
  await page.setViewportSize({width: 390, height: 900});
  await page.goto(base + "?view=settings&member&theme=graphite");
  await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
  await page.getByRole("button", {name: "Google Mail verbinden", exact: true}).click();
  await guide().getByText("Bitte deine Serververwaltung", {exact: false}).waitFor();
  assert(await button("Adressen erlauben").count() === 0 && await button("Erneut prüfen").count() === 1, "only the administrator allows targets");
  await shot("de-graphite-390-member");
  assert(await state(() => window.fixture.posted.length) === 0, "nothing written");

  // Settings: the list with its search, the way to any other address, and a service without steps of its own.
  for (const [theme, width] of [["graphite", 1440], ["atelier", 390]]) {
    await page.setViewportSize({width, height: 900});
    await page.goto(base + "?view=settings&theme=" + theme);
    await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
    const list = page.locator(".service-list");
    await list.getByText("Beispieldienst", {exact: true}).waitFor();
    assert(await list.locator(".list-row").count() === await state(() => window.fixture.total), "every entry is listed");
    await shot("de-" + theme + "-" + width + "-list");
    await list.getByLabel("Dienst suchen", {exact: true}).fill("google kalen");
    assert(await list.locator(".list-row").count() === 1, "the search narrows the list");
    await list.getByLabel("Dienst suchen", {exact: true}).fill("gibt es nicht");
    await list.getByText("Kein Dienst mit diesem Namen.", {exact: true}).waitFor();
    await page.getByRole("button", {name: "Andere Adresse eintragen", exact: true}).click();
    await page.getByLabel("Geheimer Endpunkt", {exact: true}).waitFor();
    assert(await list.count() === 0, "the list gives way to the form");
    await page.getByRole("button", {name: "Abbrechen", exact: true}).click();
  }
  await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
  await page.getByRole("button", {name: "Beispieldienst verbinden", exact: true}).click();
  await button("Adressen erlauben").click();
  await button("Anmeldung beginnen").click();
  await guide().getByRole("link", {name: "Jetzt anmelden"}).waitFor();
  assert(await guide().locator("input").count() === 0, "a service that signs Lumen up itself asks for nothing");
  // Left and picked up again: the same connection, not a second one.
  await button("Später weitermachen").click();
  await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
  await page.getByRole("button", {name: "Beispieldienst verbinden", exact: true}).click();
  await button("Anmeldung beginnen").click();
  await signInAndApprove(words.de);
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
  assert(await state(() => window.fixture.connections.length) === 1, "picked up, not made twice");
  assert(await state(() => window.fixture.connections[0].allow_tools) === true, "a connection for tasks");
  await page.getByText("Werkzeugzugriff aktiviert", {exact: false}).waitFor();
  assert(await page.getByRole("button", {name: "Projektfreigaben", exact: true}).count() === 1, "grants as for any connection with tools");
  await shot("de-atelier-390-settings-connected");
  // The list says so and offers no second setup.
  await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
  const row = page.locator(".service-list .list-row").filter({hasText: "Beispieldienst"});
  await row.getByText("Zugang gespeichert", {exact: true}).waitFor();
  assert(await row.getByRole("button").count() === 0, "no second setup from the list");
  await state(() => { document.documentElement.dataset.theme = "midnight"; });
  await row.scrollIntoViewIfNeeded();
  await shot("de-midnight-390-list-connected");

  // Services for tasks: the note one of them wants read first, the consent, and an own client's steps.
  for (const [theme, width] of [["glass", 1440], ["midnight", 390], ["midnight", 1440], ["glass", 390]]) {
    await page.setViewportSize({width, height: 900});
    await page.goto(base + "?view=settings&theme=" + theme);
    await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
    const list = page.locator(".service-list");
    await list.getByText("Jira und Confluence", {exact: true}).waitFor();
    await shot("de-" + theme + "-" + width + "-list");
    await page.getByRole("button", {name: "Andere Adresse eintragen", exact: true}).scrollIntoViewIfNeeded();
    await list.getByLabel("Dienst suchen", {exact: true}).fill("atlassian");
    assert(await list.locator(".list-row").count() === 1, "found by the provider's name");
    await list.getByRole("button", {name: "Jira und Confluence verbinden", exact: true}).click();
    await button("Adressen erlauben").click();
    await guide().getByText("Add domain", {exact: false}).waitFor();
    assert(await guide().getByLabel("Rücksprungadresse", {exact: true}).inputValue() === redirect, "the address the note speaks of");
    await guide().getByText("alle Werkzeuge dieses Dienstes", {exact: false}).waitFor();
    await button("Anmeldung beginnen").scrollIntoViewIfNeeded();
    await shot("de-" + theme + "-" + width + "-note");
    await button("Abbrechen").click();
    assert(await state(() => window.fixture.connections.length) === 0, "nothing saved before „Anmeldung beginnen“");

    await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
    await page.getByRole("button", {name: "Asana verbinden", exact: true}).click();
    await button("Adressen erlauben").click();
    await button("Anmeldung beginnen").click();
    await guide().getByText("Schritt 1 von 5", {exact: true}).waitFor();
    const saved = await state(() => window.fixture.posted.find(p => p.path === "/services/mcp").body);
    assert(saved.allow_tools === true && !("scopes" in saved), "for tasks, and no rights where none are asked: " + JSON.stringify(saved));
    await shot("de-" + theme + "-" + width + "-own-client");
  }

  // Services that ask for something first: the person's own address, a key instead of a sign-in, or both.
  const open = async (title, theme, width, lang = "de") => {
    await page.setViewportSize({width, height: 900});
    await page.goto(base + "?view=settings&theme=" + theme + "&lang=" + lang);
    await page.getByRole("button", {name: lang === "de" ? "Verbindung hinzufügen" : "Add connection", exact: true}).click();
    await page.getByRole("button", {name: lang === "de" ? title + " verbinden" : "Connect " + title, exact: true}).click();
  };
  const again = async (title, address) => {
    await button("Später weitermachen").click();
    await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
    await page.getByRole("button", {name: title + " verbinden", exact: true}).click();
    assert(await guide().getByLabel(address, {exact: true}).inputValue() !== "", "the address is there again");
  };
  const connections = () => state(() => window.fixture.connections);
  for (const [theme, width] of [["glass", 1440], ["midnight", 390]]) {
    const label = "de-" + theme + "-" + width;
    await open("Home Assistant", theme, width);
    const address = guide().getByLabel("Adresse deines Home Assistant", {exact: true});
    await address.fill("not an address");
    await button("Weiter").click();
    await guide().getByText("Das ist keine Adresse eines Dienstes.", {exact: false}).waitFor();
    await shot(label + "-address");
    // As copied from Home Assistant, without a scheme.
    await address.fill(" ha.example.com:8123/api/mcp ");
    await address.press("Enter");
    await guide().getByText("https://ha.example.com:8123", {exact: true}).waitFor();
    assert(await guide().locator("input").count() === 0, "the target is allowed before a key is asked for");
    await button("Adressen erlauben").click();
    const key = guide().getByLabel("Langlebiges Zugriffstoken", {exact: true});
    await key.waitFor();
    assert(await key.getAttribute("type") === "password", "the key is not shown");
    await guide().getByText("alle Werkzeuge dieses Dienstes", {exact: false}).waitFor();
    await shot(label + "-key");
    await button("Adresse ändern").click();
    await address.fill("https://ha.example.com:8123");
    await button("Weiter").click();
    await key.fill("  Bearer wrong-key ");
    await button("Verbinden").click();
    await guide().getByText("den Schlüssel nicht angenommen", {exact: false}).waitFor();
    let saved = (await connections())[0];
    assert(saved.url === "https://ha.example.com:8123/api/mcp" && saved.headers.Authorization === "Bearer wrong-key"
      && saved.allow_tools === false && saved.oauth === false && saved.entry === "home-assistant", "saved without tools: " + JSON.stringify(saved));
    assert(await key.inputValue() === "" && !await page.content().then(html => html.includes("wrong-key")), "the key stays nowhere on the page");
    await guide().getByRole("alert").scrollIntoViewIfNeeded();
    await shot(label + "-refused");
    await again("Home Assistant", "Adresse deines Home Assistant");
    await button("Weiter").click();
    await key.fill("synthetic-key");
    await key.press("Enter");
    await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
    const all = await connections();
    assert(all.length === 1 && all[0].allow_tools === true && all[0].revision === 3 && all[0].headers.Authorization === "Bearer synthetic-key"
      && all[0].entry === "home-assistant", "the same connection, now with tools: " + JSON.stringify(all));
    await page.getByRole("button", {name: "Verbindung hinzufügen", exact: true}).click();
    await page.locator(".service-list .list-row").filter({hasText: "Home Assistant"}).getByText("Zugang gespeichert", {exact: true}).waitFor();
  }

  // Unencrypted in the own network: allowed by the administrator as such, and by the person before the key.
  await open("n8n", "midnight", 1440);
  await guide().getByLabel("Adresse deines n8n", {exact: true}).fill("http://192.0.2.7:5678/");
  await button("Weiter").click();
  await guide().getByText("Verbindungen sind unverschlüsselt", {exact: false}).waitFor();
  await button("Adressen erlauben").click();
  await guide().getByLabel("Persönliches Zugriffstoken", {exact: true}).fill("synthetic-key");
  assert(await button("Verbinden").isDisabled(), "not without her yes to the unencrypted way");
  await shot("de-midnight-1440-unencrypted");
  await guide().getByRole("checkbox").check();
  await button("Verbinden").click();
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
  const plainly = await state(() => ({saved: window.fixture.connections[0], origin: window.fixture.posted.find(p => p.path === "/services/origins").body}));
  assert(plainly.saved.url === "http://192.0.2.7:5678/mcp-server/http" && plainly.saved.allow_plaintext === true
    && plainly.origin.allow_plaintext === true, "kept as unencrypted: " + JSON.stringify(plainly));

  // A fixed address that takes a key.
  await open("Zapier", "glass", 390);
  await button("Adressen erlauben").click();
  await guide().getByLabel("API-Token", {exact: true}).fill("synthetic-key");
  await shot("de-glass-390-zapier");
  await button("Verbinden").click();
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
  assert((await connections())[0].url === "https://mcp.zapier.com/api/v1/connect", "the entry's address");

  // The own address with a sign-in: only https.
  await open("GitLab auf eigenem Server", "glass", 1440);
  const gitlab = guide().getByLabel("Adresse deines GitLab", {exact: true});
  await gitlab.fill("http://gitlab.example");
  await button("Weiter").click();
  await guide().getByText("nur mit einer Adresse mit https", {exact: false}).waitFor();
  await gitlab.fill("https://gitlab.example/");
  await button("Weiter").click();
  await button("Adressen erlauben").click();
  await shot("de-glass-1440-own-gitlab");
  await button("Anmeldung beginnen").click();
  await signInAndApprove(words.de);
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
  const own = (await connections())[0];
  assert(own.url === "https://gitlab.example/api/v4/mcp" && own.entry === "gitlab-own" && own.allow_tools === true, JSON.stringify(own));

  // GitHub: an own client, and how it hands over its secret comes from the entry.
  await open("GitHub", "midnight", 390);
  await button("Adressen erlauben").click();
  await button("Anmeldung beginnen").click();
  await guide().getByText("Schritt 1 von 2", {exact: true}).waitFor();
  await shot("de-midnight-390-github");
  await button("Erledigt, weiter").click();
  await guide().getByLabel("Kennung (Client-ID)", {exact: true}).fill("synthetic-github-client");
  await guide().getByLabel("Geheimnis (Client-Secret), falls der Dienst eines ausgibt", {exact: true}).fill("synthetic-client-secret");
  await button("Mit dieser Kennung anmelden").click();
  await signInAndApprove(words.de);
  await page.getByText(/Werkzeugliste erreichbar/).first().waitFor();
  const started = await state(() => window.fixture.posted.filter(p => p.path.endsWith("/oauth")).at(-1).body);
  assert(started.token_auth === "client_secret_post", "the entry's way goes with the client");

  // The same in English.
  await open("Outline", "glass", 390, "en");
  await guide().getByLabel("Address of your Outline", {exact: true}).waitFor();
  await shot("en-glass-390-address");
  assert((await state(() => window.fixture.unknown)).length === 0, "unexpected requests: " + await state(() => window.fixture.unknown.join()));
  return "mail, calendar and contacts from empty to connected; list, search, other address, member, resume, task services; own address and key";
}
