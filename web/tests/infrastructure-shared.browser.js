// Lumen Infrastructure, block 2g, against synthetic responses: Außenposten under Regeln (connected, its key, a new one shown once,
// a system entered at it, revoked), and who looks after a Bestand under Regeln (roles, „bekommt Mitteilungen“,
// sharing by address), what is shared with one, and a shared Bestand opened with „lesen“ (no yes offered, the Not-Aus only on) and with
// „mit Erlaubnis ändern“ (the yes goes to the owner's Bestand and the Verlauf names the person). All four themes, 1440 and 390 px.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const at = minutes => new Date(Date.now() - minutes * 60e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const me = id("3", 1), ada = id("3", 2), ali = id("3", 3);
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis ab 85 % Belegung.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const system = (n, name) => ({id: id("1", n), name, kind: "server", location: "Hauptsitz", connection_id: null, tools_seen: null, reading: 1, changing: 1, access: "confirm",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "Debian 13", standard, states: {}, access_check: null,
    notes: [{id: id("8", n), title: name, kind: "profile"}], approved: 1, notify: "important", without_asking: [], reader: null, groups: [], operation: "running", actions: []});
  const mine = system(1, "nas-01"), hers = system(2, "mail-01");
  const pending = {id: id("5", 1), system_id: hers.id, guide: "Wartung", line: "systemctl restart postfix", reason: "Der Dienst hängt.", detail: "", decided_name: "", created: at(4),
    expires: new Date(Date.now() + 11 * 60e3).toISOString(), plan: "b".repeat(64), risk: "low", rollback: "Keiner nötig.", sources: [], state: "pending", decided: null, finished: null,
    result: null, action: "", object_id: null, part: null, series: "", queued: false, finding_id: null, unasked: false, allowance_id: null,
    steps: [{kind: "changes", line: "systemctl restart postfix", hash: "", guide: "Wartung", state: "waiting", free: false}]};
  const base = {access: "confirm", findings: [], plans: [], log: [], stopped: false, stopped_name: "", objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], templates: [], last_check: null, schedules: [],
    metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  let people = [{id: ali, name: "Ali Demir", email: "ali@example.test", role: "read", notify: true, added_name: "Infra QA", added: at(600)}];
  let role = "read", decided = false;
  const soll = {id: id("2", 1), kind: "server", group: null, name: "Linux-Server", points: ["Anmeldung nur mit Schlüssel"], state: "proposed", reason: "", created: at(30), confirmed: null, systems: [hers.id]};
  const station = {id: id("6", 1), name: "Werk Nord", public_key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOv6dq1F0Cd0rVb2b8Gm9fQe1u2Z9mBDpWdQe3xJx3sZ lumen-outpost",
    version: "0.1.0", created: at(300), created_name: "Infra QA", seen: at(0.2), connected: true, revoked: null, revoked_name: "", systems: [mine.id]};
  let outposts = [station];
  mine.outpost_id = station.id;
  const own = () => ({...base, outposts, systems: [mine], proposals: [], bestand: {owner: {id: me, name: "Infra QA"}, me, own: true, role: "owner", people,
    shared: [{owner_id: ada, name: "Ada Owner", role}]}});
  const shared = () => ({...base, desired: [soll], systems: [hers], proposals: [decided ? {...pending, state: "completed", decided_name: "Infra QA", decided: at(0), finished: at(0)} : pending],
    bestand: {owner: {id: ada, name: "Ada Owner"}, me, own: false, role, people: [{id: me, name: "Infra QA", email: "qa@example.test", role, notify: true, added_name: "Ada Owner", added: at(900)},
      {id: ali, name: "Ali Demir", email: "ali@example.test", role: "manage", notify: false, added_name: "Ada Owner", added: at(800)}], shared: []}});
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method(), owner = url.searchParams.get("owner") ?? "";
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, owner, input});
    if (path === "/me") return send({user: {id: me, name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(owner === ada ? shared() : own());
    if (path === "/infrastructure/shares" && method === "POST" && !owner) {
      people = [...people.filter(row => row.email !== input.email), {id: id("3", 9), name: "Bo Bauer", email: input.email, role: input.role, notify: input.notify, added_name: "Infra QA", added: at(0)}];
      return send({id: id("3", 9), name: "Bo Bauer", role: input.role, notify: input.notify});
    }
    if (path === `/infrastructure/proposals/${pending.id}/approve` && owner === ada && role !== "read") { decided = true; return send({id: pending.id, state: "executing"}); }
    if (path === `/infrastructure/outposts/${station.id}/scan` && method === "POST")
      return send({host_key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHostKeySynthetic", fingerprint: "SHA256:SyntheticHostKeyOfWerk01"});
    if (path === "/infrastructure/outposts" && method === "POST") {
      outposts = [...outposts, {...station, id: id("6", 2), name: input.name, public_key: "", seen: null, connected: false, systems: []}];
      return send({id: id("6", 2), name: input.name, token: "T".repeat(43), config: {server: origin, id: id("6", 2)}});
    }
    if (path === `/infrastructure/outposts/${id("6", 2)}` && method === "DELETE") {
      outposts = outposts.map(row => row.id === id("6", 2) ? {...row, revoked: at(0), revoked_name: "Infra QA", connected: false} : row);
      return send({ok: true});
    }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view");
  const themes = [["glass", "glas"], ["graphite", "graphit"], ["atelier", "atelier"], ["midnight", "mitternacht"]];
  const everyTheme = async (name, atNode) => {
    for (const [theme, word] of themes) {
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      for (const width of [1440, 390]) {
        await page.setViewportSize({width, height: width === 390 ? 844 : 900});
        await page.waitForTimeout(150);
        if (atNode) await atNode.scrollIntoViewIfNeeded();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), `No sideways scrolling: ${name}, ${theme}, ${width}`);
        await shot(`${name}-${word}-${width}`);
      }
    }
    await page.setViewportSize({width: 1440, height: 900});
    await page.evaluate(() => { document.documentElement.dataset.theme = "graphite"; });
  };
  const visible = async name => (await page.getByRole("button", {name, exact: true}).count()) > 0 && await page.getByRole("button", {name, exact: true}).first().isVisible();

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  // One's own Bestand: what is shared with one is named once, to open; no Bestand choice for all of Lumen.
  await page.locator(".infra-shared").getByRole("button", {name: "Bestand von Ada Owner"}).waitFor();
  assert((await page.locator(".infra-shared").innerText()).includes("Bestand von Ada Owner (lesen)"), "The role is named: " + await page.locator(".infra-shared").innerText());
  // Regeln: who looks after it, with role and „bekommt Mitteilungen“, and sharing by address.
  await page.locator(".infra-tabs").getByRole("button", {name: "Regeln"}).click();
  const section = view.locator("section").filter({has: page.getByRole("heading", {name: "Wer den Bestand mitbetreut"})});
  await section.getByText("Ali Demir").waitFor();
  assert(await section.getByRole("combobox", {name: "Rolle von Ali Demir"}).inputValue() === "read", "Ali reads");
  assert(await section.getByRole("checkbox", {name: "bekommt Mitteilungen"}).first().isChecked(), "Ali gets the Mitteilungen");
  await section.getByRole("textbox", {name: "E-Mail-Adresse eines Lumen-Kontos"}).fill("bo@example.test");
  await section.getByRole("combobox", {name: "Rolle", exact: true}).selectOption("change");
  await section.getByRole("button", {name: "Teilen"}).click();
  await section.getByText("Bo Bauer").waitFor();
  const made = calls.find(row => row.path === "/infrastructure/shares");
  assert(JSON.stringify(made.input) === JSON.stringify({email: "bo@example.test", role: "change", notify: false}) && made.owner === "", "Shared: " + JSON.stringify(made));
  await everyTheme("mitbetreuen", section.getByRole("heading", {name: "Wer den Bestand mitbetreut"}));

  // Außenposten: connected, with its key; the system it reaches names it; a new one shows its token and outpost.json once; revoked.
  const outpostSection = view.locator("section").filter({has: page.getByRole("heading", {name: "Außenposten", exact: true})});
  await outpostSection.getByText("Werk Nord").first().waitFor();
  const listed = await outpostSection.innerText();
  assert(listed.includes("verbunden") && listed.includes("nas-01") && listed.includes("ssh-ed25519 AAAAC3"), "The outpost: " + listed);
  // A system at it: where the outpost reaches it, the host key it read there to compare, the outpost's key to enter.
  await outpostSection.locator("li").filter({hasText: "Werk Nord"}).getByRole("button", {name: "System eintragen …"}).click();
  const enter = page.locator("dialog.infra-dialog");
  await enter.getByRole("heading", {name: "System am Außenposten „Werk Nord“"}).waitFor();
  await enter.getByRole("textbox", {name: "Name"}).fill("werk-01");
  await enter.getByRole("textbox", {name: "Adresse, wie der Außenposten sie erreicht"}).fill("10.20.40.12");
  await enter.getByRole("textbox", {name: "SSH-Benutzer"}).fill("lumen");
  await enter.getByRole("button", {name: "Host-Schlüssel lesen"}).click();
  await enter.getByText("SHA256:SyntheticHostKeyOfWerk01").waitFor();
  assert((await enter.innerText()).includes(station.public_key), "The outpost's key to enter is shown");
  await everyTheme("aussenposten-system", null);
  await enter.getByRole("button", {name: "Abbrechen"}).click();
  await outpostSection.getByRole("textbox", {name: "Name des Standorts"}).fill("Lager Süd");
  await outpostSection.getByRole("button", {name: "Außenposten anlegen"}).click();
  await outpostSection.getByText("Nur jetzt sichtbar.").waitFor();
  const shownOnce = await outpostSection.innerText();
  assert(shownOnce.includes("T".repeat(43)) && shownOnce.includes(`"id":"${id("6", 2)}"`), "Token and outpost.json once: " + shownOnce);
  await everyTheme("aussenposten", outpostSection.getByRole("heading", {name: "Außenposten", exact: true}));
  await outpostSection.getByRole("button", {name: "Fertig"}).click();
  page.once("dialog", dialog => dialog.accept());
  await outpostSection.locator("li").filter({hasText: "Lager Süd"}).getByRole("button", {name: "Widerrufen"}).click();
  await outpostSection.getByText("widerrufen von Infra QA").waitFor();
  assert(calls.some(row => row.method === "DELETE" && row.path === `/infrastructure/outposts/${id("6", 2)}`), "Revoked on the server");

  // The shared Bestand with „lesen“: whose it is and what one may do; no yes, no check, the Not-Aus only to switch on.
  await page.goto(origin + `/?app=infrastructure&owner=${ada}`);
  const banner = page.locator(".infra-shared");
  await banner.getByText("Bestand von Ada Owner").waitFor();
  assert((await banner.innerText()).includes("Du darfst: lesen.") && (await banner.innerText()).includes("Erlauben darf, wer"), "The banner: " + await banner.innerText());
  assert(!await visible("Jetzt prüfen") && !await visible("Mit Lumen besprechen") && await visible("Not-Aus"), "Reading offers no check and no question, but the Not-Aus");
  await view.getByRole("button").filter({hasText: "systemctl restart postfix"}).first().click();
  const dialog = page.locator("dialog.infra-dialog");
  await dialog.getByText("systemctl restart postfix").first().waitFor();
  const yesButton = dialog.getByRole("button", {name: /^(Plan |Alle |Ausführen$)/});
  await dialog.getByRole("button", {name: "Schließen"}).first().waitFor();
  assert(!await yesButton.count() || !await yesButton.first().isVisible(), "No yes with „lesen“");
  assert(!await dialog.getByRole("button", {name: "Ablehnen"}).isVisible(), "No no with „lesen“");
  await everyTheme("geteilt-lesen");
  await dialog.getByRole("button", {name: "Schließen"}).first().click();
  // A proposed Soll is read, not confirmed or discarded.
  const openSoll = async () => { await view.getByRole("button").filter({hasText: "Linux-Server"}).first().click(); await dialog.getByRole("heading", {name: "Soll: Linux-Server"}).waitFor(); };
  await openSoll();
  assert(!await visible("Bestätigen") && !await visible("Verwerfen"), "No Soll is decided with „lesen“");
  await dialog.getByRole("button", {name: "Abbrechen"}).click();

  // With „mit Erlaubnis ändern“ the yes is offered and goes to the owner's Bestand; the Verlauf names who gave it.
  role = "change";
  await page.reload();
  await banner.getByText("Du darfst: mit Erlaubnis ändern.").waitFor();
  await openSoll();
  assert(await visible("Bestätigen") && await visible("Verwerfen"), "„mit Erlaubnis ändern“ decides a Soll");
  await dialog.getByRole("button", {name: "Abbrechen"}).click();
  await view.getByRole("button").filter({hasText: "systemctl restart postfix"}).first().click();
  await yesButton.first().click();
  await page.waitForTimeout(300);
  const yes = calls.find(row => row.path.endsWith("/approve"));
  assert(yes && yes.owner === ada && yes.input.plan === "b".repeat(64), "The yes names the Bestand and the plan: " + JSON.stringify(yes));
  await dialog.getByRole("button", {name: "Schließen"}).first().click();
  await page.locator(".infra-tabs").getByRole("button", {name: "Verlauf"}).click();
  await view.getByText("Infra QA").first().waitFor();
  // Back to one's own Bestand from the banner.
  await everyTheme("geteilt-verlauf");
  await banner.getByRole("button", {name: "Zu deinem Bestand"}).click();
  await page.locator(".infra-shared").getByText("Mit dir geteilt").waitFor();
  assert(!new URL(page.url()).searchParams.get("owner"), "The address names no other Bestand any more");
  return "shared: ok";
};
