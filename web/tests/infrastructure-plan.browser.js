// Lumen Infrastructure, a plan of Lumen before the one yes, against synthetic responses: every line word for word in
// the order it runs, „liest nur“, „laut Lumen nur lesend“ or „ändert“ (changing lines stand out), where each comes from (an approved task, or
// none with its source), risk, way back and sources; the yes names exactly the plan shown (its hash), „Ablehnen“ sends
// nothing else; a plan that ran and passed its check can be kept as a task. A system whose only access is its
// Lesezugang names no task that waits. Atelier and Graphit, wide and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString(), later = new Date(Date.now() + 900e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const guide = (n, name, state, commands) => ({id: id("8", n), title: name, kind: "guide", name, hash: String(n).padStart(64, "a"), state, purpose: "Synthetisch.",
    commands: commands.map(([kind, command]) => ({kind, command})), sources: [], ...(state === "approved" ? {approval_id: id("9", n), approved: earlier} : {})});
  const system = (n, name, notes, more = {}) => ({id: id("1", n), name, kind: "server", location: "Keller", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}, ...notes], approved: 1, notify: "important", without_asking: [], groups: [], reader: null, ...more});
  const learn = guide(1, "Kennenlernen", "approved", [["reads", "uname -a"]]);
  // A system whose only access is its Lesezugang: its changing draft can never run, so nothing names it as waiting.
  const reader = system(2, "infra-lesen", [learn, guide(3, "Wartung", "draft", [["reads", "uname -s"], ["changes", "touch /srv/marke"]])],
    {level: "read", access: "read_only", reader: {way: "ssh", own: true, user: "lesen", uid: 1001, groups: ["lesen"]}});
  const test = system(1, "infra-test", [learn]);
  const page1 = {title: "Dienste verwalten – Herstellerdoku", url: "https://hersteller.example/doku/dienste", read: earlier};
  const step = (kind, line, extra = {}) => ({kind, line, hash: "", guide: "", state: "waiting", free: true, source: page1.url, ...extra});
  const long = "printf '%s\\n' 'server_tokens off;' 'client_max_body_size 64m;' > /etc/nginx/conf.d/lumen-test.conf && nginx -t && systemctl reload nginx";
  const steps = [step("reads", "systemctl is-active nginx"), step("reads", "uname -a", {free: false, guide: "Kennenlernen", hash: learn.hash, source: null}),
    step("changes", long), step("reads", "test -f /etc/nginx/conf.d/lumen-test.conf")];
  const proposal = (n, state, more = {}) => ({id: id("5", n), system_id: test.id, guide: "", line: long, reason: "Synthetische Begründung: Die Testdatei zeigt, dass ein Plan ohne Aufgabe läuft.",
    detail: "", decided_name: "", created: now, expires: later, plan: String(n).padStart(64, "f"), risk: "low", rollback: "rm /etc/nginx/conf.d/lumen-test.conf && systemctl reload nginx",
    sources: [page1], state, decided: null, finished: null, result: null, action: "", object_id: null, part: null, series: "", queued: false, finding_id: null, unasked: false,
    allowance_id: null, allowable: null, steps: steps.map(row => ({...row})), ...more});
  // The first one has waited three days: its row and its dialog say when Lumen made it.
  const open = proposal(1, "pending", {created: new Date(Date.now() - 3 * 86400e3).toISOString()}), other = proposal(2, "pending", {line: "touch /tmp/lumen-zwei", sources: [],
    steps: [step("changes", "touch /tmp/lumen-zwei.alt", {source: null, role: "before"}), step("changes", "touch /tmp/lumen-zwei", {source: null}), step("reads", "test -f /tmp/lumen-zwei", {source: null})]});
  const ran = proposal(3, "completed", {decided_name: "Infra QA", decided: earlier, finished: earlier, detail: "alle 4 Schritte ausgeführt", result: {ended: 0, output: "", truncated: false, logged: true},
    steps: steps.map(row => ({...row, state: "completed"}))});
  // A run over two systems: the one yes releases every line of both plans, so both stand in full before it.
  const zwei = system(3, "infra-drei", [learn]);
  const runA = proposal(4, "pending", {series: "t:lauf", line: "touch /tmp/lauf-a", steps: [step("changes", "touch /tmp/lauf-a"), step("reads", "test -f /tmp/lauf-a")]});
  const runB = proposal(5, "pending", {series: "t:lauf", system_id: zwei.id, line: "touch /tmp/lauf-b", steps: [step("reads", "id -un"), step("changes", "touch /tmp/lauf-b"), step("reads", "test -f /tmp/lauf-b")]});
  const state = {access: "confirm", systems: [test, reader, zwei], findings: [], plans: [], log: [], proposals: [runB, runA, open, other, ran], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [], metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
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
    const whole = /^\/infrastructure\/proposals\/([^/]+)\/approve-series$/.exec(path);
    if (whole && method === "POST") {
      const taken = state.proposals.filter(row => row.series === "t:lauf" && row.state === "pending");
      if (JSON.stringify(input) !== JSON.stringify({plans: Object.fromEntries(taken.map(row => [row.id, row.plan]))})) return send({detail: "Der Plan ist nicht mehr der, den du gesehen hast."}, 409);
      taken.forEach(row => { row.state = "executing"; });
      return send({plans: taken.length, state: "executing"});
    }
    const decided = /^\/infrastructure\/proposals\/([^/]+)\/(approve|decline)$/.exec(path);
    if (decided && method === "POST") {
      const row = state.proposals.find(item => item.id === decided[1]);
      if (decided[2] === "approve" && input?.plan !== row.plan) return send({detail: "Der Plan ist nicht mehr der, den du gesehen hast."}, 409);
      row.state = decided[2] === "approve" ? "executing" : "declined";
      return send({id: row.id, state: row.state});
    }
    if (path === "/infrastructure/tasks" && method === "POST") return send(task);
    if (path === "/tasks/" + task.id) return send(task);
    if (path === "/tasks/" + task.id + "/tools") return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view"), dialog = page.locator("dialog.infra-dialog");

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure&plan=" + ran.id);
  await page.getByText("Dieser Plan ist nicht mehr offen.").waitFor();
  assert(await dialog.count() === 0, "A closed plan is not a pending decision");
  await page.goto(origin + "/?app=infrastructure&plan=" + open.id);
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  assert((await dialog.innerText()).includes(long) && !new URL(page.url()).searchParams.has("plan"), "Only the linked pending plan opens");
  assert(!calls.some(c => /\/approve/.test(c.path)), "A link never approves a plan");
  await page.goto(origin + "/?app=infrastructure");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  // „Braucht dich“: the two plans, named as Lumen's, and no task of the system that can only be read.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("infra-test: Plan von Lumen").first().waitFor();
  const rows = await needs.locator("li").allInnerTexts();
  assert(rows.length === 4 && rows.every(row => row.includes("Plan von Lumen")) && !rows.join().includes("Wartung"), "Only the plans need the owner: " + rows.join(" | "));

  for (const [line, age] of [[long, "vor 3 Tagen"], ["touch /tmp/lumen-zwei", "heute"]]) {
    const row = await needs.locator("li").filter({hasText: line}).first().innerText();
    assert(/Vorschlag von Lumen \d{1,2}\.\d{1,2}\./.test(row) && row.includes(age), "The row says when it was proposed: " + row);
  }

  // The dialog: every line word for word, in order, with its kind and where it comes from.
  await needs.locator("li").filter({hasText: long}).getByRole("button").click();
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  const lines = dialog.locator(".infra-plan > li");
  assert(await lines.count() === 4, "Four lines");
  assert(JSON.stringify(await lines.locator("code.infra-cmd").allInnerTexts()) === JSON.stringify(steps.map(row => row.line)), "Each line word for word, in order");
  assert(JSON.stringify(await lines.locator(".infra-kind").allInnerTexts()) === JSON.stringify(["laut Lumen nur lesend", "liest nur", "ändert", "laut Lumen nur lesend"]), "Kind of each line: by its task, or by Lumen's word");
  assert(await lines.nth(2).evaluate(node => node.classList.contains("changes") && getComputedStyle(node).borderLeftStyle === "solid"), "The changing line stands out");
  const text = await dialog.innerText();
  for (const part of ["infra-test · Plan von Lumen · 3 Zeilen aus keiner freigegebenen Aufgabe", "Risiko gering", "aus keiner freigegebenen Aufgabe · Quelle: Dienste verwalten – Herstellerdoku (hersteller.example)",
    "aus der freigegebenen Aufgabe „Kennenlernen“", "Rückweg", open.rollback, "Quellen: Dienste verwalten – Herstellerdoku", "Begründung von Lumen", "Du erlaubst jede gezeigte Zeile, lesend oder ändernd: Lumen führt genau diese 4 Zeilen aus, in dieser Reihenfolge."])
    assert(text.includes(part), "The dialog says: " + part + "\n" + text);
  assert(await dialog.getByRole("link", {name: page1.title}).first().getAttribute("href") === page1.url, "The source opens the vendor's page");
  assert(/Vorschlag von Lumen [^\n]*· vor 3 Tagen/.test(text) && /Der Vorschlag verfällt am \d{1,2}\.\d{1,2}\./.test(text), "Age, date and until when: " + text);
  await shot("plan-hell");
  await page.evaluate(() => { document.documentElement.dataset.theme = "graphite"; });
  await shot("plan-dunkel");
  // Narrow: every line wraps inside the dialog, nothing runs out sideways, the yes is reachable.
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(200);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling when narrow");
  assert(await dialog.evaluate(node => [...node.querySelectorAll(".infra-plan code")].every(code => code.scrollWidth <= code.clientWidth + 1
    && code.getBoundingClientRect().right <= node.getBoundingClientRect().right)), "Every line is readable within the dialog");
  const yes = dialog.getByRole("button", {name: "Plan erlauben"});
  assert(await yes.evaluate(node => { const box = node.getBoundingClientRect(); return box.right <= window.innerWidth && box.bottom <= window.innerHeight; }), "The yes is on screen");
  await shot("plan-schmal-dunkel");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  await shot("plan-schmal-hell");
  await page.setViewportSize({width: 1440, height: 900});

  // The yes names exactly this plan, by its hash, and nothing else is sent.
  const before = calls.length;
  await yes.click();
  await page.waitForFunction(() => !document.querySelector("dialog.infra-dialog .infra-plan") || document.querySelector("dialog.infra-dialog h2")?.textContent !== "Plan ausführen?");
  const made = calls.slice(before);
  assert(made.length === 1 && made[0].path === "/infrastructure/proposals/" + open.id + "/approve" && JSON.stringify(made[0].input) === JSON.stringify({plan: open.plan}),
    "One yes for this plan's hash: " + JSON.stringify(made));
  await dialog.getByRole("button", {name: "Schließen"}).click();

  // „Ablehnen“ declines and changes nothing else.
  await needs.locator("li").filter({hasText: "touch /tmp/lumen-zwei"}).getByRole("button").click();
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  // A plan that rests on no page Lumen read says so on every line of its own (09.12.2026); the yes stays what it was.
  const unsourced = await dialog.locator(".infra-plan > li").locator(".infra-free").allInnerTexts();
  assert(unsourced.length === 2 && unsourced.every(text => text === "aus keiner freigegebenen Aufgabe · ohne Quelle"), "Each own line says „ohne Quelle“: " + JSON.stringify(unsourced));
  assert(await dialog.locator(".infra-plan a").count() === 0 && !(await dialog.innerText()).includes("Quellen:"), "No page is named where none was read");
  // The restore point is a line of Lumen's own too: it says so as well.
  const point = await dialog.locator(".infra-plan > li").first().locator("small").innerText();
  assert(point === "Sicherungspunkt vorher · ohne Quelle", "The restore point stands „ohne Quelle“: " + point);
  await shot("ohne-quelle");
  const declined = calls.length;
  await dialog.getByRole("button", {name: "Ablehnen"}).click();
  await page.waitForFunction(() => document.querySelector("dialog.infra-dialog h2")?.textContent === "Änderung");
  assert(calls.length === declined + 1 && calls.at(-1).path.endsWith("/decline"), "Only the decline: " + JSON.stringify(calls.slice(declined)));
  await dialog.getByRole("button", {name: "Schließen"}).click();

  // A run: every plan of it with all its lines, before „Alle 2 nacheinander erlauben“, which names both plans by their hashes.
  await needs.locator("li").filter({hasText: "touch /tmp/lauf-a"}).getByRole("button").click();
  await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
  const shownRun = await dialog.locator(".infra-series code.infra-cmd").allInnerTexts();
  assert(JSON.stringify(shownRun) === JSON.stringify([...runA.steps, ...runB.steps].map(row => row.line)), "Every line of every plan of the run: " + JSON.stringify(shownRun));
  assert((await dialog.innerText()).includes("Lumen führt genau diese 5 Zeilen aus"), "The yes says how many lines it releases");
  await shot("lauf");
  const ran0 = calls.length;
  await dialog.getByRole("button", {name: "Alle 2 nacheinander erlauben"}).click();
  await page.waitForFunction(() => document.querySelector("dialog.infra-dialog h2")?.textContent === "Änderung");
  assert(calls.length === ran0 + 1 && calls.at(-1).path.endsWith("/approve-series") && Object.keys(calls.at(-1).input.plans).length === 2, "One yes for exactly the two plans shown: " + JSON.stringify(calls.slice(ran0)));
  await dialog.getByRole("button", {name: "Schließen"}).click();

  // A plan that ran with the yes and passed its check: kept as a task, Lumen drafts it, the owner approves it as any other.
  await page.locator(".infra-tabs button").filter({hasText: /^Verlauf/}).click();
  await view.getByRole("button").filter({hasText: "alle 4 Schritte ausgeführt"}).click();
  await dialog.getByRole("heading", {name: "Änderung"}).waitFor();
  await dialog.getByRole("button", {name: "Als Aufgabe übernehmen …"}).click();
  await dialog.getByLabel("Name der Aufgabe").fill("Testdatei");
  await shot("uebernehmen");
  const asked = calls.length;
  await dialog.getByRole("button", {name: "Entwerfen lassen"}).click();
  await page.locator(".infra-side").getByText("Entwirf eine Aufgabe: Testdatei").waitFor();
  const draft = calls.slice(asked)[0];
  assert(draft.path === "/infrastructure/tasks" && draft.input.kind === "draft" && draft.input.proposal === ran.id && draft.input.prompt === "Testdatei"
    && JSON.stringify(draft.input.systems) === JSON.stringify([test.id]), "A draft from exactly this plan: " + JSON.stringify(draft));

  // The system that can only be read: no band of waiting tasks.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "infra-lesen", exact: true}).click();
  await view.getByRole("heading", {name: "infra-lesen"}).waitFor();
  assert(await view.getByRole("group", {name: "Wartet auf deine Freigabe"}).count() === 0, "No band on a system whose only access reads");
  return "plan: ok";
};
