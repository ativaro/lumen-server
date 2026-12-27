// Lumen Infrastructure, block 2e, against synthetic responses: a Dauerfreigabe at a task (given in its dialog after reading the
// content, with window, number, systems and how long), the task that never gets one, the list under „Regeln“, a resting one under
// „Braucht dich“ taken up again, taking one back, a run alone in the Verlauf, and „Weckt dich“ at a system and at a group.
// All four themes, 1440 and 390 px. Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const at = minutes => new Date(Date.now() - minutes * 60e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const updates = [{kind: "reads", command: "systemctl is-system-running"}, {kind: "changes", command: "qm snapshot 101 vor-update"},
    {kind: "changes", command: "apt-get -y upgrade"}, {kind: "reads", command: "systemctl is-active postgresql"}, {kind: "changes", command: "qm rollback 101 vor-update"}];
  const task = (system, n, name, commands, extra = {}) => ({id: id("8", n), title: name, kind: "guide", name, hash: String(n % 10).repeat(64), state: "approved",
    purpose: "Synthetisch.", commands, sources: [], approval_id: id("9", n), approved: at(600), ...extra});
  const system = (n, name, groups, notes) => ({id: id("1", n), name, kind: "server", location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 2, changing: 3, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "Debian 13", standard, states: {}, access_check: null,
    notes: [{id: id("8", 100 + n), title: name, kind: "profile"}, ...notes], approved: notes.length, notify: "important", wake: false, without_asking: [], reader: null, groups,
    operation: "running", actions: []});
  const db = system(1, "vm-db", ["Datenbanken"], [task(1, 11, "Sicherheitsupdates einspielen", updates),
    task(1, 13, "Passwort zurücksetzen", [{kind: "reads", command: "getent passwd anna"}, {kind: "changes", command: "chpasswd"}],
      {barred: "Leitplanke Infrastruktur: Per Dauerfreigabe geht bei Konten nur Anlegen, Sperren und eine feste Gruppe, nie im Störfall. Passwörter, zweiter Faktor, Schlüssel, Rechte und Löschen gehen nie."})]);
  const mail = system(2, "vm-mail", ["Mail"], [task(2, 12, "Sicherheitsupdates einspielen", updates, {id: id("8", 11)}),
    task(2, 14, "Dienst neu starten", [{kind: "reads", command: "systemctl is-active postfix"}, {kind: "changes", command: "postsuper -h ALL"},
      {kind: "changes", command: "systemctl restart postfix"}, {kind: "reads", command: "systemctl is-active postfix"}, {kind: "changes", command: "postsuper -H ALL"}])]);
  // One of the two is a cloud service over its web interface, and the task names whose mails it answers.
  Object.assign(mail, {kind: "cloud", via: "api"});
  db.notes[1].senders = mail.notes[1].senders = ["personal@firma.example"];
  const restart = {id: id("2", 1), guide: "Dienst neu starten", note_id: id("8", 14), systems: [mail.id], content: {[mail.id]: "4".repeat(64)}, incident: true, days: [], from: 0, to: 1,
    most: 1, until: new Date(Date.now() + 80 * 864e5).toISOString(), granted: at(3000), granted_name: "Infra QA", resting: at(30),
    resting_detail: "vm-mail: Schritt 4 von 5: Nachprüfung fehlgeschlagen. Rückweg: zurückgenommen", revoked: null, revoked_name: "", runs: 2, last: at(31),
    kennung: "71be09d4", when: "bei einem Störfall", how_many: "höchstens 1 Mal je Dienst in 24 Stunden", state: "resting"};
  const alone = {id: id("3", 1), system_id: mail.id, guide: "Dienst neu starten", line: "systemctl restart postfix", reason: "Der Dienst hängt.", detail: "Schritt 4 von 5: fehlgeschlagen. Rückweg: zurückgenommen.",
    decided_name: "", created: at(31), expires: at(16), plan: "b".repeat(64), risk: "", rollback: "", sources: [], state: "failed", decided: at(31), finished: at(30), result: null,
    action: "", object_id: null, part: null, series: "", queued: false, finding_id: null, unasked: true, allowance_id: null, standing_id: restart.id,
    steps: [["reads", "systemctl is-active postfix", "completed"], ["changes", "postsuper -h ALL", "completed", "before"], ["changes", "systemctl restart postfix", "completed"],
      ["reads", "systemctl is-active postfix", "failed"], ["changes", "postsuper -H ALL", "completed", "back"]].map(([kind, line, state, role]) => ({kind, line, hash: "", guide: "Dienst neu starten", state, role, free: false}))};
  const state = {access: "confirm", systems: [db, mail], findings: [], log: [], proposals: [alone], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], checked: null, last_run: null,
    metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [restart], wake_groups: []};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    if (path === "/infrastructure/standing" && method === "POST") {
      state.standing = [{...restart, id: id("2", 2), guide: input.guide, note_id: id("8", 11), systems: Object.keys(input.content), content: input.content, incident: false,
        days: input.days, from: input.from, to: input.to, most: input.most, senders: ["personal@firma.example"], no_restore: input.without_restore, granted: new Date().toISOString(), resting: null, resting_detail: "", runs: 0, last: null,
        kennung: "c84e51a0", when: "sonntags 2 bis 4 Uhr", how_many: `ein System zur Zeit, höchstens ${input.most} je Fenster`, state: "active"}, ...state.standing];
      return send({id: id("2", 2)});
    }
    if (path === `/infrastructure/standing/${restart.id}/resume` && method === "POST") {
      state.standing = state.standing.map(row => row.id === restart.id ? {...row, resting: null, resting_detail: "", state: "active"} : row);
      return send({id: restart.id});
    }
    if (path === `/infrastructure/standing/${restart.id}` && method === "DELETE") {
      state.standing = state.standing.map(row => row.id === restart.id ? {...row, revoked: new Date().toISOString(), revoked_name: "Infra QA", state: "revoked"} : row);
      return send({ok: true});
    }
    if (path === `/infrastructure/systems/${mail.id}/wake` && method === "POST") { mail.wake = input.wake; return send({wake: input.wake}); }
    if (path === `/infrastructure/systems/${mail.id}/metrics`) return send({metrics: [], thresholds: []});
    if (path === "/infrastructure/groups/wake" && method === "POST") { state.wake_groups = input.wake ? [input.group] : []; return send(input); }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view"), dialog = page.locator("dialog.infra-dialog");
  const tab = name => page.locator(".infra-tabs").getByRole("button", {name: new RegExp("^" + name)}).click();
  const themes = [["glass", "glas"], ["graphite", "graphit"], ["atelier", "atelier"], ["midnight", "mitternacht"]];
  const everyTheme = async (name, inside, near) => {
    for (const [theme, word] of themes) {
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      for (const width of [1440, 390]) {
        await page.setViewportSize({width, height: width === 390 ? 844 : 900});
        await page.waitForTimeout(150);
        if (near) await near.scrollIntoViewIfNeeded();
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
  // „Braucht dich“: the resting Dauerfreigabe, with what did not end well.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("„Dienst neu starten“: angehalten, die Dauerfreigabe ruht").waitFor();
  assert((await needs.innerText()).includes("Rückweg: zurückgenommen"), "The row says what happened");
  await everyTheme("braucht-dich", false);

  // Its dialog: state, limits, the fixed list; taken up again by the person.
  await needs.getByRole("button").filter({hasText: "Dienst neu starten"}).click();
  await dialog.getByRole("heading", {name: "Dauerfreigabe: Dienst neu starten"}).waitFor();
  const held = await dialog.innerText();
  for (const part of ["ruht nach Fehlschlag", "bei einem Störfall", "höchstens 1 Mal je Dienst in 24 Stunden", "vm-mail", "Kennung 71be09d4", "Not-Aus geht vor",
    "Erteilen geht nur hier im Browser", "Lumen kann eine Dauerfreigabe vorschlagen, nie erteilen", "Bei Konten nur Anlegen, Sperren und eine feste Gruppe", "Nie per Dauerfreigabe: Löschen, Passwörter, zweiter Faktor",
    "nur an festen Wörtern, nicht an der Wirkung einer Zeile, und darum nicht jede"])
    assert(held.includes(part), "The Dauerfreigabe says: " + part + "\n" + held);
  await everyTheme("ruht", true, dialog.getByText("Nie per Dauerfreigabe: Löschen", {exact: false}));
  await dialog.getByRole("button", {name: "Wieder aufnehmen"}).click();
  await dialog.locator(".infra-status").filter({hasText: /^\S+ aktiv$/}).waitFor();
  assert(calls.some(row => row.path === `/infrastructure/standing/${restart.id}/resume`), "Taken up on the server");
  await dialog.getByRole("button", {name: "Schließen"}).click();

  // Aufgaben: who says yes, per task; a task about passwords never gets one.
  await tab("Aufgaben");
  const job = view.locator("details.infra-job").filter({hasText: "Sicherheitsupdates einspielen"});
  assert((await job.locator("summary").innerText()).includes("fragt jedes Mal"), "Without one, Lumen asks every time");
  await job.locator("summary").click();
  const word = view.locator("details.infra-job").filter({hasText: "Passwort zurücksetzen"});
  await word.locator("summary").click();
  assert((await word.innerText()).includes("Für diese Aufgabe gibt es keine Dauerfreigabe.") && !(await word.getByRole("button", {name: "Dauerfreigabe …"}).count()), "Never for passwords");
  await everyTheme("aufgaben", false, job);

  // Giving one: window, number, how long, the systems; the content is shown, and only reading it opens „erteilen“.
  await job.getByRole("button", {name: "Dauerfreigabe …"}).click();
  await dialog.getByRole("heading", {name: "Dauerfreigabe: Sicherheitsupdates einspielen"}).waitFor();
  const give = dialog.getByRole("button", {name: "Dauerfreigabe erteilen"});
  assert(await give.isDisabled(), "Nothing to give before systems are chosen and the content is read");
  assert((await dialog.innerText()).includes("Das ist eine bewusste Lockerung"), "It says that it loosens the rule");
  await dialog.getByRole("checkbox", {name: "vm-db"}).check();
  await dialog.getByRole("checkbox", {name: "vm-mail"}).check();
  await dialog.getByRole("heading", {name: "Inhalt der Aufgabe"}).waitFor();
  assert((await dialog.locator(".infra-steps").innerText()).includes("apt-get -y upgrade"), "The content is shown before the yes");
  assert(await give.isDisabled(), "Not before reading");
  const before = await dialog.innerText();
  for (const part of ["vm-mail: Cloud-Dienst ohne Sicherungspunkt", "Nennt als Absender: personal@firma.example", "Nach einer Mail handelt Lumen nur allein"])
    assert(before.includes(part), "Before the yes it says: " + part + "\n" + before);
  await everyTheme("erteilen", true, dialog.getByText("Cloud-Dienst ohne Sicherungspunkt", {exact: false}));
  await dialog.getByRole("checkbox", {name: "Ich habe den Inhalt der Aufgabe gelesen."}).check();
  await give.click();
  await dialog.getByText("Kennung c84e51a0").waitFor();
  const given = calls.find(row => row.path === "/infrastructure/standing");
  assert(given.input.read === true && given.input.incident === false && JSON.stringify(given.input.days) === "[0]" && given.input.from === 2 && given.input.to === 4
    && given.input.most === 5 && given.input.valid_days === 90 && given.input.content[db.id] === "1".repeat(64) && given.input.content[mail.id] === "2".repeat(64) && JSON.stringify(given.input.without_restore) === JSON.stringify([mail.id]), "Given: " + JSON.stringify(given));
  const after = await dialog.innerText();
  assert(after.includes("Nach Mails von") && after.includes("Ohne Sicherungspunkt"), "The given one says it: " + after);
  assert(after.includes("Eine alte Mail zählt wieder"), "It says that an old mail counts again: " + after);
  assert(after.includes("Was die lesenden Zeilen ausgeben"), "It says that that reading output counts as part of the task: " + after);
  await everyTheme("erteilt", true, dialog.getByText("Nach Mails von"));
  await dialog.getByRole("button", {name: "Schließen"}).click();
  assert((await job.locator("summary").innerText()).includes("Dauerfreigabe: sonntags 2 bis 4 Uhr"), "The task says it");

  // Regeln: every Dauerfreigabe; one taken back stays as what it was.
  await tab("Regeln");
  const list = view.locator("section").filter({has: page.getByRole("heading", {name: "Dauerfreigaben", exact: true})});
  assert((await list.innerText()).includes("Sicherheitsupdates einspielen") && (await list.innerText()).includes("bei einem Störfall"), "Both are listed");
  await everyTheme("regeln", false, list);
  await list.getByRole("button").filter({hasText: "Dienst neu starten"}).click();
  await dialog.getByRole("button", {name: "Widerrufen"}).click();
  await list.locator(".infra-status").filter({hasText: "widerrufen"}).waitFor();
  assert(calls.some(row => row.method === "DELETE" && row.path === `/infrastructure/standing/${restart.id}`), "Taken back on the server");

  // Verlauf: the run alone, named so.
  await tab("Verlauf");
  const ran = view.getByRole("button").filter({hasText: "systemctl restart postfix"});
  assert((await ran.innerText()).includes("allein gelaufen"), "A run alone is named so");
  await everyTheme("verlauf", false);

  // „Weckt dich“ at a system: off by default, set by the person.
  await tab("Bestand");
  await view.getByRole("button", {name: "vm-mail", exact: true}).first().click();
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByRole("button", {name: "Prüfung", exact: true}).click();
  const wake = view.getByRole("checkbox", {name: /Weckt dich/});
  assert(!(await wake.isChecked()), "Off by default");
  await wake.click();
  await page.waitForFunction(() => [...document.querySelectorAll(".infra-view input[type=checkbox]")].some(box => box.checked));
  assert(JSON.stringify(calls.find(row => row.path.endsWith("/wake"))?.input) === JSON.stringify({wake: true}), "Set at the system");
  await everyTheme("weckt-dich", false, wake);

  // … and for a group.
  await tab("Bestand");
  await view.getByRole("button", {name: /^Mail/}).first().click();
  await view.getByRole("checkbox", {name: "Weckt dich"}).click();
  await page.waitForTimeout(500);
  assert(JSON.stringify(calls.find(row => row.path === "/infrastructure/groups/wake")?.input) === JSON.stringify({group: "Mail", wake: true}), "Set for the group");
  await everyTheme("gruppe-weckt-dich", false, view.getByRole("checkbox", {name: "Weckt dich"}));
  return "dauerfreigabe: ok";
};
