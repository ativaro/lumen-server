// Lumen Infrastructure, a check the model provider refuses for its limit (HTTP 429), against synthetic responses:
// while the run waits, for the engine or queued for later, the Lumen column says when it tries next and can stop it; a
// lasting refusal shows the fixed words and the provider's own words as a marked quote; afterwards the page says the
// check could not run, which is no finding.
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional, `seen` optional task rows
// ({waiting, refused, later}) as tests/test_provider_limit.py recorded them with the real engine.
async (page, screenshot, seen) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const limited = "Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an: zu viele Anfragen oder das Kontingent ist aufgebraucht. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen anderen Modellanbieter wählen.";
  const now = Date.now(), at = offset => new Date(now + offset).toISOString(), id = "70000000-0000-4000-8000-000000000001";
  const row = (state, provider, error = null) => ({id, title: "Infrastruktur", prompt: "", state, result: null, error, revision: 1, created: at(-60e3), kind: "assistant",
    can_write: true, engine_trace: {provider}});
  const rows = {
    waiting: row("running", {state: "waiting", until: at(4e3), quote: "Rate limit reached for requests. Please try again in 3s."}),
    queued: row("queued", {state: "waiting", until: at(26 * 3600e3), quote: "Overloaded."}),
    refused: row("failed", {state: "refused", quote: "You have reached your monthly usage limit. Key … was used."}, limited),
    later: row("failed", {state: "refused", until: at(7200e3), quote: "Too many requests: the quota resets in 2 hours."}, limited),
    ...(seen ?? {})};
  for (const name of Object.keys(rows)) rows[name] = {...rows[name], id};
  const system = {id: "10000000-0000-4000-8000-000000000001", name: "pve-01", kind: "virtualization", location: "Keller", groups: [], connection_id: null, tools_seen: null, reading: 0,
    changing: 0, access: "read_only", ssh: null, locked: false, level: "confirm", collection: "Infrastruktur", old: false, source: false, pin: null, product: "",
    standard: {}, states: {}, access_check: null, notes: [], approved: 0, notify: "important", without_asking: []};
  let shown = rows.waiting, last = {task_id: id, state: "running", started: at(-60e3), checked: at(-86400e3)};
  const state = () => ({access: "read_only", systems: [system], findings: [], log: [], proposals: [], stopped: false, objects: [], connections: [], services: [],
    intro: {title: "Kennenlernen", hash: "c".repeat(64), purpose: "", commands: []}, can_add_ssh: true, admin: false, ranges: [], inventory: [], deadlines: [],
    checked: last.checked, last_run: last, metrics: [], thresholds: [], incidents: [], events: [], desired: [], desired_results: [], advisories: [], wishes: [], standing: [], wake_groups: []});
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({status: 200, json});
    if (path === "/events/stream") return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Infra QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/infrastructure") return send(state());
    if (path === "/tasks/" + id) return send(shown);
    if (path === "/tasks/" + id + "/tools") return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const side = page.locator(".infra-side");
  const text = () => side.innerText();
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=infrastructure");
  await page.locator(".provider-note").waitFor();
  let said = await text();
  assert(said.includes("Wartet auf das Modell. Nächster Versuch:") && said.includes("Der Modellanbieter schreibt:"), "The wait is not shown: " + said);
  assert(!said.includes("APIError") && !said.includes(limited), "A waiting run shows a failure");
  await shot("wartet");

  // Queued for later, a day ahead: the date with the time, and the person can stop it.
  shown = rows.queued;
  await side.getByText("Overloaded.", {exact: false}).waitFor({timeout: 5000});
  said = await text();
  assert(/Nächster Versuch: \d{1,2}\.\d{1,2}\.\d{2}/.test(said), "The next attempt a day ahead has no date: " + said);
  await side.getByRole("button", {name: "Stoppen"}).waitFor();
  assert(!said.includes("Lumen arbeitet"), "A run that waits for later claims to work: " + said);
  await shot("wartet-spaeter");
  // On a narrow screen the wait, which may take days, is still opened and stopped from the page.
  await page.setViewportSize({width: 390, height: 844});
  await page.getByRole("button", {name: "Mit Lumen besprechen"}).click();
  await side.getByRole("button", {name: "Stoppen"}).waitFor();
  await shot("wartet-spaeter-schmal");
  await side.getByRole("button", {name: "Schließen"}).click();
  await page.setViewportSize({width: 1440, height: 900});

  // The refusal stands: fixed words, the provider's words as a marked quote, never the old status line.
  shown = rows.refused;
  await side.getByText(limited).waitFor({timeout: 5000});
  said = await text();
  assert(said.includes("„" + rows.refused.engine_trace.provider.quote + "“") && !said.includes("APIError") && !said.includes("HTTP 429"), "The refusal reads wrong: " + said);
  assert(!said.includes("Wartet auf das Modell"), "A failed run still waits");
  await shot("abgelehnt");

  // A wait past the run's time: from when on, by the provider.
  shown = rows.later;
  await page.reload();
  await side.getByText("Laut Modellanbieter frühestens wieder ab", {exact: false}).waitFor();
  assert((await text()).includes(rows.later.engine_trace.provider.quote), "The later refusal has no quote");
  await shot("spaeter");

  // Her replacement model took over: one plain sentence says which model works and why, and no wait is claimed.
  shown = row("running", undefined);
  shown.engine_trace = {fallback: {active: true, why: "limit", model: "fixture-spare", from: "fixture-main"}};
  await page.reload();
  await side.getByText("Dein Ersatzmodell fixture-spare ist eingesprungen, weil fixture-main keine Anfragen annahm.").waitFor();
  assert(!(await text()).includes("Wartet auf das Modell"), "A run on the replacement still claims to wait");
  await shot("ersatz");

  // The task is finished and the main model did its end: that the replacement stood in stays said.
  shown = row("completed", undefined);
  shown.result = "Fertig.";
  shown.engine_trace = {fallback: {active: false, why: "limit", model: "fixture-spare", from: "fixture-main"},
    stood_in: {why: "limit", model: "fixture-spare", from: "fixture-main"}};
  await page.reload();
  await side.getByText("Dein Ersatzmodell fixture-spare ist eingesprungen, weil fixture-main keine Anfragen annahm.").waitFor();
  await shot("ersatz-fertig");

  // A model on her own computer: what stands in the way is Lumen's own sentence, not a provider's.
  const away = "Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ nach dem Haken für das KI-Modell.";
  shown = row("queued", {state: "waiting", until: at(120e3), quote: null, lumen: away});
  await page.reload();
  await side.getByText("Dein Rechner ist gerade nicht erreichbar.", {exact: false}).waitFor();
  said = await text();
  assert(/für das KI-Modell\. Nächster Versuch: \d/.test(said) && !/Anbieter|Tokenverbrauch/.test(said), "The wait for her computer reads wrong: " + said);
  await shot("pc-weg");

  // The next attempt runs and has not answered: it still waits, without a passed time and an old reason.
  shown = row("running", {state: "waiting"});
  await page.reload();
  await side.getByText("Wartet auf das Modell").waitFor();
  said = await text();
  assert(!/Nächster Versuch|schreibt/.test(said), "A wait without a next attempt reads wrong: " + said);

  // Afterwards the page says the last check could not run.
  last = {...last, state: "failed", refused: true};
  await page.reload();
  await side.getByText("konnte nicht laufen, weil der Modellanbieter abgelehnt hat", {exact: false}).waitFor();
  said = await text();
  assert(said.includes("Das ist kein Befund deiner Systeme."), "The check reads like a finding: " + said);
  const view = await page.locator(".infra-view").innerText();
  assert(!view.includes("Modellanbieter"), "The refusal shows up as part of the systems: " + view);
  await shot("pruefung");

  // A Code turn waits as every run does: the same sentence at its line, not the one for a turn behind another, and the
  // person can stop it.
  await page.goto(origin + "/tests/code-chat.html?waiting");
  await page.getByLabel("Sprache / Language").selectOption("de");
  const queued = page.locator(".cs-queued");
  await queued.locator(".provider-note").waitFor();
  said = await queued.innerText();
  assert(said.includes("Wartet auf das Modell. Nächster Versuch:") && said.includes("Rate limit reached for requests."), "The waiting Code turn does not say so: " + said);
  assert(await queued.getByText("Wartet auf den laufenden Schritt", {exact: true}).count() === 1 && await page.locator(".provider-note").count() === 1, "Only the turn behind it waits for a step");
  await page.getByRole("button", {name: "Stoppen", exact: true}).waitFor();
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "Clipped at " + width);
    await shot("code-wartet-" + width);
  }
  await page.getByRole("button", {name: "Stoppen", exact: true}).click();
  await page.locator(".provider-note").waitFor({state: "detached"});
  return "ok";
};
