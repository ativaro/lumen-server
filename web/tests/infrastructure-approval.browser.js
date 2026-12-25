// Lumen Infrastructure, tasks that wait for the owner's approval, against synthetic responses: „Braucht dich“ names each
// waiting task with its systems, the system page says it at the top, one click opens it, and approving a reading task
// starts the check of that system by itself (an ordinary run of the app). Light, dark and narrow.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const guide = (n, name, state, purpose, commands) => ({id: id("8", n), title: name, kind: "guide", name, hash: String(n).padStart(64, "a"), state, purpose,
    commands: commands.map(([kind, command, action]) => ({kind, command, ...(action ? {action, part: "VM"} : {})})), sources: ["https://hersteller.example/doku (gelesen 25.11.2026)"],
    ...(state === "approved" ? {approval_id: id("9", n), approved: earlier} : {})});
  const system = (n, name, notes) => ({id: id("1", n), name, kind: "server", location: "Keller", connection_id: null, tools_seen: null, reading: 0, changing: 0, access: "read_only",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "read", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}, ...notes], approved: 1, notify: "important", without_asking: [], groups: []});
  // One note „Zustand prüfen“ for two systems: approving it for one leaves the other waiting.
  const learn = guide(1, "Kennenlernen", "approved", "Erkennt Produkt und Version.", [["reads", "uname -a"]]);
  const check = n => guide(2, "Zustand prüfen", "draft", "Liest Auslastung, Dienste und Pakete.", [["reads", "uptime"], ["reads", "apt list --installed"]]);
  const steer = guide(3, "Steuern", "draft", "Startet und stoppt Dienste.", [["changes", "svc start <name>", "start"], ["reads", "svc status <name>", "read"]]);
  const a = system(1, "infra-test", [learn, check(1), steer]), b = system(2, "infra-zwei", [learn, check(2)]);
  const systems = [a, b];
  const state = {access: "read_only", systems, findings: [], plans: [], log: [], proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], checked: null, last_run: null, metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const task = {id: id("7", 1), title: "Infrastruktur", prompt: "", state: "running", result: null, error: null, revision: 1, created: now, kind: "assistant", can_write: true};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    if (path === "/infrastructure/guides" && method === "POST") {
      const on = systems.find(row => row.id === input.system_id), note = on.notes.find(row => row.id === input.note_id);
      if (note.hash !== input.hash) return send({detail: "Die Notiz wurde inzwischen geändert."}, 409);
      Object.assign(note, {state: "approved", approval_id: id("9", 50), approved: now});
      return send({id: id("9", 50), approved: true});
    }
    if (path === "/infrastructure/tasks" && method === "POST") return send(task);
    if (path === "/tasks/" + task.id) return send(task);
    if (path === "/tasks/" + task.id + "/tools") return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view");

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  // „Braucht dich“: each waiting task by its name, with the systems it waits on, beside what else needs the owner.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("Aufgabe „Zustand prüfen“ wartet auf deine Freigabe.").waitFor();
  const rows = await needs.locator("li").allInnerTexts();
  assert(rows.length === 2 && rows[0].includes("Steuern") && rows[0].includes("infra-test") && rows[1].includes("Zustand prüfen") && rows[1].includes("infra-test, infra-zwei"),
    "One row per waiting task with its systems: " + rows.join(" | "));
  assert((await page.locator(".infra-tabs").innerText()).includes("Heute\n2") || (await page.locator(".infra-tabs").innerText()).match(/Heute\s*2/), "The count in the tab: " + await page.locator(".infra-tabs").innerText());
  await shot("braucht-dich-hell");
  await page.evaluate(() => { document.documentElement.dataset.theme = "graphite"; });
  await shot("braucht-dich-dunkel");

  // A task on one system opens right there, for that system.
  await needs.locator("li").filter({hasText: "Steuern"}).getByRole("button").click();
  const dialog = page.locator("dialog.infra-dialog");
  await dialog.getByRole("heading", {name: "Aufgabe: Steuern"}).waitFor();
  assert((await dialog.innerText()).includes("Abschnitt für infra-test"), "The dialog is for that system: " + await dialog.innerText());
  await dialog.getByRole("button", {name: "Schließen"}).click();

  // The system page says at the top what waits, with one click to each.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "infra-test", exact: true}).click();
  await view.getByRole("heading", {name: "infra-test"}).waitFor();
  const band = view.getByRole("group", {name: "Wartet auf deine Freigabe"});
  const said = await band.innerText();
  assert(said.includes("2 Aufgaben warten auf deine Freigabe.") && said.includes("Gibst du sie frei, prüft Lumen das System von selbst."), "The band: " + said);
  assert(await band.getByRole("button").allInnerTexts().then(names => names.join() === "„Zustand prüfen“ ansehen,„Steuern“ ansehen"), "One button per waiting task");
  // Above the three states, as in the draft's order of what needs the owner.
  assert(await page.evaluate(() => { const band = document.querySelector(".infra-page .infra-notice"), states = document.querySelector(".infra-states");
    return !!band && !!states && !!(band.compareDocumentPosition(states) & Node.DOCUMENT_POSITION_FOLLOWING); }), "The band stands above the three states");
  await shot("system-dunkel");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  await shot("system-hell");
  // Narrow: the band wraps, nothing runs out sideways.
  await page.setViewportSize({width: 390, height: 844});
  await band.scrollIntoViewIfNeeded();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling when narrow");
  assert(await page.locator(".infra-tabs").evaluate(bar => bar.scrollWidth <= bar.clientWidth), "All five views fit the phone's width");
  await shot("system-schmal");
  await page.setViewportSize({width: 1440, height: 900});

  // Approving the reading task: the approval, then the check of exactly this system, shown in the Lumen column.
  await band.getByRole("button", {name: "„Zustand prüfen“ ansehen"}).click();
  await dialog.getByRole("heading", {name: "Aufgabe: Zustand prüfen"}).waitFor();
  assert((await dialog.innerText()).includes("Abschnitt für infra-test"), "The dialog is for the system of the page");
  const before = calls.length;
  await dialog.getByRole("button", {name: "Aufgabe freigeben"}).click();
  await page.locator(".infra-side").getByText("Zustandsprüfung: infra-test").waitFor();
  const made = calls.slice(before);
  assert(made.length === 2 && made[0].path === "/infrastructure/guides" && made[0].input.system_id === a.id && made[1].path === "/infrastructure/tasks"
    && made[1].input.order === "system-pruefen" && made[1].input.systems.join() === a.id && !made[1].input.prompt, "Approval, then the check of this system: " + JSON.stringify(made));
  assert(b.notes.find(row => row.name === "Zustand prüfen").state === "draft", "The other system still waits for its own approval");
  assert(await dialog.isVisible().then(open => !open), "The dialog closes when Lumen goes on");
  // The band now names only what still waits; „Steuern“ changes something, so approving it starts no check.
  await band.getByText("1 Aufgabe wartet auf deine Freigabe.").waitFor();
  assert((await band.innerText()).includes("Sie gilt erst, wenn du sie freigibst."), "No promise of a check for a task without reading lines of its own: " + await band.innerText());

  return "approval: ok";
};
