// The yes to a plan in the iPhone app (26.12.2026), which shows pages of the server in its web view as presentation=mobile:
// a waiting run in a conversation, in Aufgaben and under her „@Lumen“ in a chat leads by „Plan ansehen“ to the plan without
// loading a new document (the app cancels a page load of Infrastructure), and there she allows or declines it and can switch
// the Not-Aus on. Lifting it stays in the browser: the page says so and asks nothing (the app would answer such a question
// with no). Against synthetic responses, 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), later = new Date(Date.now() + 6 * 86400e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const system = {id: id("1", 1), name: "infra-test", kind: "server", location: "Keller", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + "1".padStart(24, "0"), hostname: "10.0.0.1", port: 22, user: "lumen", fingerprint: "SHA256:Synthetic", public_key: "ssh-ed25519 AAAAC3Synthetic"},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", 100), title: "infra-test", kind: "profile"}], approved: 1, notify: "important", without_asking: [], groups: [], reader: null};
  const proposal = (n, line) => ({id: id("5", n), system_id: system.id, guide: "", line, reason: "Synthetische Begründung.", detail: "", decided_name: "", created: now,
    expires: later, plan: String(n).padStart(64, "f"), risk: "low", rollback: "", sources: [], state: "pending", decided: null, finished: null, result: null, action: "",
    object_id: null, part: null, series: "", queued: false, finding_id: null, unasked: false, allowance_id: null, allowable: null,
    steps: [["changes", line], ["reads", "test -f " + line.slice(6)]].map(([kind, line]) => ({kind, line, hash: "", guide: "", state: "waiting", free: true, source: null}))});
  const first = proposal(1, "touch /tmp/lumen-eins"), second = proposal(2, "touch /tmp/lumen-zwei"), third = proposal(3, "touch /tmp/lumen-drei");
  const state = {access: "confirm", systems: [system], findings: [], log: [], proposals: [first, second, third], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: false, admin: false, ranges: [], checked: null, last_run: null,
    metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const run = (n, plan) => ({id: id("4", n), conversation_id: id("4", n), title: "Wartung " + n, kind: "assistant", can_write: true, state: "waiting_approval",
    result: "", prompt: "Lege die Datei an.", created: now, revision: 1, attachments: [], infrastructure_plans: [plan.id]});
  const talk = run(1, first), task = run(2, second), asked = run(3, third), calls = [], documents = [];
  // Her „@Lumen“ in a chat: the box under her message holds the card of its run.
  const me = "30000000-0000-4000-8000-000000000001", names = {[me]: "Infra QA"};
  const say = {id: id("7", 1), seq: 1, sender: me, text: "@Lumen lege die Datei an.", note: null, about: null, created: now};
  const room = {id: id("6", 1), kind: "group", name: "Keller", icon: "house", muted: false, unread: 0, members: [{id: me, since: 0, read: 1, delivered: 1}], last: say};
  const boxed = {task: asked.id, key: "k1", message: say.id, created: now, state: "waiting_approval", question: null, result: null, steps: 0, waiting: 0, woken: false, about: null, cards: []};
  await page.unrouteAll({behavior: "wait"});
  await page.addInitScript(() => localStorage.setItem("lumen-language", "de"));
  await page.route("**/api/**", route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const decided = /^\/infrastructure\/proposals\/([^/]+)\/(approve|decline)$/.exec(path);
    if (decided && method === "POST") {
      const row = state.proposals.find(item => item.id === decided[1]), input = request.postDataJSON();
      calls.push({path, input});
      row.state = decided[2] === "approve" ? "executing" : "declined";
      return send({id: row.id, state: row.state});
    }
    if (method !== "GET") {
      calls.push({path, input: request.postDataJSON()});
      if (path === "/infrastructure/stop") { state.stopped = request.postDataJSON().stopped; return send({stopped: state.stopped}); }
      return path.endsWith("/read") ? send({id: room.id}) : send({detail: "No other fixture data"}, 403);
    }
    let json = {items: [], sources: [], changes: []};
    if (["/documents", "/files", "/services", "/acts", "/vault/assistant/requests", "/vault/assistant/catalogue", "/translate/pdf", "/devices"].includes(path)
        || ["/tools", "/history", "/proposals", "/tool-approvals", "/events"].some(end => path.endsWith(end))) json = [];
    if (path === "/chats") json = {chats: [room], names};
    if (path === "/chats/" + room.id) json = {...room, admin: false, messages: [say], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [boxed]};
    if (path === "/meetings") json = {on: false, meetings: []};
    if (path === "/me") json = {user: {id: me, name: "Infra QA", admin: false, csrf: "synthetic",
      device_kind: "mobile", capabilities: ["chat", "tasks", "services"]}, can_create: true};
    if (path === "/health") json = {worker: true};
    if (path === "/notifications") json = {items: [], next: null, unread: 0};
    if (path === "/infrastructure") json = state;
    if (path === "/tasks") json = [talk, task];
    if (path === "/conversations") json = {items: [talk], next: null};
    for (const row of [talk, task, asked]) if (path === "/tasks/" + row.id) json = row;
    if (path.endsWith("/events/stream")) return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    return send(json);
  });
  page.on("request", request => { if (request.isNavigationRequest() && request.frame() === page.mainFrame()) documents.push(request.url()); });
  await page.setViewportSize({width: 390, height: 844});
  const dialog = page.locator("dialog.infra-dialog");

  for (const [app, at_, plan, button, end] of [["conversations", "&task=" + talk.id, first, "Plan erlauben", "approve"], ["tasks", "&task=" + task.id, second, "Ablehnen", "decline"],
    ["chat", "&chat=" + room.id, third, "Plan erlauben", "approve"]]) {
    await page.goto(origin + "/?app=" + app + at_ + "&presentation=mobile");
    const link = page.getByRole("link", {name: "Plan ansehen", exact: true});
    await link.waitFor();
    assert(await page.getByText("Diesen Schritt erlaubst du in Lumen im Browser.").count() === 0, "The plan is not sent to the browser");
    documents.length = 0;
    await link.tap();
    await dialog.getByRole("heading", {name: "Plan ausführen?"}).waitFor();
    const at = new URL(page.url()).searchParams;
    assert(at.get("app") === "infrastructure" && at.get("presentation") === "mobile" && !at.has("plan"), app + ": not the plan's page: " + page.url());
    assert(documents.length === 0, app + ": a new document was loaded, which the app cancels: " + documents.join());
    assert((await dialog.innerText()).includes(plan.line), app + ": not this plan");
    const yes = dialog.getByRole("button", {name: button, exact: true});
    assert(await yes.evaluate(node => { const box = node.getBoundingClientRect(); return box.left >= 0 && box.right <= window.innerWidth && box.bottom <= window.innerHeight; }),
      app + ": the button is not on the screen");
    await shot("plan-handy-" + app);
    const before = calls.length;
    await yes.tap();
    await page.waitForFunction(() => document.querySelector("dialog.infra-dialog h2")?.textContent !== "Plan ausführen?");
    const made = calls.slice(before);
    assert(made.length === 1 && made[0].path === "/infrastructure/proposals/" + plan.id + "/" + end
      && (end === "decline" || made[0].input.plan === plan.plan), app + ": sent " + JSON.stringify(made));
    await dialog.getByRole("button", {name: "Schließen"}).click();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), app + ": sideways scrolling");
  }
  assert(first.state === "executing" && second.state === "declined" && third.state === "executing", "All decided");
  // The Not-Aus goes on with one tap: no question of the browser stands in between, which the app would answer with no.
  const before = calls.length;
  await page.getByRole("button", {name: "Not-Aus", exact: true}).tap();
  await page.waitForTimeout(500);
  const stop = calls.slice(before);
  assert(stop.length === 1 && stop[0].path === "/infrastructure/stop" && stop[0].input.stopped === true, "Not-Aus: " + JSON.stringify(stop));
  // It is on now. Lifting it is for the browser: a sentence, no button whose question nobody would see.
  await page.getByText("Not-Aus ist an: Nichts Änderndes wird ausgeführt.").waitFor();
  assert(await page.getByRole("button", {name: "Not-Aus aufheben", exact: true}).count() === 0, "The phone offers to lift the Not-Aus");
  await page.getByText("Aufheben geht nur im Browser.", {exact: true}).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "Not-Aus: sideways scrolling");
  await shot("notaus-handy");
  return {passed: true, mocked: true, width: 390, documents: 0};
}
