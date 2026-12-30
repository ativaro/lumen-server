// A service that wants a sign-in first (OAuth 2.0 client credentials), against synthetic responses: the fields in
// Settings → Dienstzugänge and in „System hinzufügen“ of Infrastruktur, the approval of the sign-in's address where it is
// missing, what a change keeps, and a sign-in that fails. Light, dark, wide, narrow.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const until = async (test, message) => { for (let n = 0; n < 50; n++) { if (await test()) return; await page.waitForTimeout(100); } throw Error(message); };
  // Each picture light and wide, then dark and narrow.
  const shot = async (name, at) => {
    for (const [theme, width, height, suffix] of [["atelier", 1440, 900, "hell"], ["midnight", 390, 844, "schmal-dunkel"]]) {
      await page.setViewportSize({width, height});
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      if (at) await at.scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling: " + name);
      if (screenshot) { await page.waitForTimeout(300); await screenshot(`anmeldung-${name}-${suffix}`); }
    }
    await page.setViewportSize({width: 1440, height: 900});
    await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  };
  const now = new Date().toISOString();
  const id = n => `60000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const login = "https://anmeldung.example", tokenUrl = login + "/oauth2/token";
  const REFUSED = "Die Anmeldung wurde abgelehnt. Prüfe Anwendungs-ID, Geheimnis und Umfang.";
  const entry = (n, title, sent) => ({id: id(n), title, origin: "https://dienst.example", revision: 3, revoked: false, always_on: true, unlocked: true,
    operations: [{id: "status", title: "Status", method: "GET", path: "/api/status"}], sent: {header: "Authorization", prefix: "Token", text: false, ...sent}});
  const entries = [entry(1, "Geräteverzeichnis", {auth: "client_credentials", token_url: tokenUrl, scope: "geraete.lesen"}), entry(2, "Lesekonto", {auth: "bearer"})];
  let targets = ["https://dienst.example", "https://anders.example"];
  const calls = [], systems = [], log = [], tasks = new Map();
  const state = {access: "read_only", systems, findings: [], plans: [], log, proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: [{kind: "reads", command: "uname -a"}]}, can_add_ssh: true, admin: true, ranges: [],
    checked: null, last_run: null, metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: true, csrf: "synthetic"}, can_create: true});
    if (path === "/services/origins") {
      if (method === "POST") targets.push(input.origin);
      return send(method === "POST" ? {ok: true} : targets.map(value => ({origin: value, host_managed: false})));
    }
    if (path === "/services" && method === "POST") return send({...(entries.find(row => row.id === input.id) ?? {id: input.id}), revision: (input.revision ?? 0) + 1});
    if (path === "/services") return send(entries);
    if (path === "/services/calls" || path === "/services/mcp") return send([]);
    if (path === "/infrastructure") return send(state);
    if (path === "/infrastructure/probe") return send({host: "verzeichnis.intern.example", user: null, name: "verzeichnis",
      ways: [{way: "api", port: 443, origin: "https://verzeichnis.intern.example", approved: true, state: "open", detail: "nginx", certificate: null}]});
    if (path === "/infrastructure/systems" && method === "POST") {
      systems.push({id: id(30), name: input.name, kind: input.kind, location: "", connection_id: null, tools_seen: null, reading: 0, changing: 0, access: "read_only", ssh: null,
        via: "api", locked: false, level: "read", collection: "Infrastruktur", old: false, source: false, pin: null, product: "",
        standard: {stability: "", performance: "", security: ""}, states: {}, access_check: null, notes: [], approved: 0, notify: "important", without_asking: [], groups: [], reader: null,
        service_id: input.service_id, service: {id: input.service_id, title: input.name, origin: "https://verzeichnis.intern.example", usable: true}});
      return send({id: id(30)});
    }
    if ((path === "/infrastructure/tasks" || path === "/tasks") && method === "POST") {
      const task = {id: id(700 + tasks.size), title: "Infrastruktur", prompt: "Lerne das System kennen.", state: "completed", result: "Fertig.", error: null, revision: 1, created: now, kind: "assistant", can_write: true};
      tasks.set(task.id, task);
      return send(task);
    }
    const task = /^\/tasks\/([^/]+)(\/tools)?$/.exec(path);
    if (task && tasks.has(task[1])) return send(task[2] ? [] : tasks.get(task[1]));
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const posted = () => calls.filter(call => call.path === "/services").map(call => call.input);
  const approvals = () => calls.filter(call => call.path === "/services/origins").map(call => call.input.origin);

  // Settings → Dienstzugänge: a new access with a sign-in.
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=settings&section=connections");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  const form = page.locator("form.service-form");
  const field = name => form.getByLabel(name, {exact: true});
  const way = () => form.getByRole("combobox", {name: "Anmeldung", exact: true});
  const save = () => form.getByRole("button", {name: /^(Verschlüsselt speichern und freigeben|Prüfen und speichern)$/});
  const allow = form.getByRole("button", {name: "Adressen erlauben"});
  const required = name => field(name).evaluate(input => input.required);
  await page.getByRole("button", {name: "Dienst verbinden"}).click();
  await field("Name").fill("Fuhrpark");
  await form.getByRole("combobox", {name: "Dienstziel"}).selectOption("https://dienst.example");
  await way().selectOption("client_credentials");
  await field("Anwendungs-ID").fill("app-4711");
  await field("Geheimnis").fill("synthetic-secret-1");
  await field("Umfang (falls der Dienst einen verlangt)").fill("geraete.lesen");
  // Typed as copied from somewhere: the server compares the address as it is written, so it goes in its usual form.
  await field("Adresse der Anmeldung").fill("https://Anmeldung.Example:443/oauth2/token");
  await field("Titel").fill("Status");
  await field("API-Pfad").fill("/api/status");
  await allow.waitFor();
  assert((await form.innerText()).includes(login) && await save().isDisabled(), "An address that is not allowed is named, and nothing is sent to be refused");
  const look = button => button.evaluate(node => getComputedStyle(node).backgroundColor);
  assert(await look(allow) === await page.evaluate(() => { const probe = document.createElement("span"); probe.style.color = "var(--accent)";
    document.querySelector("form.service-form").append(probe); const colour = getComputedStyle(probe).color; probe.remove(); return colour; }), "The button that allows the address is the main one");
  await shot("dienstzugang-freigeben", allow);
  await allow.click();
  await allow.waitFor({state: "detached"});
  assert(approvals().join() === login && await field("Geheimnis").inputValue() === "synthetic-secret-1", "Allowed in place; what was typed stays");
  await shot("dienstzugang-neu", field("Adresse der Anmeldung"));
  await save().click();
  await form.waitFor({state: "detached"});
  const made = posted().at(-1);
  assert(made.auth === "client_credentials" && made.token_id === "app-4711" && made.token_secret === "synthetic-secret-1" && made.token_url === tokenUrl && made.scope === "geraete.lesen",
    "The sign-in is saved: " + JSON.stringify({...made, token_secret: "…"}));

  // Changing it: as before, the secret alone is entered anew.
  const change = async title => {
    const card = page.locator("details.service-entry").filter({hasText: title});
    if (!await card.evaluate(node => node.open)) await card.locator("summary").click();
    await card.getByRole("button", {name: "Zugang ändern"}).click();
    await form.getByRole("heading", {name: "Dienstzugang ändern: " + title}).waitFor();
  };
  await change("Geräteverzeichnis");
  // The chosen entry: `innerText` of the list is empty in some browsers.
  assert(await way().evaluate(list => list.selectedOptions[0].textContent) === "Wie bisher (Anwendungs-ID + Geheimnis)" && (await form.innerText()).includes("Leer behält das bisherige Geheimnis.")
    && await field("Adresse der Anmeldung").count() === 0 && await field("Anwendungs-ID").count() === 0 && await allow.count() === 0, "As before: " + await form.innerText());
  await field("Geheimnis").fill("synthetic-secret-2");
  await save().click();
  await form.waitFor({state: "detached"});
  const kept = posted().at(-1);
  assert(kept.auth === "" && kept.token_secret === "synthetic-secret-2" && !("token_url" in kept) && !("scope" in kept), "As before names no sign-in: " + JSON.stringify(Object.keys(kept)));
  // Chosen again, the fields show what is stored; another sign-in wants the ID and the secret anew.
  await change("Geräteverzeichnis");
  await way().selectOption("client_credentials");
  assert(await field("Adresse der Anmeldung").inputValue() === tokenUrl && await field("Umfang (falls der Dienst einen verlangt)").inputValue() === "geraete.lesen"
    && !await required("Anwendungs-ID") && !await required("Geheimnis"), "The same sign-in keeps ID and secret");
  await field("Adresse der Anmeldung").fill("https://neu.example/token");
  assert(await required("Anwendungs-ID") && await required("Geheimnis") && await save().isDisabled() && !(await form.innerText()).includes("Leer behält"), "Another sign-in does not get them");
  await field("Adresse der Anmeldung").fill(tokenUrl);
  // Another address of the service: what stays with the old one is entered anew, so its fields are there.
  await way().selectOption("");
  await form.getByRole("combobox", {name: "Dienstziel"}).selectOption("https://anders.example");
  await field("Anwendungs-ID").waitFor();
  assert(await way().inputValue() === "client_credentials" && await required("Anwendungs-ID") && await required("Geheimnis"), "Moved, ID and secret are entered anew");
  await form.getByRole("button", {name: "Abbrechen"}).click();
  // Another kind for this access: the token is entered, and nothing about a sign-in goes along.
  await change("Geräteverzeichnis");
  await way().selectOption("bearer");
  assert(await required("Token / Secret"), "A fixed token is entered when the sign-in goes");
  await form.getByRole("button", {name: "Abbrechen"}).click();
  // The approval was withdrawn: said where the access is changed, also „as before“.
  targets = targets.filter(value => value !== login);
  await page.goto(origin + "/?app=settings&section=connections");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  await change("Geräteverzeichnis");
  await allow.waitFor();
  await allow.click();
  await allow.waitFor({state: "detached"});
  await form.getByRole("button", {name: "Abbrechen"}).click();
  await change("Lesekonto");
  // Also a fixed token is entered anew at another address; the server takes the stored one nowhere else.
  await form.getByRole("combobox", {name: "Dienstziel"}).selectOption("https://anders.example");
  assert(await required("Token / Secret") && !(await form.innerText()).includes("Leer behält den bisherigen Token"), "Moved, the token is entered anew");
  await form.getByRole("combobox", {name: "Dienstziel"}).selectOption("https://dienst.example");
  await save().click();
  await form.waitFor({state: "detached"});
  assert(!("token_url" in posted().at(-1)) && !("scope" in posted().at(-1)), "A bearer token names no sign-in");

  // Infrastruktur, „System hinzufügen“: the same sign-in for a web interface.
  targets = targets.filter(value => value !== login);
  calls.length = 0;
  await page.goto(origin + "/?app=infrastructure");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  await page.getByRole("button", {name: "System hinzufügen"}).first().click();
  const sheet = page.locator("dialog.infra-dialog");
  const inside = name => sheet.getByLabel(name, {exact: true});
  await inside("Adresse").fill("verzeichnis.intern.example");
  await sheet.getByRole("button", {name: "Nachsehen"}).click();
  await sheet.getByRole("button", {name: "Weiter"}).click();
  await sheet.getByRole("heading", {name: "Zugang"}).waitFor();
  const connect = sheet.getByRole("button", {name: "Verbinden und kennenlernen"});
  await sheet.getByLabel("So wird der Token gesendet").selectOption("client_credentials");
  assert(await sheet.getByLabel("Zugangstoken einfügen").count() === 0 && await sheet.locator("input[type=password]").count() === 1, "A sign-in takes no token, only the secret");
  await inside("Anwendungs-ID").fill("app-0815");
  await inside("Geheimnis").fill("synthetic-secret-3");
  await inside("Adresse der Anmeldung").fill(tokenUrl);
  const approve = sheet.getByRole("button", {name: "Adressen erlauben"});
  await approve.waitFor();
  assert((await sheet.innerText()).includes(login) && await connect.isDisabled(), "The address of the sign-in is allowed before the system is added");
  await shot("system-freigeben", approve);
  await approve.click();
  await approve.waitFor({state: "detached"});
  assert(approvals().join() === login, "Allowed where it was missing: " + approvals().join());
  // What Lumen is asked about a system's token names this way too.
  await sheet.locator("summary").filter({hasText: "Wie nimmt dieses System einen Token?"}).click();
  await sheet.getByRole("button", {name: "Lumen fragen"}).click();
  await until(() => calls.some(call => call.path === "/tasks" && call.input.prompt.includes("„Anwendungs-ID + Geheimnis“")), "Lumen is told that the dialog can sign in");
  await sheet.locator("summary").filter({hasText: "Wie nimmt dieses System einen Token?"}).click();
  await shot("system-zugang", inside("Anwendungs-ID"));
  // The sign-in refuses the secret: the last step says so and takes it again, instead of asking for the product.
  log.push({id: id(500), at: now, name: "lumen_infrastructure_run", label: "Lesenden Befehl oder Aufruf am System ausführen", state: "failed", refused: false, tool: null, connection_id: null,
    system_id: id(30), command: "GET /", error: REFUSED, http: null});
  await connect.click();
  await sheet.getByRole("button", {name: "Korrigiert – erneut verbinden"}).waitFor();
  const access = posted().at(-1);
  assert(Object.keys(access).sort().join() === ["always_on", "auth", "id", "operations", "origin", "scope", "title", "token_id", "token_secret", "token_url"].join()
    && access.auth === "client_credentials" && access.token_id === "app-0815" && access.token_secret === "synthetic-secret-3" && access.token_url === tokenUrl && access.scope === "",
    "The access signs in: " + JSON.stringify(Object.keys(access)));
  const told = await sheet.innerText();
  assert(told.includes(REFUSED) && !told.includes("(HTTP") && !told.includes("Produkt nennen")
    && await inside("Anwendungs-ID").inputValue() === "app-0815" && await inside("Adresse der Anmeldung").inputValue() === tokenUrl && await inside("Geheimnis").inputValue() === ""
    && await sheet.getByRole("button", {name: "Korrigiert – erneut verbinden"}).isDisabled(), "A sign-in that fails is said, and corrected here: " + told);
  assert(told.includes("Bitte das Geheimnis neu eingeben."), "Why the button is still locked is said: " + told);
  await shot("system-abgelehnt", inside("Geheimnis"));
  await inside("Geheimnis").fill("synthetic-secret-4");
  assert(!(await sheet.innerText()).includes("Bitte das Geheimnis neu eingeben."), "Entered, the hint goes");
  await sheet.getByRole("button", {name: "Korrigiert – erneut verbinden"}).click();
  await until(() => posted().length === 2, "The corrected access is saved");
  const again = posted().at(-1);
  assert(again.id === access.id && again.revision === 1 && again.token_secret === "synthetic-secret-4" && again.token_url === tokenUrl, "The same access takes the new secret");
  await until(() => calls.filter(call => call.path === "/infrastructure/tasks").length === 2, "Lumen looks at the system again");
  await sheet.getByRole("button", {name: "Schließen"}).click();
  await sheet.waitFor({state: "detached"});
  // The settings of the system say the same sentence.
  const view = page.locator(".infra-view");
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByRole("heading", {name: "Zugang"}).waitFor();
  const settings = await view.locator(".infra-pane").innerText();
  assert(settings.includes(REFUSED) && !settings.includes("(HTTP"), "The settings name the failed sign-in: " + settings);
  await shot("system-einstellungen", view.getByRole("heading", {name: "Zugang"}));
  return "anmeldung: ok";
}
