// Lumen Infrastructure, a plan of Lumen whose changing call carries a JSON body Lumen wrote, before the one yes, against
// synthetic responses: the body stands word for word in its line, the line wraps inside the dialog without sideways
// scrolling, the yes names exactly this plan's hash (another body is another plan). All four themes, wide and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString(), later = new Date(Date.now() + 900e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const system = {id: id("1", 1), name: "dns-test", kind: "service", location: "Keller", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: null, service_id: id("2", 1), via: "api", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard,
    states: {}, access_check: null, notes: [{id: id("8", 100), title: "dns-test", kind: "profile"}], approved: 0, notify: "important", without_asking: [], groups: [], reader: null};
  const doc = {title: "Records API – Herstellerdoku", url: "https://hersteller.example/doku/records", read: earlier};
  const records = n => JSON.stringify({records: Array.from({length: 14}, (_, i) => ({name: `host-${String(i + 1).padStart(2, "0")}`, type: "A", ttl: n, content: `192.0.2.${i + 10}`,
    comment: "Synthetischer Eintrag für den Test des Rumpfs"}))});
  const body = records(300), call = `PUT /api/v1/zones/lab.example/records ${body}`;
  const step = (kind, line) => ({kind, line, hash: "", guide: "", state: "waiting", free: true, source: doc.url});
  const steps = [step("reads", "GET /api/v1/zones/lab.example"), step("changes", call), step("reads", "GET /api/v1/zones/lab.example/records")];
  const proposal = (n, line, plan) => ({id: id("5", n), system_id: system.id, guide: "", line, reason: "Synthetische Begründung: Die Testzone bekommt 14 Einträge.",
    detail: "", decided_name: "", created: now, expires: later, plan, risk: "medium", rollback: "PUT /api/v1/zones/lab.example/records mit dem gelesenen Stand",
    sources: [doc], state: "pending", decided: null, finished: null, result: null, action: "", object_id: null, part: null, series: "", queued: false, finding_id: null,
    unasked: false, allowance_id: null, allowable: null, steps: [steps[0], step("changes", line), steps[2]]});
  const open = proposal(1, call, "a".repeat(64)), other = proposal(2, `PUT /api/v1/zones/lab.example/records ${records(60)}`, "b".repeat(64));
  const state = {access: "confirm", systems: [system], findings: [], plans: [], log: [], proposals: [open, other], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [], metrics: [], thresholds: [], rounds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    const decided = /^\/infrastructure\/proposals\/([^/]+)\/(approve|decline)$/.exec(path);
    if (decided && method === "POST") {
      const row = state.proposals.find(item => item.id === decided[1]);
      if (decided[2] === "approve" && input?.plan !== row.plan) return send({detail: "Der Plan ist nicht mehr der, den du gesehen hast."}, 409);
      row.state = decided[2] === "approve" ? "executing" : "declined";
      return send({id: row.id, state: row.state});
    }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view"), dialog = page.locator("dialog.infra-dialog");

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("dns-test: Plan von Lumen").first().waitFor();
  await needs.locator("li").filter({hasText: "dns-test"}).first().getByRole("button").click();
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  // Which of the two plans is open: the one whose body has ttl 300 must be the one the yes names.
  const shownLines = await dialog.locator(".infra-plan code.infra-cmd").allInnerTexts();
  const shown = shownLines[1] === call ? open : other;
  assert(JSON.stringify(shownLines) === JSON.stringify(shown.steps.map(row => row.line)), "Every line word for word, the body included: " + JSON.stringify(shownLines));
  assert(JSON.stringify(await dialog.locator(".infra-plan .infra-kind").allInnerTexts()) === JSON.stringify(["laut Lumen nur lesend", "ändert", "laut Lumen nur lesend"]), "Kind of each line");
  const text = await dialog.innerText();
  for (const part of ["Plan von Lumen, aus keiner freigegebenen Aufgabe", "aus keiner freigegebenen Aufgabe · Quelle: Records API – Herstellerdoku (hersteller.example)", "Rückweg",
    "Dein Ja gibt jede gezeigte Zeile frei, lesend oder ändernd: Lumen führt genau diese 3 Zeilen aus, in dieser Reihenfolge."])
    assert(text.includes(part), "The dialog says: " + part + "\n" + text);
  for (const [theme, word] of [["glass", "glas"], ["graphite", "graphit"], ["atelier", "atelier"], ["midnight", "mitternacht"]]) {
    await page.evaluate(name => { document.documentElement.dataset.theme = name; }, theme);
    await page.setViewportSize({width: 1440, height: 900});
    await shot(`rumpf-${word}-1440`);
    await page.setViewportSize({width: 390, height: 844});
    await page.waitForTimeout(200);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), `No sideways scrolling at 390 px (${theme})`);
    assert(await dialog.evaluate(node => [...node.querySelectorAll(".infra-plan code")].every(code => code.scrollWidth <= code.clientWidth + 1
      && code.getBoundingClientRect().right <= node.getBoundingClientRect().right + 1)), `The line with its body wraps inside the dialog (${theme})`);
    const colour = await dialog.locator(".infra-plan code.infra-cmd").nth(1).evaluate(node => [getComputedStyle(node).color, getComputedStyle(node).backgroundColor]);
    assert(colour[0] !== colour[1], `The body is readable in ${theme}: ${colour}`);
    await shot(`rumpf-${word}-390`);
  }
  await page.setViewportSize({width: 1440, height: 900});
  // The yes names exactly this plan, by its hash; nothing else is sent.
  const before = calls.length;
  await dialog.getByRole("button", {name: "Ja – Plan ausführen"}).click();
  await page.waitForFunction(() => document.querySelector("dialog.infra-dialog h2")?.textContent !== "Plan ausführen?");
  const made = calls.slice(before);
  assert(made.length === 1 && made[0].path === `/infrastructure/proposals/${shown.id}/approve` && JSON.stringify(made[0].input) === JSON.stringify({plan: shown.plan}),
    "One yes for this plan's hash: " + JSON.stringify(made));
  return `rumpf: ok (${body.length} Byte Rumpf, Plan ${shown.id.slice(-1)})`;
};
