// Lumen Infrastructure, the Lesezugang, against synthetic responses: adding a system with one, where no first task waits and
// the first check shows the three states and the inventory; the system page says that Lumen reads it freely; reading tasks of
// such a system wait for nobody in „Braucht dich“ and in the band; the band says „Lumen hat sie entworfen“ only when that is
// true; Settings → Zugang adds and removes it, and „Mit Erlaubnis ändern“ is off while it is the only access. Light, dark, narrow.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const until = async (test, message) => { for (let n = 0; n < 50; n++) { if (await test()) return; await page.waitForTimeout(100); } throw Error(message); };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt.", performance: "Hinweis, wenn Arbeitsspeicher 5 Tage lang über 85 % liegt.", security: "Wichtig, wenn ein Sicherheitsupdate offen ist."};
  const guide = (n, name, state, commands, more = {}) => ({id: id("8", n), title: name, kind: "guide", name, hash: String(n).padStart(64, "a"), state, purpose: "Synthetisch.",
    commands: commands.map(([kind, command]) => ({kind, command})), sources: [], ...more});
  const held = (grade, summary) => ({grade, summary, readings: [], at: now});
  const system = (n, name, notes, more = {}) => ({id: id("1", n), name, kind: "virtualization", location: "Keller", connection_id: null, tools_seen: null, reading: 0, changing: 0, access: "read_only",
    ssh: {access: "infra-" + String(n).padStart(24, "0"), hostname: "10.0.0." + n, port: 22, user: "lumen-lesen", fingerprint: "SHA256:Synthetic" + n, public_key: "ssh-ed25519 AAAAC3Synthetic" + n},
    via: "ssh", locked: false, level: "read", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}, ...notes], approved: 0, notify: "important", without_asking: [], groups: [], reader: null, ...more});
  // A system with a Lesezugang as its only access: it is never changed, so neither its reading nor its changing draft asks
  // for anything.
  const reading = system(1, "infra-test", [guide(1, "Zustand prüfen", "draft", [["reads", "uptime"]], {drafted: true}), guide(2, "Dienste neu starten", "draft", [["changes", "svc restart web"]], {drafted: true})],
    {reader: {way: "ssh", own: true, user: "lumen-lesen", uid: 1001, at: earlier, public_key: "ssh-ed25519 AAAAC3Synthetic1"},
     states: {stability: held("ok", "Alle 9 Dienste laufen."), performance: held("notice", "Arbeitsspeicher 91 %; ein Verlauf über 5 Tage ist heute nicht lesbar."), security: held("important", "3 Sicherheitsupdates offen.")}});
  // Without a Lesezugang: a task the person changed after the approval is not „drafted by Lumen“.
  const plain = system(2, "infra-zwei", [guide(3, "Zustand prüfen", "changed", [["reads", "uptime"]]), guide(4, "Speicher prüfen", "draft", [["reads", "df -h"]])], {level: "confirm"});
  // A Lesezugang beside an access that changes: a changing draft there still waits.
  const beside = system(3, "infra-neben", [guide(5, "Dienste neu starten", "draft", [["changes", "svc restart web"]], {drafted: true}), guide(6, "Zustand prüfen", "draft", [["reads", "uptime"]], {drafted: true})],
    {reader: {way: "ssh", own: false, user: "lumen-lesen", uid: 1001, at: earlier, public_key: "ssh-ed25519 AAAAC3Synthetic3"}});
  const systems = [reading, plain, beside];
  const state = {access: "read_only", systems, findings: [], plans: [], log: [], proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: [{kind: "reads", command: "uname -a"}]}, can_add_ssh: true, admin: true, ranges: [], checked: null, last_run: null, metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const tasks = new Map(), calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: true, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    const reader = /^\/infrastructure\/systems\/([^/]+)\/reader$/.exec(path);
    if (reader) {
      const on = systems.find(row => row.id === reader[1]);
      if (method === "DELETE") { on.reader = null; return send({ok: true}); }
      assert(Object.keys(input).length === 1 && (input.own === true || input.access?.startsWith("infra-")), "A Lesezugang is the own access or a pending one: " + JSON.stringify(input));
      on.reader = {way: "ssh", own: !!input.own, user: input.own ? on.ssh.user : "nur-lesen", uid: 1002, groups: ["nur-lesen", "adm"], at: now};
      return send({reader: on.reader});
    }
    // Before anything is saved, the server reads the account and shows it.
    if (/^\/infrastructure\/accesses\/[^/]+\/check$/.test(path)) return send({uid: 1002, groups: ["nur-lesen", "adm"], user: "nur-lesen"});
    const access = /^\/infrastructure\/systems\/([^/]+)\/access$/.exec(path);
    if (access && input.step === "reader") {
      assert(Object.keys(input).sort().join() === "step,user", "The second account goes to the system's own address, with a key of its own");
      return send({pending: "infra-" + "0".repeat(22) + "77", fingerprint: plain.ssh.fingerprint, changed: false, public_key: "ssh-ed25519 AAAAC3Reader77 lumen", hostname: input.hostname, port: 22, user: input.user});
    }
    const leveled = /^\/infrastructure\/systems\/([^/]+)\/level$/.exec(path);
    if (leveled) { systems.find(row => row.id === leveled[1]).level = input.level; return send({level: input.level}); }
    if (path === "/infrastructure/probe") return send({host: "neu-03.intern.example", user: "lumen-lesen", name: "neu-03",
      ways: [{way: "ssh", port: 22, origin: "ssh://neu-03.intern.example:22", approved: true, state: "open", detail: "OpenSSH_9.6", certificate: null}]});
    if (path === "/infrastructure/accesses" && method === "POST")
      return send({id: "infra-" + "0".repeat(22) + "30", hostname: input.hostname, port: input.port, user: input.user, fingerprint: "SHA256:Synthetic30", public_key: "ssh-ed25519 AAAAC3Synthetic30 lumen"});
    if (path === "/infrastructure/systems" && method === "POST") {
      assert(Object.keys(input).sort().join() === "kind,location,name,reader,ssh" && input.reader === true, "A Lesezugang is entered without a first task: " + JSON.stringify(input));
      systems.push(system(30, input.name, [], {reader: {way: "ssh", own: true, user: "lumen-lesen", uid: 1001, at: now}}));
      return send({id: id("1", 30)});
    }
    if (path === "/infrastructure/tasks" && method === "POST") {
      assert(input.order === "system-kennenlernen" && input.systems.join() === id("1", 30), "Getting to know it is a button text about the new system: " + JSON.stringify(input));
      const task = {id: id("7", tasks.size + 1), title: "Infrastruktur", prompt: "Lerne das System kennen und prüfe es zum ersten Mal.", state: "running", result: null, error: null, revision: 1, created: now,
        kind: "assistant", can_write: true, polls: 0, on: input.systems[0]};
      tasks.set(task.id, task);
      return send(task);
    }
    const task = /^\/tasks\/([^/]+)(\/tools)?$/.exec(path);
    if (task && tasks.has(task[1])) {
      const row = tasks.get(task[1]);
      if (task[2]) return send([{id: "s1", name: "lumen_infrastructure_run", label: "Lesenden Befehl oder Aufruf am System ausführen", state: "completed", error: null}, {id: "s2", name: "lumen_infrastructure_record", label: "Ergebnis festhalten", state: "completed", error: null}]);
      if (++row.polls >= 2 && row.state !== "completed") {
        Object.assign(row, {state: "completed", revision: 2, result: "Geprüft. Stabilität in Ordnung, Performance mit Hinweis, Sicherheit wichtig."});
        const met = systems.find(item => item.id === row.on);
        met.states = {stability: held("ok", "Alle Dienste laufen."), performance: held("notice", "Speicher zu 88 % belegt."), security: held("important", "2 Sicherheitsupdates offen.")};
        for (const name of ["vm-100", "vm-101", "ct-200"]) state.objects.push({id: id("b", state.objects.length + 1), system_id: met.id, area: "compute", kind: "VM", name, site: "", detail: "",
          role: "system", states: {stability: held("ok", ""), performance: held("ok", ""), security: held("unknown", "")}, seen: now});
      }
      return send(row);
    }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view");

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  // „Braucht dich“: the reading draft of the system with a Lesezugang asks for nothing; its changing one and the other's still wait.
  const needs = view.locator(".infra-rows").first();
  await needs.getByText("Aufgabe „Dienste neu starten“ wartet auf deine Freigabe.").waitFor();
  const rows = await needs.locator("li").allInnerTexts();
  const waiting = rows.find(row => row.includes("„Zustand prüfen“"));
  assert(rows.length === 3 && waiting.includes("infra-zwei") && !waiting.includes("infra-test"), "A reading task waits only where there is no Lesezugang: " + rows.join(" | "));
  assert(!rows.join().includes("infra-test"), "Nothing waits on a system whose only access reads: " + rows.join(" | "));
  await shot("reader-braucht-dich-hell");

  // The system page of the one that can only be read has no band at all.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "infra-test", exact: true}).click();
  await view.getByRole("heading", {name: "infra-test"}).waitFor();
  await view.getByText("Lesezugang: Lumen liest dieses System ohne einzelne Freigabe.", {exact: false}).waitFor();
  assert(await view.getByRole("group", {name: "Wartet auf deine Freigabe"}).count() === 0, "No band where the only access reads");
  // Beside an access that changes: the page says that Lumen reads it freely; the band names only the changing task, and that Lumen drafted it.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "infra-neben", exact: true}).click();
  await view.getByRole("heading", {name: "infra-neben"}).waitFor();
  await view.getByText("Lesezugang: Lumen liest dieses System ohne einzelne Freigabe. Was das Konto darüber hinaus ändern kann, begrenzt nur das Konto selbst.").waitFor();
  const band = view.getByRole("group", {name: "Wartet auf deine Freigabe"});
  const said = await band.innerText();
  assert(said.includes("1 Aufgabe wartet auf deine Freigabe.") && said.includes("Lumen hat sie entworfen.") && !said.includes("Zustand prüfen"), "The band of a system with a Lesezugang: " + said);
  await shot("reader-system-hell");
  await page.evaluate(() => { document.documentElement.dataset.theme = "midnight"; });
  await shot("reader-system-dunkel");
  await page.setViewportSize({width: 390, height: 844});
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling when narrow");
  await shot("reader-system-schmal");
  await page.setViewportSize({width: 1440, height: 900});
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });

  // A task changed after its approval is not said to be Lumen's draft.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "infra-zwei", exact: true}).click();
  const other = view.getByRole("group", {name: "Wartet auf deine Freigabe"});
  await other.getByText("2 Aufgaben warten auf deine Freigabe.").waitFor();
  assert(!(await other.innerText()).includes("Lumen hat sie entworfen"), "Not Lumen's draft once someone changed it: " + await other.innerText());

  // Settings → Zugang: a second account as Lesezugang, its key, the check; then removed again.
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByRole("heading", {name: "Zugang"}).waitFor();
  await view.getByText("Kein Lesezugang").waitFor();
  await view.getByRole("button", {name: "Lesezugang hinzufügen …"}).click();
  assert(await view.getByRole("button", {name: "Der Zugang oben kann nur lesen"}).isDisabled(), "The own access is no Lesezugang while the system changes with permission");
  await view.getByLabel("Benutzer", {exact: true}).last().fill("nur-lesen");
  await view.getByRole("button", {name: "Schlüssel erzeugen"}).click();
  await view.getByText("ssh-ed25519 AAAAC3Reader77 lumen").waitFor();
  await shot("reader-einstellungen-schluessel");
  await view.getByRole("button", {name: "Eingetragen, jetzt prüfen"}).click();
  // The account as the server read it, before anything is saved: the person decides.
  await view.getByText("Das Konto gehört zu den Unix-Gruppen nur-lesen, adm.", {exact: false}).waitFor();
  assert(!calls.some(row => row.path.endsWith("/reader")), "Nothing is saved before the person saw the account");
  await shot("reader-einstellungen-gruppen");
  await view.getByRole("button", {name: "Als Lesezugang übernehmen"}).click();
  await view.getByText("Lesezugang: nur-lesen@10.0.0.2").waitFor();
  assert(calls.some(row => row.path === `/infrastructure/systems/${plain.id}/reader` && row.input.access === "infra-" + "0".repeat(22) + "77"), "The pending access is taken as Lesezugang");
  assert((await view.innerText()).includes("Benutzer-ID 1002. Das Konto gehört zu den Unix-Gruppen nur-lesen, adm."), "What the server read is said");
  assert(!(await view.innerText()).includes("ändert darüber nichts"), "No promise the server cannot keep");
  await shot("reader-einstellungen-hell");
  await page.setViewportSize({width: 390, height: 844});
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling in the settings when narrow");
  await shot("reader-einstellungen-schmal");
  await page.setViewportSize({width: 1440, height: 900});
  await view.locator(".infra-set-row", {hasText: "Lesezugang: nur-lesen"}).getByRole("button", {name: "Entfernen"}).click();
  await view.getByText("Kein Lesezugang").waitFor();
  assert(calls.at(-1).method === "DELETE" && calls.at(-1).path === `/infrastructure/systems/${plain.id}/reader`, "Removing it is one request");

  // While its only access is the Lesezugang, „Mit Erlaubnis ändern“ cannot be chosen.
  await view.getByRole("button", {name: "Bestand", exact: true}).click();
  await view.getByRole("button", {name: "infra-test", exact: true}).click();
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByText("Lesezugang: der Zugang oben").waitFor();
  await view.getByRole("navigation", {name: "Einstellungen"}).getByRole("button", {name: "Was Lumen darf"}).click();
  assert(await view.getByRole("radio", {name: /Mit Erlaubnis ändern/}).isDisabled(), "Nothing can make it change");
  await view.getByText("Dieses System hat nur einen Lesezugang.", {exact: false}).waitFor();

  // Adding a system with a Lesezugang: no first task to approve, the first check runs at once and shows what it found.
  await view.getByRole("button", {name: "Bestand", exact: true}).click();
  await page.getByRole("button", {name: "System hinzufügen"}).first().click();
  const sheet = page.locator("dialog.infra-dialog");
  await sheet.getByLabel("Adresse").fill("lumen-lesen@neu-03.intern.example");
  await sheet.getByRole("button", {name: "Nachsehen"}).click();
  await sheet.getByRole("button", {name: "Weiter"}).click();
  await sheet.getByText("Als Lesezugang eintragen").click();
  await shot("reader-hinzufuegen-zugang");
  await sheet.getByRole("button", {name: "Schlüssel erzeugen"}).click();
  await sheet.getByRole("heading", {name: "3. Lesezugang"}).waitFor();
  assert(!(await sheet.innerText()).includes("Erste Aufgabe"), "No first task to approve over a Lesezugang");
  await sheet.getByRole("button", {name: "Eingetragen – prüfen"}).click();
  await sheet.getByText("Das Konto gehört zu den Unix-Gruppen nur-lesen, adm.", {exact: false}).waitFor();
  assert(!calls.some(row => row.path === "/infrastructure/systems"), "The system is entered only after the person saw the account");
  await sheet.getByRole("button", {name: "Als Lesezugang verbinden"}).click();
  await sheet.getByRole("heading", {name: "Lumen lernt das System kennen und prüft es"}).waitFor();
  await sheet.getByText("3 Bausteine im Bestand.").waitFor();
  const found = await sheet.innerText();
  assert(found.includes("Speicher zu 88 % belegt.") && found.includes("2 Sicherheitsupdates offen.") && found.includes("Ohne eine einzige Freigabe gelesen"), "The first check, without any approval: " + found);
  assert(!found.includes("Lumen hat keine Aufgabe entworfen") && !calls.some(row => row.path === "/infrastructure/guides"), "Nothing waits for an approval");
  await shot("reader-hinzufuegen-fertig");
  await page.evaluate(() => { document.documentElement.dataset.theme = "midnight"; });
  await shot("reader-hinzufuegen-fertig-dunkel");
  await sheet.getByRole("button", {name: "Fertig"}).click();
  await until(async () => !(await sheet.isVisible()), "The dialog closes");
  return "reader: ok";
};
