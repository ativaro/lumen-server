// Lumen Infrastructure, the page of one system against synthetic responses: its three states, the parts beneath it,
// a part's own page and the five areas of the system's settings, as in the approved draft „Systemseite mit drei Zuständen“.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  // One thing, one word: a system has three states, never one „Zustand“ of its own, and nothing says what Lumen „cannot do here“.
  const worded = async where => { const text = await page.locator(".infra-view").innerText();
    for (const old of ["Was Lumen hier noch nicht kann", "Zugang und Aufgaben", "Zustand:"]) assert(!text.includes(old), `${where} still says „${old}“`); };
  const shot = async name => { await worded(name); if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const now = new Date().toISOString(), earlier = new Date(Date.now() - 3600e3).toISOString();
  const id = (group, n) => `${group}0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
  // All names, numbers and commands are invented, as in the draft; no vendor.
  const held = (grade, summary, readings = []) => ({grade, summary, readings, at: earlier});
  const standard = {stability: "Wichtig, wenn ein Dienst ausfällt, der Speicher-Pool Fehler meldet oder eine Sicherung älter als 2 Tage ist.",
    performance: "Hinweis, wenn Arbeitsspeicher oder Speicherplatz 5 Tage lang über 85 % liegen. Wichtig ab 95 %.",
    security: "Wichtig, wenn ein Sicherheitsupdate länger als 7 Tage offen ist. Hinweis, wenn sich jemand mit Passwort anmelden darf."};
  const guide = (n, name, state, purpose, commands) => ({id: id("8", n), title: name, kind: "guide", name, hash: String(n).padStart(64, "a"), state, purpose,
    commands: commands.map(([kind, command]) => ({kind, command})), sources: [], ...(state === "approved" ? {approval_id: id("9", n), approved: earlier} : {})});
  const base = (n, name, kind, location, extra) => ({id: id("1", n), name, kind, location, connection_id: null, tools_seen: null, reading: 0, changing: 0, access: "read_only",
    ssh: null, locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "", standard, states: {}, access_check: null,
    notes: [{id: id("8", n * 100), title: name, kind: "profile"}], approved: 0, notify: "important", without_asking: [], groups: [], ...extra});
  const steer = guide(13, "Steuern", "approved", "Startet, stoppt und sichert die virtuellen Maschinen.", [["changes", "vmctl start <name> · Aktion: Starten"], ["changes", "vmctl stop <name> · Aktion: Stoppen"]]);
  const pve = base(1, "pve-01", "virtualization", "Keller, Schrank 1", {product: "Hypervisor VE 9.1",
    ssh: {access: "infra-" + "1".padStart(24, "0"), hostname: "192.168.120.11", port: 22, user: "lumen", fingerprint: "SHA256:SyntheticHostKeyOld", public_key: "ssh-ed25519 AAAAC3SyntheticOld lumen-infra-3d3b"},
    access_check: {ok: true, text: "Erreicht in 41 ms, angemeldet als lumen, Host-Schlüssel stimmt.", at: earlier},
    states: {stability: held("ok", "Läuft seit 41 Tagen ohne Ausfall.", [{label: "Läuft seit", value: "41 Tagen"}, {label: "Dienste", value: "9 von 9 laufen"}, {label: "Letzte Sicherung", value: "heute 02:10"}]),
      performance: held("notice", "Arbeitsspeicher zu 86 % belegt.", [{label: "CPU, Mittel über 7 Tage", value: "23 %", percent: 23}, {label: "Arbeitsspeicher", value: "55 von 64 GiB", percent: 86}]),
      security: held("important", "3 Sicherheitsupdates offen, das älteste seit 12 Tagen.", [{label: "Offene Updates", value: "14, davon 3 Sicherheit"}, {label: "Anmeldung von root", value: "auch mit Passwort"}])},
    notes: [{id: id("8", 100), title: "pve-01", kind: "profile"}, guide(11, "Kennenlernen", "approved", "Erkennt Produkt und Version.", [["reads", "uname -a"]]),
      guide(12, "Zustand prüfen", "approved", "Liest Auslastung, Dienste und Sicherungen.", [["reads", "vmctl status"]]), steer,
      guide(14, "Bereitstellen", "draft", "Legt eine neue virtuelle Maschine an.", [["changes", "vmctl create <name> · Aktion: Bereitstellen"]])]});
  pve.approved = 3;
  // A line allowed earlier that rests after a run that did not end well.
  pve.without_asking = [{id: id("e", 1), guide: "Steuern", line: "vmctl start mail", object_id: id("c", 2), part: "mail", granted: earlier, last: earlier, resting: true}];
  // Recognised from its start page, but no approved task reads its state yet.
  const fw = base(2, "fw-01", "firewall", "Keller, Schrank 2", {via: "api", service_id: id("6", 2), pin: "sha256:" + "ab".repeat(32), level: "read", product: "Konsole OS 4.3",
    notes: [{id: id("8", 200), title: "fw-01", kind: "profile"}, guide(21, "Kennenlernen", "approved", "Erkennt Produkt und Version.", [["reads", "GET /"]])], approved: 1,
    service: {id: id("6", 2), title: "Lesekonto fw-01", origin: "https://fw-01.intern.example", usable: true},
    states: {stability: held("ok", "Läuft."), performance: held("ok", "Viel Luft."), security: held("ok", "Aktuell.")}});
  const old = base(3, "alt-01", "server", "Büro", {old: true, collection: "alt-01",
    ssh: {access: "infra-" + "3".padStart(24, "0"), hostname: "alt-01.intern.example", port: 22, user: "lumen", fingerprint: "SHA256:SyntheticAlt", public_key: "ssh-ed25519 AAAAC3SyntheticAlt lumen-infra-alt"}});
  const mail = base(4, "mail", "server", "Keller", {via: "mcp", connection_id: id("2", 4), level: "read", tools_seen: earlier, reading: 4,
    connection: {id: id("2", 4), title: "mail MCP", origin: "https://mail.intern.example", usable: true},
    states: {stability: held("ok", "Läuft."), performance: held("ok", "Luft genug."), security: held("ok", "Keine offenen Sicherheitsupdates.", [{label: "Offene Updates", value: "0"}])}});
  const systems = [pve, fw, old, mail];
  const unknownHeld = {grade: "unknown", summary: "", readings: []};
  const vm = (n, name, operation, states, extra = {}) => ({id: id("c", n), system_id: pve.id, area: "compute", role: "system", kind: "VM", name, site: "", detail: extra.detail ?? "Debian 13 · 2 Kerne",
    operation, actions: ["start", "stop"], restore_points: [], due: null, depends_on: ["pve-01"], seen: earlier,
    states: {stability: unknownHeld, performance: unknownHeld, security: unknownHeld, ...states}});
  const objects = [
    vm(1, "datenbank", "running", {stability: held("ok", "Läuft seit 41 Tagen ohne Absturz."), performance: held("notice", "Hat 24 GiB, nutzt im Mittel 9.", [{label: "Arbeitsspeicher, genutzt", value: "9 von 24 GiB", percent: 38}])}, {detail: "Debian 13 · 8 Kerne · 24 GiB"}),
    vm(2, "mail", "running", {stability: held("ok", "Läuft."), performance: held("ok", "Keine Engstelle."), security: {...held("ok", "Keine offenen Sicherheitsupdates."), system_id: mail.id}}),
    vm(3, "web-01", "running", {stability: held("ok", "Läuft."), performance: held("ok", "Keine Engstelle.")}),
    vm(4, "test", "stopped", {stability: held("ok", "Gestoppt seit dem 19.11.")}),
    {id: id("c", 9), system_id: pve.id, area: "storage", role: "service", kind: "Speicher-Pool", name: "tank", site: "", detail: "1,4 von 3,6 TiB", operation: "unknown", actions: [], restore_points: [],
      due: null, depends_on: ["pve-01"], seen: earlier, states: {stability: unknownHeld, performance: unknownHeld, security: unknownHeld}}];
  const finding = (n, aspect, severity, title, extra = {}) => ({id: id("3", n), kind: "finding", area: "compute", aspect, severity, title, text: "", due: null, system_id: pve.id, object_id: null, sources: [], created: earlier, ...extra});
  const findings = [
    finding(1, "security", "important", "3 Sicherheitsupdates offen: Bibliothek, Kern, Emulator. Das älteste seit dem 13.11."),
    finding(2, "security", "notice", "root darf sich per SSH mit Passwort anmelden.", {text: "<b>Lumen</b> meldet sich mit Schlüssel an und braucht das nicht."}),
    finding(3, "security", "ok", "Firewall aktiv. Von außen offen sind nur SSH und die Weboberfläche."),
    finding(4, "stability", "ok", "Alle 9 Dienste des Systems laufen."),
    finding(5, "performance", "notice", "Arbeitsspeicher seit 5 Tagen über 85 %."),
    finding(6, "performance", "notice", "24 GiB zugeteilt, im Mittel 9 genutzt.", {object_id: id("c", 1)}),
    // Recorded before the three states: no aspect until the next check of its system.
    {...finding(7, null, "notice", "Älterer Befund ohne Zuordnung."), aspect: null}];
  const plan = {id: id("a", 1), system_id: pve.id, guide: "Patchen", line: "upd install", reason: "Drei Sicherheitsupdates sind offen.", detail: "", decided_name: "", decided: null, finished: null, result: null,
    created: earlier, expires: new Date(Date.now() + 600e3).toISOString(), state: "pending", action: "", object_id: null, part: null, series: "", queued: false, finding_id: id("3", 1),
    plan: "b".repeat(64), risk: "", rollback: "", sources: [],
    steps: [{kind: "changes", line: "vmctl snapshot all vor-update", guide: "Patchen", state: "waiting", role: "before"}, {kind: "changes", line: "upd install", guide: "Patchen", state: "waiting"},
      {kind: "reads", line: "vmctl status", guide: "Patchen", state: "waiting"}]};
  // A step that ran with a yes and passed its check: the server lets the person allow its change (`allowable`, its position).
  const done = {...plan, id: id("a", 2), guide: "Steuern", line: "vmctl reboot web-01", state: "completed", finding_id: null, action: "restart", part: "web-01", object_id: id("c", 3), created: earlier, decided_name: "Infra QA",
    decided: earlier, unasked: false, allowance_id: null, allowable: 0,
    steps: [{kind: "changes", line: "vmctl reboot web-01", hash: "d".repeat(64), guide: "Steuern", state: "completed"}, {kind: "reads", line: "vmctl state web-01", hash: "d".repeat(64), guide: "Steuern", state: "completed"}]};
  // And one that ran without asking, under the allowance for „mail“.
  const unasked = {...plan, id: id("a", 3), state: "failed", finding_id: id("3", 4), action: "", reason: "mail antwortet nicht.", line: "vmctl start mail", guide: "Steuern", created: earlier,
    decided: earlier, unasked: true, allowance_id: id("e", 1), allowable: null, detail: "Schritt 2 von 2: beendet mit 3",
    steps: [{kind: "changes", line: "vmctl start mail", hash: "d".repeat(64), guide: "Steuern", state: "completed"}, {kind: "reads", line: "vmctl state mail", hash: "d".repeat(64), guide: "Steuern", state: "failed"}]};
  const state = {access: "read_only", systems, findings, log: [], proposals: [plan, unasked, done], stopped: false, objects, connections: [], services: [], intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []},
    can_add_ssh: true, admin: false, ranges: [], checked: earlier, last_run: {task_id: id("7", 0), state: "completed", started: earlier},
    metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []};
  const calls = [];
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state);
    if (path === "/services" && method === "GET") return send([{...fw.service, revision: 1, revoked: false, always_on: true, unlocked: true,
      operations: [{id: "status", title: "Status", method: "GET", path: "/"}], sent: {auth: "bearer", header: "Authorization", prefix: "Token", text: false}}]);
    if (path === "/services/calls" || path === "/services/mcp") return send([]);
    if (path === "/services/origins") return send([{origin: fw.service.origin, host_managed: false}]);
    const access = /^\/infrastructure\/systems\/([^/]+)\/access$/.exec(path);
    if (access) {
      const on = systems.find(row => row.id === access[1]);
      if (input.step === "test") { on.access_check = {ok: true, text: "Erreicht in 38 ms, angemeldet als lumen, Host-Schlüssel stimmt.", at: now}; return send({access_check: on.access_check}); }
      if (input.step === "address") return send({pending: "infra-" + "a".repeat(24), fingerprint: on.ssh.fingerprint, changed: false, public_key: on.ssh.public_key, hostname: input.hostname, port: input.port, user: input.user});
      if (input.step === "key") return send({pending: "infra-" + "b".repeat(24), fingerprint: on.ssh.fingerprint, changed: false, public_key: "ssh-ed25519 AAAAC3SyntheticNew lumen-infra-9f2c"});
      if (input.step === "host") return send({pending: "infra-" + "c".repeat(24), fingerprint: "SHA256:SyntheticHostKeyNew", changed: true, public_key: on.ssh.public_key});
      if (input.step === "confirm") { on.access_check = {ok: true, text: "Erreicht in 40 ms, angemeldet als lumen, Host-Schlüssel stimmt.", at: now}; return send({ssh: on.ssh, access_check: on.access_check}); }
      if (input.step === "pin") return send(input.fingerprint ? {pin: input.fingerprint} : {fingerprint: "sha256:" + "cd".repeat(32), changed: true});
    }
    const allowed = /^\/infrastructure\/allowances(?:\/([^/]+))?(\/renew)?$/.exec(path);
    if (allowed) {
      if (method === "POST" && !allowed[1]) {
        const from = state.proposals.find(row => row.id === input.proposal_id), step = from.steps[from.allowable];
        if (step.line !== input.line || step.hash !== input.hash) return send({detail: "Nicht die gezeigte Zeile."}, 409);
        pve.without_asking.push({id: id("e", 2), guide: from.guide, line: input.line, object_id: from.object_id, part: from.part, granted: now, last: null, resting: false});
        return send({id: id("e", 2)});
      }
      const at = pve.without_asking.findIndex(row => row.id === allowed[1]);
      if (allowed[2]) pve.without_asking[at].resting = false; else pve.without_asking.splice(at, 1);
      return send({ok: true});
    }
    const setting = /^\/infrastructure\/systems\/([^/]+)\/(lock|level|standard|general|renew|notify)$/.exec(path);
    if (setting) {
      const on = systems.find(row => row.id === setting[1]);
      if (setting[2] === "lock") on.locked = input.locked;
      if (setting[2] === "level") on.level = input.level;
      if (setting[2] === "notify") on.notify = input.notify;
      if (setting[2] === "standard") on.standard = {...on.standard, [input.aspect]: input.text};
      if (setting[2] === "general") Object.assign(on, {location: input.location, kind: input.kind});
      if (setting[2] === "renew") Object.assign(on, {old: false, collection: "Infrastruktur"});
      return send({ok: true});
    }
    if (path === "/routines" && method === "POST") return send({id: id("d", 1), revision: 1});
    if (path === "/routines/" + id("d", 1) && method === "PATCH") return send({id: id("d", 1), revision: 2});
    if (/^\/infrastructure\/systems\/[^/]+$/.test(path) && method === "DELETE") { systems.splice(systems.findIndex(row => row.id === path.split("/")[3]), 1); return send({ok: true}); }
    if (path === "/infrastructure/tasks" && method === "POST") return send({id: id("7", 1), title: "Infrastruktur", prompt: "", state: "running", result: null, error: null, revision: 1, created: now, kind: "assistant", can_write: true});
    if (path === "/tasks/" + id("7", 1)) return send({id: id("7", 1), title: "Infrastruktur", prompt: "", state: "running", result: null, error: null, revision: 1, created: now, kind: "assistant", can_write: true});
    if (path === "/tasks/" + id("7", 1) + "/tools") return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const view = page.locator(".infra-view");
  const tabs = () => view.locator(".infra-state-tabs [role=tab]").allInnerTexts().then(texts => texts.map(text => text.replace(/[●○▲◆]/g, "").replace(/\s+/g, " ").trim()));
  const pane = name => view.locator(".infra-panes button").filter({hasText: new RegExp("^" + name + "$")}).click();
  const last = () => calls[calls.length - 1];

  await page.setViewportSize({width: 1440, height: 900});
  // The three buttons that are only a text send its name and the identifiers it is about; „Beheben“ follows below.
  const ordered = () => { const {idempotency_key, ...body} = calls.filter(call => call.path === "/infrastructure/tasks").at(-1).input; return JSON.stringify(body); };
  await page.goto(origin + "/?app=infrastructure");
  await page.getByRole("button", {name: "Alle Systeme patchen · nacheinander"}).click();
  await page.waitForTimeout(200);
  assert(ordered() === JSON.stringify({order: "alle-patchen", systems: systems.filter(row => row.level === "confirm").map(row => row.id)}), "Patching names the systems on „mit Erlaubnis ändern“: " + ordered());
  // A reload leaves the task of the Lumen column behind.
  await page.goto(origin + "/?app=infrastructure");
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "pve-01", exact: true}).click();
  await view.getByRole("button", {name: "Neu einlesen"}).click();
  await page.waitForTimeout(200);
  assert(ordered() === JSON.stringify({order: "bestand-einlesen", systems: [pve.id]}), "Reading in names the system: " + ordered());
  await page.goto(origin + "/?app=infrastructure");
  await page.locator(".infra-strip").waitFor();
  await page.evaluate(() => { document.documentElement.dataset.theme = "atelier"; });
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  // The inventory lists the three states per component; an entered system opens its page.
  assert((await view.locator(".infra-stock thead th").allInnerTexts()).map(text => text.trim()).join() === ",Name,Betrieb,Stabilität,Performance,Sicherheit,Aktionen",
    "The inventory has a column per state: " + (await view.locator(".infra-stock thead th").allInnerTexts()).join());
  await view.getByRole("button", {name: "pve-01", exact: true}).click();
  await view.getByRole("heading", {name: "pve-01"}).waitFor();

  // The system: its head, the three states as tabs, the most urgent chosen, its findings with what fixes them.
  const head = await view.locator(".infra-headline").innerText();
  assert(head.includes("Virtualisierung · Keller, Schrank 1 · Hypervisor VE 9.1") && head.includes("Jetzt prüfen") && head.includes("Einstellungen"), "The head of the draft: " + head);
  assert((await tabs()).join("|") === "Stabilität In Ordnung Läuft seit 41 Tagen ohne Ausfall.|Performance Hinweis Arbeitsspeicher zu 86 % belegt.|Sicherheit Wichtig 3 Sicherheitsupdates offen, das älteste seit 12 Tagen.", "Three states: " + (await tabs()).join("|"));
  assert(await view.locator("[role=tab][aria-selected=true]").innerText().then(text => text.startsWith("Sicherheit")), "The most urgent state is shown first");
  const panel = view.locator(".infra-state-panel");
  assert((await panel.innerText()).includes("Offene Updates") && (await panel.innerText()).includes("Maßstab: " + standard.security), "Readings and the standard: " + await panel.innerText());
  assert(await panel.locator(".infra-finding").count() === 3 && await panel.getByRole("button", {name: "Plan ansehen …"}).count() === 1 && await panel.getByRole("button", {name: "Beheben …"}).count() === 1,
    "A finding carries what fixes it: " + await panel.innerText());
  assert(await page.evaluate(() => !document.querySelector(".infra-view b")), "Recorded text stays plain text");
  // The parts beneath it with the same columns and actions as in the inventory, then storage, tasks and the latest changes.
  assert((await view.locator(".infra-stock thead th").allInnerTexts()).map(text => text.trim()).join() === ",Name,Betrieb,Stabilität,Performance,Sicherheit,Aktionen", "The parts with their three states");
  assert(await view.locator(".infra-stock tbody tr").count() === 4 && await view.locator(".infra-find").count() === 0, "The parts of this system, without the inventory's search");
  const three = await view.locator(".infra-three").innerText();
  assert(three.includes("Speicher") && three.includes("tank") && three.includes("1,4 von 3,6 TiB") && three.includes("Aufgaben") && three.includes("Bereitstellen") && three.includes("Entwurf")
    && three.includes("Letzte Änderungen") && three.includes("Neu starten: web-01"), "Storage, tasks and the latest changes: " + three);
  assert(await view.getByRole("button", {name: "System entfernen"}).count() === 0 && !(await view.innerText()).includes("Host-Schlüssel"), "The access is in the settings, not on the page");
  const loose = await view.locator(".infra-more").filter({hasText: "Aus einer Prüfung vor den drei Zuständen"}).innerText();
  assert(loose.includes("Älterer Befund ohne Zuordnung."), "A finding from before the three states is shown apart until the next check");
  await shot("system");
  // „Letzte Änderungen“ says what ran without asking. A step that ran with a yes and passed its check can be allowed to,
  // in a dialog of its own with the exact line and its limit; not as a box in the yes.
  const recent = view.locator("section").filter({has: page.getByRole("heading", {name: "Letzte Änderungen"})});
  assert((await recent.innerText()).includes("Steuern: vmctl start mail") && (await recent.innerText()).includes("fehlgeschlagen · ohne Rückfrage"), "A run without asking: " + await recent.innerText());
  await recent.getByRole("button", {name: /Neu starten: web-01/}).click();
  const change = page.locator("dialog.infra-dialog");
  await change.getByRole("button", {name: "Künftig ohne Rückfrage …"}).click();
  await change.getByRole("heading", {name: "Künftig ohne Rückfrage?"}).waitFor();
  const asked = await change.innerText();
  for (const said of ["pve-01 · web-01 · aus der freigegebenen Aufgabe „Steuern“", "vmctl reboot web-01", "Höchstens einmal je Stunde. Danach Nachprüfung und Mitteilung an dich.",
    "Löschen, Bereitstellen und Zurücksetzen gehen nie ohne Rückfrage.",
    "Das gilt auch in deinen Gesprächen, in Routinen und in Aufträgen, die Lumen selbst beginnt."]) assert(asked.includes(said), `The dialog says „${said}“: ` + asked);
  assert(!asked.includes("in einem Gespräch"), "No promise for any conversation: " + asked);
  assert(!asked.includes("vmctl state web-01"), "Only the changing line is allowed");
  await shot("ohne-rueckfrage");
  await change.getByRole("button", {name: "Erlauben"}).click();
  await change.waitFor({state: "detached"});
  await page.locator(".infra-said").filter({hasText: "Erlaubt."}).waitFor();
  assert(JSON.stringify(last().input) === JSON.stringify({proposal_id: done.id, line: "vmctl reboot web-01", hash: "d".repeat(64)}), "The person allows exactly the line shown: " + JSON.stringify(last()));
  await recent.getByRole("button", {name: /Neu starten: web-01/}).click();
  await change.getByRole("button", {name: "Schließen"}).waitFor();
  assert(await change.getByRole("button", {name: "Künftig ohne Rückfrage …"}).count() === 0, "An allowed line is not offered again");
  await change.getByRole("button", {name: "Schließen"}).click();
  await change.waitFor({state: "detached"});
  await recent.getByRole("button", {name: /vmctl start mail/}).click();
  assert((await change.innerText()).includes("ohne Rückfrage") && await change.getByRole("button", {name: "Künftig ohne Rückfrage …"}).count() === 0, "A run without asking is no yes to allow");
  await change.getByRole("button", {name: "Schließen"}).click();
  await change.waitFor({state: "detached"});
  // Arrow keys move along the tabs.
  await view.locator("[role=tab][aria-selected=true]").focus();
  await page.keyboard.press("ArrowLeft");
  assert(await view.locator("[role=tab][aria-selected=true]").innerText().then(text => text.startsWith("Performance")), "Arrow keys choose the next state");

  // A plan for a finding: saving first, the change, the check afterwards; one yes.
  await view.locator("[role=tab]").filter({hasText: /^Sicherheit/}).click();
  await panel.getByRole("button", {name: "Plan ansehen …"}).click();
  const sheet = page.locator("dialog.infra-dialog");
  await sheet.waitFor();
  assert((await sheet.locator(".infra-kind").allInnerTexts()).join("|") === "sichert|ändert|liest nur", "The plan's steps: " + (await sheet.locator(".infra-kind").allInnerTexts()).join("|"));
  await shot("plan");
  await sheet.getByRole("button", {name: "Schließen"}).click();
  await sheet.waitFor({state: "detached"});
  await panel.getByRole("button", {name: "Beheben …"}).click();
  await page.waitForTimeout(200);
  assert(ordered() === JSON.stringify({order: "befund-beheben", systems: [pve.id], finding: id("3", 2)}), "Fixing asks Lumen for a plan for that finding: " + ordered());

  // A part beneath the system: its own page, the same three states, its security unknown until it is entered itself.
  await view.locator(".infra-stock").getByRole("button", {name: "datenbank", exact: true}).click();
  await view.getByRole("heading", {name: "datenbank"}).waitFor();
  assert((await view.locator(".infra-crumb").innerText()).replace(/\s+/g, " ") === "Bestand › pve-01 › datenbank", "The path to the part");
  assert((await tabs()).join("|").startsWith("Stabilität In Ordnung") && (await tabs())[2].startsWith("Sicherheit Unbekannt"), "A part's three states: " + (await tabs()).join("|"));
  assert(await view.locator("[role=tab][aria-selected=true]").innerText().then(text => text.startsWith("Performance")), "The part's most urgent state is shown first");
  assert((await view.locator(".infra-headline").innerText()).includes("Stoppen") && (await panel.innerText()).includes("Maßstab von pve-01"), "Actions at the part and the standard of its system");
  await view.locator("[role=tab]").filter({hasText: /^Sicherheit/}).click();
  assert((await panel.innerText()).includes("Lumen kennt datenbank nur über pve-01") && await panel.getByRole("button", {name: "Als System erfassen …"}).count() === 1, "Unknown is a real state: " + await panel.innerText());
  await shot("baustein");
  // A part that is also entered as a system takes that system's security.
  await view.locator(".infra-crumb").getByRole("button", {name: "pve-01"}).click();
  await view.locator(".infra-stock").getByRole("button", {name: "mail", exact: true}).click();
  await view.getByRole("heading", {name: "mail"}).waitFor();
  await view.locator("[role=tab]").filter({hasText: /^Sicherheit/}).click();
  assert((await tabs())[2].startsWith("Sicherheit In Ordnung") && await panel.getByRole("button", {name: "mail ansehen"}).count() === 1, "Security from the entered system of the same name");
  // A stopped part has nothing measured.
  await view.locator(".infra-crumb").getByRole("button", {name: "pve-01"}).click();
  await view.locator(".infra-stock").getByRole("button", {name: "test", exact: true}).click();
  await view.getByRole("heading", {name: "test"}).waitFor();
  assert((await tabs())[1].startsWith("Performance Unbekannt Gestoppt."), "Stopped is not measured: " + (await tabs())[1]);
  await view.locator(".infra-crumb").getByRole("button", {name: "pve-01"}).click();

  // The settings: five areas. Access first: every change of it is checked by a login before it counts.
  await view.getByRole("button", {name: "Einstellungen"}).click();
  await view.getByRole("heading", {name: "Zugang"}).waitFor();
  assert((await view.locator(".infra-panes button").allInnerTexts()).join() === "Zugang,Was Lumen darf,Prüfung,Allgemein,Entfernen", "Five areas");
  const access = await view.locator(".infra-pane").innerText();
  assert(access.includes("lumen@192.168.120.11:22") && access.includes("lumen-infra-3d3b") && access.includes("SHA256:SyntheticHostKeyOld") && access.includes("Erreicht in 41 ms"), "The access: " + access);
  await shot("einstellungen-zugang");
  await view.getByRole("button", {name: "Ändern"}).click();
  await view.getByLabel("Adresse").fill("192.168.120.12");
  await view.getByRole("button", {name: "Speichern und prüfen"}).click();
  await page.locator(".infra-said").filter({hasText: "Gespeichert und geprüft."}).waitFor();
  const moved = calls.filter(call => call.path.endsWith("/access")).map(call => call.input);
  assert(moved[0].step === "address" && moved[0].hostname === "192.168.120.12" && moved[0].port === 22 && moved[1].step === "confirm" && moved[1].access === "infra-" + "a".repeat(24)
    && moved[1].fingerprint === "SHA256:SyntheticHostKeyOld", "A new address counts only after the login with it: " + JSON.stringify(moved));
  await view.getByRole("button", {name: "Schlüssel erneuern …"}).click();
  const keyed = await view.locator(".infra-sub").innerText();
  assert(keyed.includes("ssh-ed25519 AAAAC3SyntheticNew lumen-infra-9f2c") && keyed.includes("erst dann löscht es den alten") && await view.getByRole("button", {name: "Befehl kopieren"}).count() === 1, "A new key to enter: " + keyed);
  await shot("einstellungen-schluessel");
  await view.getByRole("button", {name: "Eingetragen, jetzt prüfen"}).click();
  await page.locator(".infra-said").filter({hasText: "Neuer Schlüssel angenommen"}).waitFor();
  assert(JSON.stringify(last().input) === JSON.stringify({step: "confirm", access: "infra-" + "b".repeat(24), fingerprint: "SHA256:SyntheticHostKeyOld"}), "The new key is taken after its check: " + JSON.stringify(last()));
  await view.getByRole("button", {name: "Neu festhalten …"}).click();
  assert((await view.locator(".infra-sub").innerText()).includes("SHA256:SyntheticHostKeyNew"), "The host key the system shows now, to compare");
  const before = calls.length;
  await view.getByRole("button", {name: "Abbrechen"}).click();
  assert(calls.length === before, "Without the person's comparison nothing is taken");
  await view.getByRole("button", {name: "Neu festhalten …"}).click();
  await view.getByRole("button", {name: "Stimmt überein, übernehmen"}).click();
  await page.locator(".infra-said").filter({hasText: "Host-Schlüssel neu festgehalten"}).waitFor();
  assert(last().input.fingerprint === "SHA256:SyntheticHostKeyNew" && last().input.step === "confirm", "The compared host key is taken");
  await view.getByRole("button", {name: "Zugang prüfen"}).click();
  await view.getByText("Erreicht in 38 ms").waitFor();
  await view.getByRole("button", {name: "Sperren"}).click();
  await view.getByRole("button", {name: "Entsperren"}).waitFor();
  assert(last().path.endsWith("/lock") && last().input.locked === true, "Locking the access");
  await view.getByRole("button", {name: "Entsperren"}).click();
  await view.getByRole("button", {name: "Sperren"}).waitFor();

  await pane("Was Lumen darf");
  await view.getByRole("heading", {name: "Was Lumen darf"}).waitFor();
  assert(await view.getByRole("radio", {name: /Mit Erlaubnis ändern/}).isChecked(), "Two levels");
  // „Ohne Rückfrage“: the lines the person allowed, each with its limit; a resting one is allowed again, any is taken back.
  const unaskedRows = view.locator(".infra-pane .infra-set-row").filter({has: page.getByRole("button", {name: "Zurücknehmen"})});
  assert(await unaskedRows.count() === 2, "Two allowed lines");
  const resting = await unaskedRows.nth(0).innerText();
  assert(resting.includes("vmctl start mail") && resting.includes("Aufgabe „Steuern“ · mail.") && resting.includes("Ruht nach einem Lauf, der nicht gut ausging") && resting.includes("Zuletzt ohne Rückfrage"), "A resting line: " + resting);
  await unaskedRows.nth(0).getByRole("button", {name: "Wieder erlauben"}).click();
  await page.waitForTimeout(200);
  assert(last().path === `/infrastructure/allowances/${id("e", 1)}/renew` && !(await unaskedRows.nth(0).innerText()).includes("Ruht"), "Allowed again");
  assert((await unaskedRows.nth(1).innerText()).includes("vmctl reboot web-01") && (await view.locator(".infra-pane").innerText()).includes("Löschen, Bereitstellen und Zurücksetzen gehen nie ohne Rückfrage."), "The new one and the limit");
  assert((await view.locator(".infra-pane").innerText()).includes("Das gilt auch in deinen Gesprächen, in Routinen und in Aufträgen, die Lumen selbst beginnt."), "Where a line runs without asking");
  await shot("einstellungen-darf");
  await view.getByRole("radio", {name: /Nur lesen/}).click();
  await page.waitForTimeout(200);
  assert(last().path.endsWith("/level") && last().input.level === "read", "Read only");
  assert((await unaskedRows.nth(1).innerText()).includes("Ruht, solange das System auf „nur lesen“ steht."), "It rests while read only");
  for (const row of [id("e", 1), id("e", 2)]) {
    await unaskedRows.nth(0).getByRole("button", {name: "Zurücknehmen"}).click();
    await page.waitForTimeout(200);
    assert(last().method === "DELETE" && last().path === "/infrastructure/allowances/" + row, "Taken back: " + JSON.stringify(last()));
  }
  assert((await view.locator(".infra-pane").innerText()).includes("Nichts. Jede Änderung braucht deine Erlaubnis."), "Nothing left: every change needs the permission");

  await pane("Prüfung");
  await view.getByRole("heading", {name: "Prüfung"}).waitFor();
  assert(await view.getByLabel("Wie oft Lumen nachsieht").inputValue() === "", "How often Lumen looks is a routine to make");
  // How the owner hears of a finding, in the product's words for delivery.
  const told = view.getByLabel("Mitteilung", {exact: true});
  assert(await told.inputValue() === "important" && (await told.locator("option").allInnerTexts()).join("|") ===
    "Wichtig zeitnah, Hinweise in der täglichen Zusammenfassung|Alles in der täglichen Zusammenfassung|Nur in Lumen", "Three ways: " + (await told.locator("option").allInnerTexts()).join("|"));
  await shot("einstellungen-pruefung");
  await told.selectOption("digest");
  await page.waitForTimeout(200);
  assert(last().path === `/infrastructure/systems/${pve.id}/notify` && last().input.notify === "digest" && await told.inputValue() === "digest", "Everything in the daily summary");
  await view.getByLabel("Wie oft Lumen nachsieht").selectOption("weekly");
  await page.waitForTimeout(200);
  await view.getByRole("link", {name: "Unter Routinen"}).waitFor();
  const routine = calls.findLast(call => call.path === "/routines").input;
  assert(routine.name === "Zustand prüfen" && routine.cron === "0 7 * * 1" && routine.prompt.includes(`(Notiz ${id("8", 12)})`) && routine.prompt.includes("nur auf „pve-01“ aus") && !routine.prompt.includes("Zustand prüfen"),
    "A weekly routine for „Zustand prüfen“ of this system: " + JSON.stringify(routine));
  await view.locator(".infra-set-row").filter({hasText: "Performance"}).getByRole("button", {name: "Ändern"}).click();
  await view.getByLabel("Maßstab für Performance").fill("Hinweis ab 80 % Arbeitsspeicher.");
  await view.getByRole("button", {name: "Speichern", exact: true}).click();
  await page.locator(".infra-said").filter({hasText: "Gilt ab der nächsten Prüfung."}).waitFor();
  assert(JSON.stringify(last().input) === JSON.stringify({aspect: "performance", text: "Hinweis ab 80 % Arbeitsspeicher."}), "The standard in the owner's words");

  await pane("Allgemein");
  await view.getByRole("heading", {name: "Allgemein"}).waitFor();
  const general = await view.locator(".infra-pane").innerText();
  assert(general.includes("Name: pve-01") && general.includes("Hypervisor VE 9.1") && general.includes("Notiz „pve-01“"), "Name, place, kind, product, note: " + general);
  await shot("einstellungen-allgemein");
  await view.getByLabel("Standort").fill("Keller, Schrank 3");
  await view.getByRole("button", {name: "Speichern", exact: true}).click();
  await page.waitForTimeout(200);
  assert(last().path.endsWith("/general") && last().input.location === "Keller, Schrank 3" && last().input.kind === "virtualization", "Place and kind");

  await pane("Entfernen");
  await view.getByRole("heading", {name: "Entfernen"}).waitFor();
  const remove = view.getByRole("button", {name: "System entfernen"});
  assert(await remove.isDisabled(), "Removing needs the name typed");
  await view.getByLabel("Zum Bestätigen den Namen eintippen").fill("pve-0");
  assert(await remove.isDisabled(), "Only the exact name");
  await shot("einstellungen-entfernen");

  // A web system: its service access and the certificate held anew only after comparing it.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "fw-01", exact: true}).click();
  // What Lumen recognised stands there, and what is still missing; nobody is asked to name the product.
  const known = await view.locator(".infra-lead").filter({hasText: "Erkannt"}).innerText();
  assert(known === "Erkannt: Konsole OS 4.3. Noch liest keine freigegebene Aufgabe den Zustand; was fehlt, sagt die letzte Prüfung."
    && !(await view.getByRole("button", {name: "Produkt nennen"}).count()), "A recognised web system: " + known);
  await view.locator(".infra-lead").filter({hasText: "Erkannt"}).scrollIntoViewIfNeeded();
  const themed = await page.evaluate(() => document.documentElement.dataset.theme);
  for (const theme of ["glass", "graphite", "atelier", "midnight"]) {
    await page.evaluate(name => { document.documentElement.dataset.theme = name; }, theme);
    await shot("web-erkannt-" + theme);
  }
  await page.evaluate(name => { if (name) document.documentElement.dataset.theme = name; else delete document.documentElement.dataset.theme; }, themed);
  await page.setViewportSize({width: 390, height: 844});
  await page.locator(".infra-side").getByRole("button", {name: "Schließen"}).click();
  await view.locator(".infra-lead").filter({hasText: "Erkannt"}).scrollIntoViewIfNeeded();
  await shot("web-erkannt-schmal");
  await page.setViewportSize({width: 1440, height: 900});
  await view.getByRole("button", {name: "Einstellungen"}).click();
  const web = await view.locator(".infra-pane").innerText();
  assert(web.includes("Dienstzugang „Lesekonto fw-01“") && web.includes("AB:AB:AB") && web.includes("In den Dienstzugängen ändern"), "A web system's access: " + web);
  await view.getByRole("button", {name: "Neu festhalten …"}).click();
  assert((await view.locator(".infra-sub").innerText()).includes("CD:CD:CD"), "The certificate the system shows now");
  await view.getByRole("button", {name: "Stimmt überein, übernehmen"}).click();
  await page.waitForTimeout(200);
  assert(JSON.stringify(last().input) === JSON.stringify({step: "pin", fingerprint: "sha256:" + "cd".repeat(32)}), "The compared certificate is held");
  // The button leads to the access itself, opened for changing in the settings.
  await view.getByRole("link", {name: "In den Dienstzugängen ändern"}).click();
  await page.locator("form.service-form").getByRole("heading", {name: "Dienstzugang ändern: Lesekonto fw-01"}).waitFor();
  assert(new URL(page.url()).searchParams.get("connection") === fw.service_id, "The link names the access: " + page.url());
  await page.goto(origin + "/?app=infrastructure");

  // A system from before the one collection: a short note and „Neu einrichten“, nothing else to do.
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "alt-01", exact: true}).click();
  await view.locator(".infra-notice").filter({hasText: "Neu einrichten"}).waitFor();
  await shot("altes-system");
  await view.getByRole("button", {name: "Neu einrichten"}).click();
  await page.waitForTimeout(200);
  assert(last().path.endsWith("/renew"), "Set up again in place");

  // Narrow: the tabs stack, the settings' areas wrap, nothing is cut off sideways.
  await page.setViewportSize({width: 390, height: 844});
  // The Lumen column is a sheet there; it may be open since „Beheben“ asked Lumen.
  const closing = page.locator(".infra-side").getByRole("button", {name: "Schließen"});
  if (await closing.isVisible()) await closing.click();
  await page.locator(".infra-tabs button").filter({hasText: /^Bestand/}).click();
  await view.getByRole("button", {name: "pve-01", exact: true}).click();
  await view.getByRole("heading", {name: "pve-01"}).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling of the page");
  await shot("schmal");
  // The settings narrow: the long choice of „Mitteilung“ stays within the page.
  await view.getByRole("button", {name: "Einstellungen", exact: true}).click();
  await pane("Prüfung");
  await view.getByLabel("Mitteilung", {exact: true}).scrollIntoViewIfNeeded();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "No sideways scrolling in the settings");
  await shot("schmal-pruefung");
  await page.setViewportSize({width: 1440, height: 900});
  // The link a system's note in Notes has to one of its tasks: the system opens with that task, also after a reload.
  await page.goto(`${origin}/?app=infrastructure&system=${pve.id}&note=${steer.id}`);
  const linked = page.getByRole("dialog", {name: "Aufgabe: Steuern"});
  await linked.waitFor();
  assert((await linked.getByRole("link", {name: "In Notes öffnen"}).getAttribute("href")).includes(steer.id), "The task opens in Notes from there");
  await page.reload();
  await linked.waitFor();
  return "ok";
}
