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
      own: "Mit dieser Kennung anmelden", sign: "Jetzt anmelden", done: "Gmail-Postfach verbunden.", kind: "Gmail über einen Dienstzugang"},
    en: {add: "Add account", address: "Email address", connect: "Connect Google account", allow: "Allow addresses", begin: "Start sign-in",
      next: "Done, next", step: "Step 1 of 6", redirect: "Redirect URI", id: "Client ID", secret: "Client secret, if the service issues one",
      own: "Sign in with this client ID", sign: "Sign in now", done: "Gmail mailbox connected.", kind: "Gmail through a service connection"},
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
    assert(await guide().locator("li").count() === 3, "the three targets are named");
    await shot(label + "-targets");
    await button(w.allow).click();
    await button(w.begin).click();
    await guide().getByText(w.step, {exact: true}).waitFor();
    const saved = await state(() => window.fixture.posted.find(p => p.path === "/services/mcp").body);
    assert(saved.url === "https://gmailmcp.googleapis.com/mcp/v1" && saved.oauth === true && saved.allow_tools === false
      && saved.scopes.join() === "https://www.googleapis.com/auth/gmail.modify", "a connection for the apps alone, with the entry's rights: " + JSON.stringify(saved));
    assert(await guide().locator("input").count() === 0, "no fields before the last step");
    await shot(label + "-step1");
    await button(w.next).click(); await button(w.next).click();
    assert(await guide().getByLabel(w.redirect, {exact: true}).inputValue() === redirect, "the redirect address to copy");
    await shot(label + "-step3");
    for (let i = 0; i < 3; i++) await button(w.next).click();
    assert(await button(w.next).count() === 0, "the last step ends at the fields");
    await guide().getByLabel(w.id, {exact: true}).fill("synthetic-client.apps.example");
    await guide().getByLabel(w.secret, {exact: true}).fill("synthetic-client-secret");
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
  await page.getByText("Google Kontakte ist verbunden.", {exact: true}).waitFor();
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
    assert(await list.locator(".list-row").count() === 4, "every entry is listed");
    await shot("de-" + theme + "-" + width + "-list");
    await list.getByLabel("Dienst suchen", {exact: true}).fill("kalen");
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
  await page.getByText("Beispieldienst ist verbunden.", {exact: true}).waitFor();
  assert(await state(() => window.fixture.connections.length) === 1, "picked up, not made twice");
  await page.getByText("Nur für deine Apps", {exact: false}).waitFor();
  assert(await page.getByRole("button", {name: "Projektfreigaben", exact: true}).count() === 0, "no grants for a connection without tools");
  await shot("de-atelier-390-settings-connected");
  return "mail, calendar and contacts from empty to connected; list, search, other address, member, resume";
}
