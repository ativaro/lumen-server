// Lumen Infrastructure, block 2a, against synthetic responses: groups in the inventory („Gruppe prüfen“ checks exactly a group),
// the groups on a system's page and in its settings, an action at the system itself (a switch restarting itself), one plan for
// several systems with one yes (the same lines at each, restore point and way back marked) and, afterwards, where it stands at
// each system. All four themes, 1440 and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString(), later = new Date(Date.now() + 900e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const learn = {id: id("8", 1), title: "Kennenlernen", kind: "guide", name: "Kennenlernen", hash: "a".repeat(64), state: "approved", purpose: "Synthetisch.",
    commands: [{kind: "reads", command: "uname -a"}], sources: [], approval_id: id("9", 1), approved: earlier};
  const system = (n, name, kind, groups, more = {}) => ({id: id("1", n), name, kind, location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}, learn], approved: 1, notify: "important", without_asking: [], reader: null, groups, operation: "unknown", actions: [], ...more});
  const systems = [system(1, "web-01", "server", ["Webserver"]), system(2, "web-02", "server", ["Webserver", "Patch Dienstag"]),
    system(3, "sw-01", "switch", ["Netz"], {operation: "running", actions: ["stop", "restart"]}), system(4, "db-01", "server", [])];
  const [web1, web2, sw1] = systems;
  const step = (kind, line, extra = {}) => ({kind, line, hash: "c".repeat(64), guide: "Wartung", state: "waiting", free: false, ...extra});
  const lines = [step("reads", "test -d /srv/www"), step("changes", "cp -a /srv/www /srv/www.punkt", {role: "before"}), step("changes", "apt-get -y install nginx"),
    step("reads", "systemctl is-active nginx"), step("changes", "rm -rf /srv/www && mv /srv/www.punkt /srv/www", {role: "back"})];
  const proposal = (n, on, state, more = {}) => ({id: id("5", n), system_id: on.id, guide: "Wartung", line: "apt-get -y install nginx", reason: "Synthetische Begründung: nginx auf allen Webservern.",
    detail: "", decided_name: "", created: now, expires: later, plan: String(n).padStart(64, "f"), risk: "medium", rollback: "Den Stand vor dem Sicherungspunkt wiederherstellen.",
    sources: [], state, decided: null, finished: null, result: null, action: "", object_id: null, part: null, series: "t:plan-1", queued: false, finding_id: null, unasked: false,
    allowance_id: null, allowable: null, steps: lines.map(row => ({...row})), ...more});
  // The list is newest first, as the server sends it.
  const open = [proposal(2, web2, "pending"), proposal(1, web1, "pending")];
  const ran = [proposal(13, sw1, "expired", {series: "t:plan-0", detail: "Nicht ausgeführt: Ein System davor endete nicht gut.", created: earlier}),
    proposal(12, web2, "failed", {series: "t:plan-0", detail: "Schritt 4 von 5: beendet mit 3 Rückweg: zurückgenommen.", created: earlier, decided_name: "Infra QA", decided: earlier,
      steps: lines.map((row, index) => ({...row, state: ["completed", "completed", "completed", "failed", "completed"][index]}))}),
    proposal(11, web1, "completed", {series: "t:plan-0", detail: "alle 5 Schritte ausgeführt", created: earlier, decided_name: "Infra QA", decided: earlier,
      steps: lines.map((row, index) => ({...row, state: index === 4 ? "skipped" : "completed"}))})];
  const state = {access: "confirm", systems, findings: [], plans: [], log: [], proposals: [...open, ...ran], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [], metrics: [], thresholds: [], rounds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const task = {id: id("7", 1), title: "Infrastruktur", prompt: "", state: "running", result: null, error: null, revision: 1, created: now, kind: "assistant", can_write: true};
  // The check of the group goes on with the check of the next system; the Lumen column follows it.
  const next = {...task, id: id("7", 2), prompt: "Zustandsprüfung nur des Systems „web-02“"};
  const fetched = [];
  const preview = {object_id: null, itself: true, action: "restart", word: "Neu starten", name: "sw-01", kind: "System", system_id: sw1.id, system: "sw-01", guide: "Steuern", approved: earlier,
    line: "reload", check: "show system status", hash: "d".repeat(64), expected: "running", stopped: false,
    steps: [{kind: "changes", line: "reload", guide: "Steuern", role: "action"}, {kind: "reads", line: "show system status", guide: "Steuern", role: "check"}], points: [], can_save: false, before: ""};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input}); else fetched.push(path);
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    if (path === "/infrastructure/tasks" && method === "POST") return send(task);
    if (path === "/tasks/" + task.id) return send(task);
    if (path === "/tasks/" + task.id + "/tools") return send([]);
    if (path === "/tasks/" + next.id) return send(next);
    if (path === "/tasks/" + next.id + "/tools") return send([]);
    if (path === "/infrastructure/actions" && method === "POST") return send(input.line ? {id: id("5", 30)} : preview);
    const general = /^\/infrastructure\/systems\/([^/]+)\/general$/.exec(path);
    if (general) { const row = systems.find(item => item.id === general[1]); row.groups = input.groups; return send({location: input.location, kind: input.kind, groups: input.groups}); }
    const whole = /^\/infrastructure\/proposals\/([^/]+)\/approve-series$/.exec(path);
    if (whole && method === "POST") {
      if (JSON.stringify(input) !== JSON.stringify({plans: Object.fromEntries(open.map(row => [row.id, row.plan]))})) return send({detail: "Der Plan ist nicht mehr der, den du gesehen hast."}, 409);
      open.forEach(row => { row.state = "executing"; });
      return send({plans: open.length, state: "executing"});
    }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view"), dialog = page.locator("dialog.infra-dialog");
  const themes = [["glass", "glas"], ["graphite", "graphit"], ["atelier", "atelier"], ["midnight", "mitternacht"]];
  // Every theme at both widths: nothing runs out sideways, the picture is taken.
  const everyTheme = async (name, inside) => {
    for (const [theme, word] of themes) {
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      for (const width of [1440, 390]) {
        await page.setViewportSize({width, height: width === 390 ? 844 : 900});
        await page.waitForTimeout(150);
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
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  // The inventory: one chip per group, each with its systems; a group shows its systems only.
  const chips = view.locator(".infra-groups");
  await chips.waitFor();
  const chipTexts = (await chips.getByRole("button").allInnerTexts()).map(text => text.replace(/\s+/g, " ").trim());
  assert(JSON.stringify(chipTexts) === JSON.stringify(["Alle Gruppen", "Netz 1", "Patch Dienstag 1", "Webserver 2"]), "One chip per group: " + JSON.stringify(chipTexts));
  await chips.getByRole("button", {name: /^Webserver/}).click();
  const rows = () => view.locator(".infra-table tbody th .infra-name").allInnerTexts();
  assert(JSON.stringify((await rows()).sort()) === JSON.stringify(["web-01", "web-02"]), "The group shows its systems only: " + await rows());
  await everyTheme("gruppe", false);
  const before = calls.length;
  await chips.getByRole("button", {name: "Gruppe prüfen"}).click();
  await page.waitForTimeout(300);
  const asked = calls.slice(before).find(row => row.path === "/infrastructure/tasks");
  assert(asked && asked.input.kind === "check" && asked.input.group === "Webserver" && !asked.input.system_id, "„Gruppe prüfen“ checks the group: " + JSON.stringify(asked));
  // One system after the other: the head says how far it is, and the Lumen column goes on with the next system's check.
  const round = {kind: "check", group: "Webserver", guide: null, scheduled: false, task_id: task.id, at: 1, of: 2, summary: false};
  state.rounds = [round];
  const head = page.locator(".infra-checked");
  await page.waitForFunction(() => document.querySelector(".infra-checked")?.textContent.includes("Prüfung läuft: 1 von 2"));
  await everyTheme("pruefung-laeuft", false);
  assert(await chips.getByRole("button", {name: "Gruppe prüfen"}).isDisabled(), "No second check while one goes on");
  task.state = "completed"; state.rounds = [{...round, task_id: next.id, at: 2}];
  await page.waitForFunction(() => document.querySelector(".infra-checked")?.textContent.includes("Prüfung läuft: 2 von 2"));
  for (let n = 0; n < 40 && !fetched.includes("/tasks/" + next.id); n++) await page.waitForTimeout(100);
  assert(fetched.includes("/tasks/" + next.id), "The Lumen column follows the check to the next system");
  next.state = "completed"; state.rounds = [{...round, task_id: next.id, at: 2, summary: true}];
  await page.waitForFunction(() => document.querySelector(".infra-checked")?.textContent.includes("Prüfung läuft: Zusammenschau"));
  state.rounds = [];
  await page.waitForFunction(() => !document.querySelector(".infra-checked")?.textContent.includes("Prüfung läuft"));
  assert(!(await head.innerText()).includes("…"), "The check has ended");

  // A system's page: its groups lead to the group; a switch that restarts itself, with its check afterwards.
  await chips.getByRole("button", {name: "Alle Gruppen"}).click();
  await view.getByRole("button", {name: "sw-01", exact: true}).click();
  await view.getByRole("heading", {name: "sw-01"}).waitFor();
  assert((await view.locator(".infra-headline").innerText()).includes("Gruppe:\nNetz") || (await view.locator(".infra-headline").innerText()).includes("Gruppe: Netz"), "The page names the group");
  assert((await view.locator(".infra-headline").innerText()).includes("läuft"), "The system itself runs");
  await view.locator(".infra-headline").getByRole("button", {name: "Neu starten"}).click();
  await dialog.getByRole("heading", {name: "Neu starten: sw-01"}).waitFor();
  await dialog.getByText("Das führt Lumen aus").waitFor();
  const said = await dialog.innerText();
  assert(said.includes("das System selbst") && said.includes("reload") && said.includes("show system status"), "The action at the system itself, line by line: " + said);
  const ask = calls.filter(row => row.path === "/infrastructure/actions").at(-1);
  assert(ask.input.system_id === sw1.id && !ask.input.object_id && ask.input.action === "restart", "The system itself is asked by its id: " + JSON.stringify(ask));
  await shot("geraet-neustart");
  await dialog.getByRole("button", {name: "Ausführen"}).click();
  await page.waitForTimeout(300);
  const yes = calls.filter(row => row.path === "/infrastructure/actions").at(-1);
  assert(yes.input.line === "reload" && yes.input.hash === preview.hash && yes.input.system_id === sw1.id, "The click is the yes for exactly these lines: " + JSON.stringify(yes));
  if (await dialog.count()) await page.keyboard.press("Escape");

  // „Gruppen“ in the settings: comma separated, sent with place and kind.
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByRole("button", {name: "Allgemein", exact: true}).click();
  const field = view.getByLabel("Gruppen");
  assert(await field.inputValue() === "Netz", "The groups stand in the field");
  await field.fill("Netz, Kern");
  await view.locator("form.infra-set").getByRole("button", {name: "Speichern"}).click();
  await page.waitForTimeout(300);
  const saved = calls.filter(row => row.path.endsWith("/general")).at(-1);
  assert(JSON.stringify(saved.input.groups) === JSON.stringify(["Netz", "Kern"]), "Groups are saved as a list: " + JSON.stringify(saved));

  // One plan for two systems: the lines once, the systems in their order, one yes naming both plans.
  await page.locator(".infra-tabs button").filter({hasText: /^Heute/}).click();
  await view.locator(".infra-rows").first().locator("li").filter({hasText: "web-01"}).getByRole("button").first().click();
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  const text = await dialog.innerText();
  for (const part of ["Ein Plan für 2 Systeme, eines nach dem anderen", "Zeilen an jedem System, in dieser Reihenfolge", "Sicherungspunkt vorher", "Rückweg, nur wenn ab der Änderung ein Schritt nicht gut ausgeht",
    "Vorprüfung, Sicherungspunkt, Nachprüfung und Rückweg gelten an jedem System für sich", "Lumen führt genau diese 5 Zeilen an jedem der 2 Systeme aus"])
    assert(text.includes(part), "The dialog says: " + part + "\n" + text);
  assert(JSON.stringify(await dialog.locator(".infra-systems li").allInnerTexts()) === JSON.stringify(["web-01", "web-02"]), "The systems in their order");
  assert(JSON.stringify(await dialog.locator(".infra-plan code.infra-cmd").allInnerTexts()) === JSON.stringify(lines.map(row => row.line)), "Every line once, word for word");
  assert(await dialog.getByRole("button", {name: "Nur dieses System"}).count() === 0, "One plan has one yes");
  await everyTheme("plan-mehrere", true);
  const ran0 = calls.length;
  await dialog.getByRole("button", {name: "Ja – Plan an 2 Systemen ausführen"}).click();
  await page.waitForTimeout(300);
  const whole = calls.slice(ran0).find(row => row.path.endsWith("/approve-series"));
  assert(whole && Object.keys(whole.input.plans).length === 2, "One yes for both plans by their hashes: " + JSON.stringify(calls.slice(ran0)));
  if (await dialog.count()) await dialog.getByRole("button", {name: "Schließen"}).click();

  // Afterwards: where the plan stands at each system.
  await page.locator(".infra-tabs button").filter({hasText: /^Verlauf/}).click();
  await view.getByRole("button").filter({hasText: "Schritt 4 von 5"}).first().click();
  await dialog.locator(".infra-stand").waitFor();
  const stand = await dialog.locator(".infra-stand li").allInnerTexts();
  assert(stand.length === 3 && stand[0].includes("web-01") && stand[0].includes("ausgeführt") && stand[1].includes("web-02") && stand[1].includes("fehlgeschlagen")
    && stand[1].includes("zurückgenommen") && stand[2].includes("sw-01") && stand[2].includes("nicht begonnen"), "Where it stands at each system: " + JSON.stringify(stand));
  await everyTheme("stand", true);
  return "gruppen: ok";
};
