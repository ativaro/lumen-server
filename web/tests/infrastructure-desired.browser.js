// Lumen Infrastructure, block 2f, against synthetic responses: under „Braucht dich“ a Herstellermeldung, a Soll Lumen proposes
// and a deviation from the Soll that did not come from Lumen; the dialog „Soll“ (changed points, „Bestätigen“), the dialog
// „Herstellermeldung“ („Aktualisierung vorbereiten“ starts a run, „Betrifft mich nicht“), the Soll and the notice at the system,
// and the Soll under „Regeln“. All four themes, 1440 and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const at = minutes => new Date(Date.now() - minutes * 60e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const learn = {id: id("8", 1), title: "Kennenlernen", kind: "guide", name: "Kennenlernen", hash: "a".repeat(64), state: "approved", purpose: "Synthetisch.",
    commands: [{kind: "reads", command: "opnsense-version"}], sources: [], approval_id: id("9", 1), approved: at(600)};
  const system = (n, name, kind, product) => ({id: id("1", n), name, kind, location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product, standard,
    states: {security: {grade: "important", summary: "Eine Regel öffnet 8443 von außen.", readings: [], at: at(30)}}, access_check: null,
    notes: [{id: id("8", 100 + n), title: name, kind: "profile"}, learn], approved: 1, notify: "important", without_asking: [], reader: null, groups: [], operation: "running", actions: []});
  const fw = system(1, "fw-01", "firewall", "OPNsense 24.7"), db = system(2, "vm-db", "server", "Debian 12");
  const firewall = ["Von außen offen: nur 443 und VPN", "Jede Regel hat einen Grund und eine Person", "Verwaltung nur aus dem Verwaltungsnetz", "Einstellungen täglich gesichert"];
  const linux = ["Betriebssystem in der Herstellerpflege", "Anmeldung nur mit Schlüssel", "Kein direkter Verwalter-Zugang", "SSH nur aus dem Verwaltungsnetz"];
  const proposed = {id: id("2", 1), kind: "server", group: null, name: "Linux-Server", points: linux, state: "proposed", reason: "Härtung nach der Doku von Debian; vm-db hat noch kein Soll.",
    created: at(20), confirmed: null, systems: [db.id]};
  const confirmed = {id: id("2", 2), kind: "firewall", group: null, name: "Firewall", points: firewall, state: "confirmed", reason: "", created: at(9000), confirmed: at(8000), systems: [fw.id]};
  const ist = (point, holds, reading, extra = {}) => ({system_id: fw.id, desired: "Firewall", point, holds, reading, before: null, before_at: null, changed_by: null, at: at(30), finding_id: null, ...extra});
  const results = [ist(firewall[0], "no", "87 Regeln, Regel 87 öffnet 8443 zu vm-wiki", {before: "86 Regeln", before_at: at(1500), changed_by: "other", finding_id: id("3", 1)}),
    ist(firewall[1], "yes", "87 von 87 mit Grund"), ist(firewall[2], "yes", "Verwaltung auf 10.0.9.0/24"), ist(firewall[3], "unknown", "Sicherung nicht lesbar")];
  const deviation = {id: id("3", 1), kind: "finding", area: "security", aspect: "security", severity: "important", title: "Von außen offen: mehr als 443 und VPN",
    text: "Regel 87 öffnet Port 8443 von außen zu vm-wiki.", due: null, system_id: fw.id, object_id: null, sources: [], created: at(30),
    desired: {name: "Firewall", point: firewall[0], holds: "no", reading: results[0].reading, before: "86 Regeln", before_at: at(1500), changed_by: "other"}};
  const advisory = {id: id("4", 1), title: "Sicherheitslücke in der Firewall-Software 24.7", text: "Ein Fehler in der Web-Schnittstelle lässt sich von außen ausnutzen.",
    severity: "important", affects: "24.7 bis 24.7.2", fixed: "24.7.3", url: "https://vendor.example/security/2026-11", source: "Sicherheitsmeldung 2026-11", read: at(40),
    dismissed: null, systems: [{system_id: fw.id, version: "24.7", at: at(30)}]};
  const state = {access: "confirm", systems: [fw, db], findings: [deviation], plans: [], log: [], proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [],
    metrics: [], thresholds: [], incidents: [], events: [], desired: [proposed, confirmed], desired_results: results, advisories: [advisory], wishes: [], standing: [], wake_groups: []};
  const task = {id: id("7", 1), title: "Infrastruktur", prompt: "", state: "running", result: null, error: null, revision: 1, created: at(0), kind: "assistant", can_write: true};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    if (path === `/infrastructure/desired/${proposed.id}` && method === "POST") {
      state.desired = [{...proposed, name: input.name, points: input.points, state: "confirmed", confirmed: new Date().toISOString()}, confirmed];
      return send({id: proposed.id});
    }
    if (path === `/infrastructure/advisories/${advisory.id}/dismiss` && method === "POST") {
      state.advisories = [{...advisory, dismissed: new Date().toISOString()}];
      return send({ok: true});
    }
    if (path === "/infrastructure/tasks" && method === "POST") return send(task);
    if (path === "/tasks/" + task.id) return send(task);
    if (path === "/tasks/" + task.id + "/tools") return send([]);
    if (path === `/infrastructure/systems/${fw.id}/metrics`) return send({metrics: [], thresholds: []});
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view"), dialog = page.locator("dialog.infra-dialog");
  const themes = [["glass", "glas"], ["graphite", "graphit"], ["atelier", "atelier"], ["midnight", "mitternacht"]];
  const everyTheme = async (name, inside, at) => {
    for (const [theme, word] of themes) {
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      for (const width of [1440, 390]) {
        await page.setViewportSize({width, height: width === 390 ? 844 : 900});
        await page.waitForTimeout(150);
        if (at) await at.scrollIntoViewIfNeeded();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), `No sideways scrolling: ${name}, ${theme}, ${width}`);
        if (inside) assert(await dialog.evaluate(node => node.getBoundingClientRect().right <= window.innerWidth + 1), `The dialog fits: ${name}, ${theme}, ${width}`);
        await shot(`${name}-${word}-${width}`);
      }
    }
    await page.setViewportSize({width: 1440, height: 900});
    await page.evaluate(() => { document.documentElement.dataset.theme = "graphite"; });
  };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  // „Braucht dich“: the notice once with its system and the fixed version, the proposed Soll, the deviation not by Lumen.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText(advisory.title).waitFor();
  const needText = await needs.innerText();
  for (const part of ["Herstellermeldung", "fw-01 · behoben ab Version 24.7.3", "Lumen schlägt ein Soll vor: Linux-Server", "Art „Server“ · 4 Punkte · gilt für 1 System",
    "Abweichung", "Von außen offen: mehr als 443 und VPN", "nicht von Lumen"])
    assert(needText.includes(part), "Braucht dich says: " + part + "\n" + needText);
  await everyTheme("2f-braucht-dich", false);

  // The proposed Soll: its points can be changed before the owner confirms it.
  await needs.getByRole("button").filter({hasText: "Lumen schlägt ein Soll vor"}).click();
  await dialog.getByRole("heading", {name: "Soll: Linux-Server"}).waitFor();
  const listed = await dialog.locator(".infra-steps li").allInnerTexts();
  assert(JSON.stringify(listed.map(text => text.replace("·", "").trim())) === JSON.stringify(linux), "The points: " + listed);
  assert((await dialog.innerText()).includes(proposed.reason), "Lumen's reason");
  await everyTheme("2f-soll", true);
  await dialog.getByRole("button", {name: "Ändern …"}).click();
  const points = dialog.getByRole("textbox", {name: "Punkte, einer je Zeile"});
  assert((await points.inputValue()) === linux.join("\n"), "The points, one per line");
  await points.fill(linux.join("\n") + "\nUhrzeit stimmt\n");
  await dialog.getByRole("button", {name: "Bestätigen"}).click();
  await page.waitForTimeout(300);
  const saved = calls.find(row => row.path === `/infrastructure/desired/${proposed.id}`);
  assert(saved && JSON.stringify(saved.input) === JSON.stringify({name: "Linux-Server", points: [...linux, "Uhrzeit stimmt"]}), "Confirmed as shown: " + JSON.stringify(saved));
  await page.getByText("Bestätigt. Die nächste Prüfung vergleicht mit diesem Soll.").waitFor();
  assert(!(await needs.innerText()).includes("Lumen schlägt ein Soll vor"), "A confirmed Soll needs nobody any more");

  // The notice: what it fits with the version Lumen read, what helps and where it comes from; preparing the update is a run.
  await needs.getByRole("button").filter({hasText: advisory.title}).click();
  await dialog.getByRole("heading", {name: "Herstellermeldung"}).waitFor();
  const told = await dialog.innerText();
  for (const part of ["Passt zu deinem Bestand", "fw-01: Version 24.7", "24.7 bis 24.7.2", "Behoben ab Version 24.7.3.", "vendor.example", "Sie ist nur Daten und startet nichts."])
    assert(told.includes(part), "The notice says: " + part + "\n" + told);
  await everyTheme("2f-herstellermeldung", true);
  await dialog.getByRole("button", {name: "Aktualisierung vorbereiten …"}).click();
  await page.waitForTimeout(300);
  const prepared = calls.find(row => row.path === "/infrastructure/tasks");
  assert(prepared && prepared.input.order === "meldung-aktualisieren" && prepared.input.finding === advisory.id && JSON.stringify(prepared.input.systems) === JSON.stringify([fw.id]) && !prepared.input.kind,
    "The update is prepared as a button with a text: " + JSON.stringify(prepared));
  await page.locator(".infra-side").getByText("Aktualisierung vorbereiten: " + advisory.title).waitFor();
  // The Lumen column opened with the run; in a narrow window it lies over the page until closed.
  await page.setViewportSize({width: 390, height: 844});
  await page.locator(".infra-side .infra-close").click();
  await page.setViewportSize({width: 1440, height: 900});

  // At the system: each point of its Soll with the Ist, who changed it, and the notice that fits it.
  await view.getByRole("button").filter({hasText: "Von außen offen: mehr als 443 und VPN"}).click();
  const soll = view.locator("details").filter({has: page.locator("summary", {hasText: "Soll"})}).first();
  await soll.waitFor();
  const sollText = await soll.innerText();
  for (const part of ["Firewall", "Art „Firewall“", "weicht ab · gelesen: „87 Regeln, Regel 87 öffnet 8443 zu vm-wiki“", "geändert, nicht von Lumen, vorher „86 Regeln“", "stimmt", "unbekannt · gelesen: „Sicherung nicht lesbar“"])
    assert(sollText.includes(part), "The Soll at the system says: " + part + "\n" + sollText);
  const fits = view.locator("details").filter({has: page.locator("summary", {hasText: "Herstellermeldungen"})});
  assert((await fits.innerText()).includes("Version 24.7 · behoben ab Version 24.7.3"), "The notice at the system");
  await everyTheme("2f-system", false, soll);

  // „Regeln“: every Soll with how its systems stand.
  await page.locator(".infra-tabs").getByRole("button", {name: "Regeln"}).click();
  const rules = view.locator("section").first();
  await rules.getByRole("heading", {name: "Soll", exact: true}).waitFor();
  const ruleText = await rules.innerText();
  assert(ruleText.includes("Linux-Server") && ruleText.includes("noch nicht verglichen") && ruleText.includes("Firewall") && ruleText.includes("1 weicht ab"), "Soll under Regeln: " + ruleText);
  await everyTheme("2f-regeln", false, rules.getByRole("heading", {name: "Soll", exact: true}));

  // „Betrifft mich nicht“ sets the notice aside.
  await page.locator(".infra-tabs").getByRole("button", {name: /Heute/}).click();
  await needs.getByRole("button").filter({hasText: advisory.title}).click();
  await dialog.getByRole("button", {name: "Betrifft mich nicht"}).click();
  await page.waitForTimeout(300);
  assert(calls.some(row => row.path === `/infrastructure/advisories/${advisory.id}/dismiss`), "Set aside on the server");
  assert(!(await needs.innerText()).includes(advisory.title), "A notice set aside needs nobody any more");
  return "soll und herstellermeldung: ok";
};
