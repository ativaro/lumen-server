// Lumen Infrastructure, block 2b, against synthetic responses: Messwerte on a system's page (latest value, the course of the
// last week as a line with its Schwelle dashed, the Schwelle of the group), a breach and a proposed Schwelle under „Braucht dich“,
// taking over Lumen's proposal and setting a Schwelle for the system with its Dringlichkeit, and the end of a certificate read
// as a Messwert under „Steht an“ (block 2d). All four themes, 1440 and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3 * 3600e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const learn = {id: id("8", 1), title: "Kennenlernen", kind: "guide", name: "Kennenlernen", hash: "a".repeat(64), state: "approved", purpose: "Synthetisch.",
    commands: [{kind: "reads", command: "uname -a"}], sources: [], approval_id: id("9", 1), approved: earlier};
  const system = (n, name, groups) => ({id: id("1", n), name, kind: "server", location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "Debian 13", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}, learn], approved: 1, notify: "important", without_asking: [], reader: null, groups, operation: "running", actions: []});
  const systems = [system(1, "web-01", ["Webserver"]), system(2, "web-02", ["Webserver"])];
  const [web1] = systems;
  const group = {id: id("6", 1), above: true, value: 90, urgency: "important", group: "Webserver"};
  const metric = (n, name, unit, last, more = {}) => ({id: id("4", n), system_id: web1.id, name, unit, command: "df --output=pcent /", every: 5, pick: {read: "number"},
    last: {at: now, value: last}, breach: null, threshold: null, proposed: null, hours: null, ...more});
  const metrics = [
    metric(1, "Platte belegt", "%", 93, {threshold: group, breach: {since: earlier, value: 93, threshold: 90, above: true, urgency: "important", task: id("7", 2)}}),
    metric(2, "Dienst nginx", "", 1, {command: "systemctl is-active nginx"}),
    metric(3, "Zertifikat", "Tage", 12.5, {command: "openssl x509 -enddate -noout -in /etc/ssl/web.pem", every: 60, pick: {after: "notAfter=", read: "until"},
      proposed: {id: id("6", 2), above: false, value: 14, urgency: "urgent", group: null, reason: "Läuft in 12 Tagen ab; die Erneuerung braucht laut Hersteller einen Arbeitstag."}}),
    // Back within its Schwelle, still settling: it does not say „über der Schwelle“ any more.
    metric(4, "Kontingent belegt", "%", 20, {command: "cat /srv/daten/belegt.txt", threshold: {...group, id: id("6", 3), value: 30, group: null},
      breach: {since: earlier, value: 20, threshold: 30, above: true, urgency: "important", task: id("7", 3), under: now}})];
  const hour = 3600;
  const start = Math.floor(Date.now() / 1000 / hour) * hour - 167 * hour;
  const course = {[id("4", 1)]: Array.from({length: 168}, (_, i) => [start + i * hour, 70 + i * 0.13 + (i % 5) * 0.3, 69 + i * 0.13, 71 + i * 0.13]),
    [id("4", 2)]: Array.from({length: 168}, (_, i) => [start + i * hour, 1, 1, 1]),
    [id("4", 3)]: Array.from({length: 7}, (_, i) => [start + i * 24 * hour, 19.5 - i, 19.5 - i, 19.5 - i]),
    [id("4", 4)]: Array.from({length: 24}, (_, i) => [start + 144 * hour + i * hour, i < 20 ? 40 : 20, i < 20 ? 40 : 20, i < 20 ? 40 : 20])};
  const thresholds = [{...group, system_id: null, metric: "Platte belegt", state: "set", reason: ""}, {...metrics[2].proposed, system_id: web1.id, metric: "Zertifikat", state: "proposed"}];
  const state = {access: "confirm", systems, findings: [], plans: [], log: [], proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [],
    metrics, thresholds, rounds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    const history = /^\/infrastructure\/systems\/([^/]+)\/metrics$/.exec(path);
    if (history) return send({metrics: metrics.filter(row => row.system_id === history[1]).map(row => ({...row, hours: course[row.id]})), thresholds});
    if (path === "/infrastructure/thresholds" && method === "POST") return send({id: id("6", 9)});
    if (path.startsWith("/infrastructure/thresholds/") && method === "DELETE") return send({ok: true});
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
  // „Braucht dich“: the breach with its Dringlichkeit, and the Schwelle Lumen proposed.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("Platte belegt über der Schwelle").waitFor();
  const needText = await needs.innerText();
  assert(needText.includes("Wichtig") && needText.includes("web-01") && needText.includes("93 %"), "The breach names system, value and Dringlichkeit: " + needText);
  assert(needText.includes("Lumen schlägt eine Schwelle vor: Zertifikat unter 14 Tage · Dringend"), "The proposed Schwelle stands there: " + needText);
  assert(needText.includes("Kontingent belegt wieder innerhalb der Schwelle") && !needText.includes("Kontingent belegt über der Schwelle"), "A settling breach is back within: " + needText);
  await everyTheme("braucht-dich", false);
  // „Steht an“: a Messwert that reads a date ends on its day, as the Morgenüberblick says it.
  const coming = view.locator(".infra-rows").nth(1);
  const comingText = await coming.innerText();
  assert(comingText.includes("Zertifikat") && comingText.includes("Messwert") && /in 1[23] Tagen/.test(comingText) && !comingText.includes("Platte belegt"), "The certificate comes up: " + comingText);
  await everyTheme("steht-an", false, coming);

  // The system's page: each Messwert with its value, its course and what holds for it.
  await needs.getByRole("button").filter({hasText: "Platte belegt über der Schwelle"}).click();
  const section = view.locator("section").filter({has: page.getByRole("heading", {name: "Messwerte", exact: true})});
  await section.waitFor();
  await section.locator("svg.infra-spark polyline").first().waitFor();
  const items = section.locator(".infra-metrics > li");
  assert(await items.count() === 4, "Four Messwerte");
  const first = await items.nth(0).innerText();
  for (const part of ["Platte belegt", "93 %", "über der Schwelle seit", "7 Tage:", "Schwelle: über 90 % · Wichtig · Gruppe „Webserver“ · Nur melden"])
    assert(first.includes(part), "The Messwert says: " + part + "\n" + first);
  assert(await items.nth(0).locator("svg.infra-spark line.limit").count() === 1, "The Schwelle is drawn into the course");
  assert(await items.nth(1).locator("svg.infra-spark line.limit").count() === 0 && (await items.nth(1).innerText()).includes("Keine Schwelle"), "Without a Schwelle no line");
  assert((await items.nth(0).locator("svg.infra-spark").getAttribute("aria-label")).startsWith("Verlauf Platte belegt"), "The course has a name for screen readers");
  const third = await items.nth(2).innerText();
  assert(third.includes("Lumen schlägt vor: unter 14 Tage · Dringend.") && third.includes("Erneuerung"), "Lumen's proposal with its reason: " + third);
  const fourth = await items.nth(3).innerText();
  assert(fourth.includes("wieder innerhalb der Schwelle seit") && !fourth.includes("über der Schwelle seit"), "Settling: back within, not beyond: " + fourth);
  await everyTheme("messwerte", false, section);

  // Taking over Lumen's proposal sets exactly it, for the system it was proposed for.
  await items.nth(2).getByRole("button", {name: "Übernehmen"}).click();
  await page.waitForTimeout(300);
  const taken = calls.filter(row => row.path === "/infrastructure/thresholds").at(-1);
  assert(JSON.stringify(taken.input) === JSON.stringify({system_id: web1.id, metric: "Zertifikat", above: false, value: 14, urgency: "urgent", incident: true}), "Taken over as proposed: " + JSON.stringify(taken));

  // Setting a Schwelle: from which value, how urgent, for this system or its group.
  await items.nth(0).getByRole("button", {name: "Schwelle ändern …"}).click();
  await dialog.getByRole("heading", {name: "Schwelle: Platte belegt · web-01"}).waitFor();
  const field = dialog.getByLabel("Schwelle", {exact: true});
  assert(await field.inputValue() === "90", "The Schwelle that holds stands in the field");
  assert(await dialog.getByRole("radio", {name: /Gruppe „Webserver“/}).isChecked(), "It holds for the group");
  assert((await dialog.innerText()).includes("Deine Ruhezeit gilt weiter."), "Dringend says that the quiet time holds");
  await everyTheme("schwelle", true);
  await field.fill("85,5");
  await dialog.getByRole("radio", {name: /Dringend/}).check();
  await dialog.getByRole("radio", {name: /Nur web-01/}).check();
  await dialog.getByRole("button", {name: "Speichern"}).click();
  await page.waitForTimeout(300);
  const set = calls.filter(row => row.path === "/infrastructure/thresholds").at(-1);
  assert(JSON.stringify(set.input) === JSON.stringify({system_id: web1.id, metric: "Platte belegt", above: true, value: 85.5, urgency: "urgent", incident: false}), "Set for the system: " + JSON.stringify(set));
  return "messwerte: ok";
};
