// Changing the password, a recovery code with and without a second factor, and the password link: of the server
// command and of the administration, which the person reads about in her sign-in protocol and notices. Every /api
// reply is made up.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  await page.unrouteAll({behavior: "wait"});
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const errors = [], sent = [];
  page.on("pageerror", error => errors.push(error.message));
  const code = "0123456789ABCDEF01234567", made = "FEDCBA9876543210FEDCBA98";
  let signedIn = true, codes = 0, twoFactor = false, admin = false, language = "de", log = [];
  const link = origin + "/#recover=" + made;
  const kept = ["AAAAAAAAAAAAAAAAAAAAAAAA", "BBBBBBBBBBBBBBBBBBBBBBBB", "CCCCCCCCCCCCCCCCCCCCCCCC"];
  const person = (id, name, more) => ({id, name, email: name.toLowerCase().replace(" ", ".") + "@lumen.invalid", admin: false, active: true, version: 0, actions: [], ...more});
  const at = "2026-12-28T09:30:00Z";
  const notice = {id: 1, task_id: null, kind: "message", source_key: "password-link:1", created: at, origin: {}, read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false,
    title: "Link für ein neues Passwort erstellt",
    body: "Ada Admin aus der Serververwaltung hat einen Link erstellt, mit dem man für dein Konto ein neues Passwort setzen kann. Er gilt eine Stunde und nur einmal. Hast du nicht darum gebeten, ändere dein Passwort unter „Anmeldung und Sicherheit“: Damit verfällt der Link."};
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/api/events/stream") return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    if (request.method() === "POST") {
      sent.push([path, request.postDataJSON()]);
      if (path === "/api/security/recovery-codes") { codes++; return route.fulfill({json: {recovery_codes: [made]}}); }
      if (path === "/api/security/password") codes = 0;
      if (path === "/api/security/totp/start") return route.fulfill({json: {secret: "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"}});
      if (path === "/api/security/totp/activate") { twoFactor = true; return route.fulfill({json: {recovery_codes: kept}}); }
      if (path === "/api/people/p/password-link") return route.fulfill({json: {link}});
      // The server does not say whether the address or the code was wrong.
      if (path === "/api/auth/recover" && request.postDataJSON().email.startsWith("typo")) return route.fulfill({status: 403, json: {detail: "Wiederherstellung nicht möglich. Eingaben prüfen."}});
      return route.fulfill({json: {ok: true}});
    }
    if (path === "/api/me" && !signedIn) return route.fulfill({status: 401, json: {detail: "Bitte anmelden."}});
    const data = {
      "/api/me": {user: {id: "u", name: "Alex Beispiel", email: "alex@lumen.invalid", admin, csrf: "fixture"}},
      "/api/people": [person("u", "Ada Admin", {admin: true}), person("p", "Mia Muster", {actions: ["role", "disable", "password"]})],
      "/api/people/history": {items: [{id: 1, kind: "password_link", actor_id: "u", target_id: "p", old_admin: null, new_admin: null, created: at}], next: null},
      "/api/status": {ready: true},
      "/api/security": {two_factor: twoFactor, codes, log},
      "/api/health": {worker: true},
      "/api/notifications": {items: [notice], next: null, unread: 1},
      "/api/notifications/feed": {items: [notice], next: null},
      "/api/sync-preferences": {enabled: false, revision: 0, profile: {language, appearance: "graphite"}},
    };
    return route.fulfill({json: data[path] ?? []});
  });
  await page.addInitScript(() => {
    localStorage.setItem("lumen-language", new URLSearchParams(location.search).get("lang") || "de");
    localStorage.setItem("lumen-appearance", new URLSearchParams(location.search).get("theme") || "graphite");
  });
  const shot = async name => { await page.screenshot({path: `output/playwright/account-access-${name}.png`, fullPage: true}); };
  const last = path => sent.filter(([to]) => to === path).at(-1)?.[1];
  const sorted = value => JSON.stringify(Object.entries(value ?? {}).sort());
  const same = (a, b) => sorted(a) === sorted(b);

  // Signed in: make a recovery code, then change the password, which ends it.
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(origin + "/?app=settings&section=security");
  const panel = title => page.locator(".settings-layout section", {has: page.getByRole("heading", {name: title, exact: true})});
  const password = panel("Passwort"), recovery = panel("Wiederherstellungscode");
  const makeCode = async secret => {
    await recovery.getByLabel("Aktuelles Passwort").fill(secret);
    await recovery.getByRole("button", {name: "Code erstellen"}).click();
    await recovery.getByText(made).waitFor();
    await recovery.getByText("Gültige Codes: 1.").waitFor();
  };
  await recovery.getByText("Du hast noch keinen.").waitFor();
  check(await recovery.getByLabel("Code aus deiner App").count() === 0, "a second factor is asked for without one");
  await makeCode("the current long phrase");
  check(same(last("/api/security/recovery-codes"), {password: "the current long phrase"}), "wrong code request");
  await password.getByText("alle Wiederherstellungscodes ungültig").waitFor();
  await password.getByLabel("Aktuelles Passwort").fill("the current long phrase");
  await password.getByLabel("Neues Passwort").fill("the new and longer phrase");
  await password.getByRole("button", {name: "Passwort ändern"}).click();
  await password.getByRole("status").filter({hasText: "Erzeuge jetzt unten einen neuen Wiederherstellungscode."}).waitFor();
  await recovery.getByText("Du hast noch keinen.").waitFor();
  check(await recovery.getByText(made).count() === 0, "an ended code stays on screen");
  check(same(last("/api/security/password"), {password: "the current long phrase", new_password: "the new and longer phrase"}), "wrong change request");
  check(await password.getByLabel("Neues Passwort").inputValue() === "", "the form keeps the new password");
  await makeCode("the new and longer phrase");
  // The hint about the length stands under the field it is about.
  const field = await password.getByLabel("Neues Passwort").boundingBox();
  const hint = await password.getByText("Mindestens 14 Zeichen").boundingBox();
  check(Math.abs(hint.x - field.x) < 2 && hint.y > field.y, "the length hint is not under the new password");
  await shot("settings-dark");
  // A button of these forms keeps its own height; beside a labelled field the grid would stretch it.
  for (const name of ["Passwort ändern", "Code erstellen", "Zweiten Faktor einrichten"])
    check((await page.getByRole("button", {name}).boundingBox()).height < 60, name + " is stretched");
  await recovery.getByRole("button", {name: "Sicher verwahrt"}).click();
  check(await recovery.getByText(made).count() === 0, "the code stays on screen");
  await page.goto(origin + "/?app=settings&section=security&theme=atelier");
  await password.getByRole("button", {name: "Passwort ändern"}).waitFor();
  await shot("settings-light");
  await page.setViewportSize({width: 390, height: 844});
  await password.getByRole("button", {name: "Passwort ändern"}).waitFor();
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the narrow page scrolls sideways");
  await shot("settings-narrow");

  // With a second factor a new code takes that factor too.
  twoFactor = true;
  codes = 0;
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(origin + "/?app=settings&section=security&theme=graphite");
  await recovery.getByLabel("Code aus deiner App").fill("123456");
  await shot("settings-second-factor");
  await makeCode("the new and longer phrase");
  check(same(last("/api/security/recovery-codes"), {password: "the new and longer phrase", code: "123456"}), "the second factor is not sent");

  // A kept code that makes the next one is used up: the list still on screen loses it, typed in small letters too.
  twoFactor = false;
  codes = 0;
  await page.goto(origin + "/?app=settings&section=security&theme=graphite");
  const protect = panel("Anmeldung schützen");
  await protect.getByLabel("Aktuelles Passwort").fill("the new and longer phrase");
  await protect.getByRole("button", {name: "Zweiten Faktor einrichten"}).click();
  await protect.getByLabel("Code aus deiner App").fill("123456");
  await protect.getByRole("button", {name: "Aktivieren"}).click();
  const list = protect.locator(".secret-once:not(.full) code");
  await list.waitFor();
  check(await list.textContent() === kept.join("\n"), "not all new codes are listed");
  await recovery.getByLabel("Code aus deiner App").fill(" " + kept[1].toLowerCase() + " ");
  await makeCode("the new and longer phrase");
  check(await list.textContent() === [kept[0], kept[2]].join("\n"), "the used code stays listed: " + await list.textContent());
  twoFactor = false;

  // Signed out: the page without a link says whom to ask, and the new password is a new one for the password manager.
  signedIn = false;
  await page.goto(origin + "/");
  await page.getByRole("button", {name: "Zugang wiederherstellen"}).click();
  await page.getByText("Wer deinen Server betreut").waitFor();
  await page.getByLabel("Wiederherstellungscode").waitFor();
  check(await page.getByLabel("Neues Passwort").getAttribute("autocomplete") === "new-password", "the old password is offered as the new one");
  await shot("recover");

  // The link of the command: the code comes from the address and leaves it, one sentence says what happens.
  let visit = 0;
  const open = async theme => {
    await page.goto(origin + `/?visit=${++visit}&theme=${theme}#recover=${code}`);
    await page.getByRole("heading", {name: "Neues Passwort festlegen"}).waitFor();
  };
  const submit = async email => {
    await page.getByLabel("E-Mail").fill(email);
    await page.getByLabel("Neues Passwort").fill("set by the link, long enough");
    await page.getByRole("button", {name: "Passwort wiederherstellen"}).click();
  };
  const typedCode = page.getByLabel("Wiederherstellungscode");
  await page.setViewportSize({width: 390, height: 844});
  await open("graphite");
  await page.getByText("dein Tresor behält seine eigene Passphrase").waitFor();
  check(!page.url().includes(code), "the code stays in the address");
  check(await typedCode.count() === 0, "the code is asked for");
  await page.getByText("Mindestens 14 Zeichen").waitFor();
  await shot("link-narrow");
  await page.setViewportSize({width: 1440, height: 1000});
  await shot("link-dark");
  // A mistyped address: the link stays and the second try works.
  await submit("typo@lumen.invalid");
  await page.getByRole("alert").filter({hasText: "Stimmt die E-Mail-Adresse?"}).waitFor();
  check(await typedCode.count() === 0, "a refusal drops the link");
  await shot("link-refused");
  await submit("alex@lumen.invalid");
  await page.getByText("Passwort erneuert. Bitte neu anmelden.").waitFor();
  check(same(last("/api/auth/recover"), {code, email: "alex@lumen.invalid", password: "set by the link, long enough"}), "wrong recovery request " + JSON.stringify(last("/api/auth/recover")));
  check(await page.getByLabel("Zweiter Faktor (falls aktiviert)").inputValue() === "", "the link's code moved into the second factor");
  // The used link is gone: a kept code can be typed without reloading.
  await page.getByRole("button", {name: "Zugang wiederherstellen"}).click();
  check(await typedCode.inputValue() === "", "the used link stays in the form");

  // Leaving the form of a link drops it, by either way out.
  await open("graphite");
  await submit("typo@lumen.invalid");
  await page.getByRole("alert").waitFor();
  await page.getByRole("button", {name: "Zur Anmeldung"}).click();
  await page.getByRole("heading", {name: "Willkommen zurück."}).waitFor();
  await page.getByRole("button", {name: "Zugang wiederherstellen"}).click();
  check(await typedCode.inputValue() === "", "the left link stays in the form");
  await open("graphite");
  await page.getByRole("button", {name: "Ich habe eine Einladung"}).click();
  await page.getByRole("button", {name: "Zugang wiederherstellen"}).click();
  check(await typedCode.inputValue() === "", "the link survives the invitation form");

  // A link opened while signed in shows the form too, and leaving it goes back into the app.
  signedIn = true;
  await open("atelier");
  await shot("link-light");
  await page.getByRole("button", {name: "Zur Anmeldung"}).click();
  await page.locator(".settings-layout, .statusbar").first().waitFor();
  check(await page.getByRole("heading", {name: "Willkommen zurück."}).count() === 0, "a signed-in person lands on the sign-in page");

  // The administration: one sentence first, then the link once.
  admin = true;
  await page.goto(origin + "/?app=settings&section=people&theme=graphite");
  const ask = page.getByRole("button", {name: "Link für neues Passwort · Mia Muster · mia.muster@lumen.invalid"});
  const dialog = page.getByRole("dialog");
  const asked = () => sent.filter(([to]) => to === "/api/people/p/password-link").length;
  await ask.click();
  await dialog.getByText("Wer den Link hat, kommt in dieses Konto. Gib ihn nur der Person selbst.").waitFor();
  await dialog.getByText("der Tresor behält seine eigene Passphrase").waitFor();
  await shot("link-ask");
  await dialog.getByRole("button", {name: "Abbrechen"}).click();
  check(!asked(), "a link is made before she confirms");
  await ask.click();
  await dialog.getByRole("button", {name: "Link erstellen"}).click();
  await dialog.getByText(link).waitFor();
  check(asked() === 1, "not exactly one link");
  await shot("link-made");
  await page.setViewportSize({width: 390, height: 844});
  check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the link widens the narrow page");
  check(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), "the link widens its dialog");
  await shot("link-made-narrow");
  await page.setViewportSize({width: 1440, height: 1000});
  // „Fertig“ stands where „Link erstellen“ stood: the second click of a double click must not take the link away.
  await dialog.getByRole("button", {name: "Fertig"}).dispatchEvent("click", {detail: 2});
  check(await dialog.getByText(link).isVisible(), "a double click closes the dialog and loses the link");
  await dialog.getByRole("button", {name: "Fertig"}).click();
  await ask.click();
  check(await page.getByText(link).count() === 0, "the link appears a second time");
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  await page.getByRole("button", {name: "Änderungsprotokoll"}).click();
  await page.getByText("Link für ein neues Passwort erstellt").waitFor();
  await page.getByText("Erstellt von Ada Admin").waitFor();

  // The person: who made the link and when, in her sign-in protocol and in her notices, in her language.
  admin = false;
  log = [{at, event: "password_link", accepted: true, window: null, by: "Ada Admin"}, {at, event: "recovery_code", accepted: true, window: null}];
  await page.goto(origin + "/?app=settings&section=security&theme=graphite");
  const protocol = panel("Protokoll deiner Anmeldung");
  await protocol.getByText("Link für ein neues Passwort, erstellt von Ada Admin").waitFor();
  await protocol.getByText("Wiederherstellungscode angenommen").waitFor();
  check(await protocol.locator("time").first().getAttribute("datetime") === at, "the protocol does not say when");
  await protocol.scrollIntoViewIfNeeded();
  await shot("protocol-dark");
  await page.goto(origin + "/?app=settings&section=security&theme=atelier");
  await protocol.scrollIntoViewIfNeeded();
  await shot("protocol-light");
  language = "en";
  await page.goto(origin + "/?app=settings&section=security&lang=en");
  await page.getByText("Link for a new password, created by Ada Admin").waitFor();
  await page.goto(origin + "/?app=notifications&lang=en");
  await page.getByRole("heading", {name: "Link for a new password created"}).waitFor();
  await page.getByText("Ada Admin from the server administration created a link").waitFor();
  check(!errors.length, errors.join("\n"));
  return "password change, recovery code, password link of the command and of the administration";
}
