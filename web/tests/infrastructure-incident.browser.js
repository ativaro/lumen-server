// Lumen Infrastructure, block 2c, against synthetic responses: an open Störfall under „Braucht dich“ (its breach not named a
// second time), its page with the Zeitleiste, the plan that waits for the yes, closing it and the report in Notes, the Störfälle
// and the event key at the system, and „Was dann?“ in the Schwelle dialog. All four themes, 1440 and 390 px.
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
    commands: [{kind: "reads", command: "uname -a"}], sources: [], approval_id: id("9", 1), approved: at(600)};
  const mail = {id: id("1", 1), name: "mail-01", kind: "server", location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 1, changing: 0, access: "confirm",
    ssh: {access: "infra-" + "1".padStart(24, "0"), hostname: "10.0.0.1", port: 22, user: "lumen", fingerprint: "SHA256:Synthetic1", public_key: "ssh-ed25519 AAAAC3Synthetic1"},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "Debian 13", standard, states: {}, access_check: null,
    notes: [{id: id("8", 100), title: "mail-01", kind: "profile"}, learn], approved: 1, notify: "important", without_asking: [], reader: null, groups: [], operation: "running", actions: []};
  const incident = id("5", 1), title = "„Warteschlange“ an „mail-01“ über der Schwelle";
  const limit = {id: id("6", 1), above: true, value: 500, urgency: "urgent", group: null, incident: true};
  const metrics = [{id: id("4", 1), system_id: mail.id, name: "Warteschlange", unit: "Mails", command: "postqueue -j | wc -l", every: 5, pick: {read: "number"}, last: {at: at(1), value: 512},
    breach: {since: at(14), value: 512, threshold: 500, above: true, urgency: "urgent", task: id("7", 1), incident}, threshold: limit, proposed: null, hours: null}];
  const pending = {id: id("3", 1), system_id: mail.id, guide: "Wartung", line: "systemctl restart postfix", reason: "Der Dienst hängt.", detail: "", decided_name: "", created: at(9),
    expires: new Date(Date.now() + 6 * 60e3).toISOString(), plan: "b".repeat(64), risk: "low", rollback: "Keiner nötig.", sources: [], state: "pending", decided: null, finished: null,
    result: null, action: "", object_id: null, part: null, series: "", queued: false, finding_id: null, unasked: false, allowance_id: null,
    steps: [{kind: "reads", line: "postqueue -j", hash: "", guide: "Wartung", state: "waiting", free: false}, {kind: "changes", line: "systemctl restart postfix", hash: "", guide: "Wartung", state: "waiting", free: false},
      {kind: "reads", line: "systemctl is-active postfix", hash: "", guide: "Wartung", state: "waiting", free: false}]};
  const entries = [
    ["metric", 14, "„Warteschlange“ an „mail-01“ steht bei 512 Mails und liegt über der Schwelle 500 Mails. Verlauf: in 24 Stunden 12 bis 512 Mails."],
    ["incident", 14, "Lumen eröffnet den Störfall. Betroffen: mail-01."],
    ["notice", 14, "An dich, Dringlichkeit „Dringend“: sofort; in deiner Ruhezeit erst danach."],
    ["reads", 12, "Zustand und Log von mail-01: Der Maildienst hängt seit 03:09. Platte und Arbeitsspeicher sind in Ordnung."],
    ["memory", 11, "Letzte Änderung an mail-01: Sicherheitsupdates heute 02:11, Nachprüfung bestanden."],
    ["limits", 10, "mail-01 steht auf „mit Erlaubnis ändern“. Not-Aus ist aus. Ohne deine Erlaubnis ändert Lumen nichts."],
    ["limits", 9, "Plan „Wartung“ für mail-01 wartet auf deine Erlaubnis. Ohne Erlaubnis ändert Lumen nichts."]].map(([kind, minutes, text]) => ({at: at(minutes), kind, text, mark: null}));
  const done = [{at: at(6), kind: "yes", text: "Infra QA erlaubt im Browser den Plan „Wartung“ an mail-01.", mark: null},
    {at: at(6), kind: "changes", text: "Vorprüfung: postqueue -j – ausgeführt", mark: null}, {at: at(5), kind: "changes", text: "systemctl restart postfix – ausgeführt", mark: null},
    {at: at(4), kind: "check", text: "systemctl is-active postfix – ausgeführt", mark: "ok"}];
  let full = {id: incident, title, state: "open", urgency: "urgent", opened: at(14), closed: null, closed_name: "", note_id: null, report_task: null, report_state: null, tasks: [id("7", 1)],
    systems: [{id: mail.id, name: "mail-01"}], threshold: {metric: "Warteschlange", above: true, value: 500, unit: "Mails", group: null}, entries, proposals: [{id: pending.id, system_id: mail.id, line: pending.line, state: "pending", detail: ""}]};
  const short = () => ({id: incident, title, state: full.state, urgency: "urgent", opened: full.opened, closed: full.closed, systems: [mail.id], note_id: full.note_id, report_state: full.report_state,
    settled: full.entries.some(entry => entry.mark === "ok"), last: full.entries.at(-1)});
  const state = {access: "confirm", systems: [mail], findings: [], plans: [], log: [], proposals: [pending], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [],
    metrics, thresholds: [{...limit, system_id: mail.id, metric: "Warteschlange", state: "set", reason: ""}], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send({...state, incidents: [short()]});
    if (path === `/infrastructure/incidents/${incident}`) return send(full);
    if (path === `/infrastructure/incidents/${incident}/close` && method === "POST") {
      full = {...full, state: "closed", closed: new Date().toISOString(), closed_name: "Infra QA", report_task: id("7", 2), report_state: "completed", note_id: id("8", 9),
        entries: [...full.entries, {at: new Date().toISOString(), kind: "incident", text: "Infra QA schließt den Störfall.", mark: null}]};
      return send({id: incident, state: "closed", report_task: id("7", 2)});
    }
    if (path === `/infrastructure/systems/${mail.id}/metrics`) return send({metrics, thresholds: state.thresholds});
    if (path === `/infrastructure/systems/${mail.id}/event-key` && method === "POST") {
      state.events = [{system_id: mail.id, created: new Date().toISOString(), last_at: null, last_event: ""}];
      return send({url: `${origin}/api/infrastructure-events/${mail.id}`, token: "T".repeat(43), authorization: "Bearer"});
    }
    if (path === "/infrastructure/thresholds" && method === "POST") return send({id: id("6", 9)});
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
  // „Braucht dich“: the Störfall once, with what happened last; its breach is not named a second time.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText(title).waitFor();
  const needText = await needs.innerText();
  assert(needText.includes("Störfall") && needText.includes("Läuft") && needText.includes("mail-01") && needText.includes("Grenzen: Plan „Wartung“"), "The Störfall row: " + needText);
  assert(!needText.includes("Warteschlange über der Schwelle"), "The breach in a Störfall is not a row of its own: " + needText);
  await everyTheme("braucht-dich", false);

  // The Störfall: its Zeitleiste in order with time and kind, the plan that waits for the yes, and closing it.
  await needs.getByRole("button").filter({hasText: title}).click();
  await view.getByRole("heading", {name: "Störfall: " + title}).waitFor();
  const line = view.locator(".infra-timeline > li");
  assert(await line.count() === entries.length + 1, "Every entry and the line that Lumen keeps it");
  const words = await view.locator(".infra-timeline .infra-entry").allInnerTexts();
  assert(JSON.stringify(words.map(word => word.trim())) === JSON.stringify(["Messwert", "Störfall", "Mitteilung", "liest", "Gedächtnis", "Grenzen", "Grenzen"]), "Kinds in order: " + words);
  const article = await view.locator("article.infra-incident").innerText();
  for (const part of ["betroffen", "Schwelle „Warteschlange“ über 500 Mails", "Dringlichkeit Dringend", "Wartet auf deine Erlaubnis", "systemctl restart postfix", "Störfall schließen"])
    assert(article.includes(part), "The Störfall says: " + part + "\n" + article);
  await everyTheme("stoerfall", false);

  // After the yes the server's entries follow; the Störfall is fixed but stays open until the owner closes it.
  full = {...full, entries: [...entries, ...done], proposals: [{...full.proposals[0], state: "completed"}]};
  await page.waitForTimeout(3300);
  await view.getByText("Behoben, nicht geschlossen").first().waitFor();
  const after = await view.locator(".infra-timeline .infra-entry").allInnerTexts();
  assert(after.slice(-4).map(word => word.trim()).join() === "deine Erlaubnis,ändert,ändert,✓ Nachprüfung", "The permission, the steps and the check after: " + after);
  assert(!(await view.locator("article.infra-incident").innerText()).includes("Wartet auf deine Erlaubnis"), "Nothing waits any more");
  await everyTheme("stoerfall-behoben", false);

  // Closing: the report is Lumen's, in Notes.
  await view.getByRole("button", {name: "Störfall schließen"}).click();
  await view.getByRole("button", {name: "Abschlussbericht öffnen"}).waitFor();
  assert(calls.some(row => row.path === `/infrastructure/incidents/${incident}/close`), "Closed on the server");
  assert((await view.locator("article.infra-incident").innerText()).includes("Der Abschlussbericht liegt als Notiz in Notes"), "The report is named");
  await view.locator("article .infra-status").filter({hasText: "Geschlossen"}).waitFor();
  await everyTheme("geschlossen", false);

  // At the system: its Störfälle and the key it sends events with, shown once.
  await view.getByRole("button", {name: "mail-01", exact: true}).click();
  const section = view.locator("section").filter({has: page.getByRole("heading", {name: "Störfälle", exact: true})});
  await section.waitFor();
  assert((await section.innerText()).includes(title), "The system lists its Störfall");
  await section.locator("summary").click();
  await section.getByRole("button", {name: "Schlüssel anlegen"}).click();
  await section.getByText("Nur jetzt sichtbar.").waitFor();
  assert((await section.innerText()).includes("Authorization: Bearer " + "T".repeat(43)), "The key is shown once");
  await everyTheme("system-stoerfaelle", false, section);

  // „Was dann?“ in the Schwelle dialog: what holds is chosen; „Nur melden“ goes as incident false.
  const metricSection = view.locator("section").filter({has: page.getByRole("heading", {name: "Messwerte", exact: true})});
  assert((await metricSection.innerText()).includes("Schwelle: über 500 Mails · Dringend · Störfall eröffnen"), "The Messwert says what a breach does");
  await metricSection.getByRole("button", {name: "Schwelle ändern …"}).click();
  await dialog.getByRole("heading", {name: "Schwelle: Warteschlange · mail-01"}).waitFor();
  assert(await dialog.getByRole("radio", {name: /Störfall eröffnen/}).isChecked(), "Störfall eröffnen holds");
  await everyTheme("schwelle", true);
  await dialog.getByRole("radio", {name: /Nur melden/}).check();
  await dialog.getByRole("button", {name: "Speichern"}).click();
  await page.waitForTimeout(300);
  const set = calls.filter(row => row.path === "/infrastructure/thresholds").at(-1);
  assert(JSON.stringify(set.input) === JSON.stringify({system_id: mail.id, metric: "Warteschlange", above: true, value: 500, urgency: "urgent", incident: false}), "Set: " + JSON.stringify(set));
  return "stoerfall: ok";
};
