// Settings → KI und Modelle, the token usage against synthetic responses: this month per provider and model, the months
// before it, short numbers with the exact ones one press away, the honest sentence, the empty state, and the way from a
// refused run (HTTP 429) to the overview. Playwright callback like the other *.browser.js files; `screenshot(name)` is
// optional, `theme(name)` sets the Panorama theme for pictures.
async (page, screenshot, theme) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const month = offset => { const d = new Date(); d.setUTCDate(1); d.setUTCMonth(d.getUTCMonth() + offset); return d.toISOString().slice(0, 7); };
  const row = (offset, provider, model, input, output, sessions = 4, measured = sessions) =>
    ({month: month(offset), provider, model, sessions, measured, input, output, reasoning: 1200, cache_read: 2400000, cache_write: 18000});
  const filled = {current: month(0), rows: [row(0, "opencode", "claude-fixture", 1234567, 45678, 12, 11), row(0, "ollama", "fixture-local", 9800, 760),
    row(-1, "opencode", "claude-fixture", 3456789, 98765), row(-2, "opencode", "claude-fixture", 230000, 8000), row(-5, "opencode", "fixture-old", 4000, 300)]};
  let usage = filled;
  const id = "70000000-0000-4000-8000-000000000001";
  const limited = "Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an: zu viele Anfragen oder das Kontingent ist aufgebraucht. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen anderen Modellanbieter wählen.";
  const refused = {id, title: "Gespräch", prompt: "Wie geht es?", state: "failed", result: null, error: limited, revision: 1, created: new Date().toISOString(), kind: "assistant",
    can_write: true, engine_trace: {provider: {state: "refused", quote: "You have reached your monthly usage limit."}}};
  const vision = {provider: "", base_url: "", model: "", has_key: false, configured: false};
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({status: 200, json});
    if (path === "/events/stream") return route.fulfill({contentType: "text/event-stream", body: ": fixture\n\n"});
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Token QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/provider") return send({provider: "opencode", model: "opencode/claude-fixture", vision, fallback: vision, live: {...vision, consent: false}, has_key: true, base_url: "", model_name: "Claude Fixture", verified_at: "2026-11-04T12:00:00Z", configured: true});
    if (path === "/token-usage") return send(usage);
    if (path === "/files-storage") return send({files: 3.2e9, application: 4.1e8, knowledge: 2e7, cache: 9e8, backups: 6e9, backups_complete: true});
    if (path === "/tasks/" + id) return send(refused);
    if (path === "/tasks/" + id + "/tools") return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  const section = page.locator("#tokenverbrauch");
  const shot = async name => { if (screenshot) { await page.waitForTimeout(300); await screenshot(name); } };
  const narrow = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=settings&section=provider");
  await section.getByRole("heading", {name: "Tokenverbrauch"}).waitFor();
  await section.getByText("claude-fixture").first().waitFor();
  // Firefox and Chromium use different apostrophes for the de-CH grouping separator.
  const [current, previous] = await page.evaluate(() => [1234567, 3456789].map(n => n.toLocaleString()));
  let said = await section.innerText();
  assert(said.includes("kein Kontostand und kein Preis") && said.includes("weiß nur dein Modellanbieter"), "The honest sentence is missing: " + said);
  assert(said.includes("Mio.") && !said.includes(current), "This month is not short: " + said);
  assert(said.includes("Gemessen bei 11 von 12 Läufen") && said.includes("Überlegungen"), "Sessions are missing: " + said);
  assert(said.includes("Vormonate") && (await section.locator("details.token-usage-month").count()) === 3, "Previous months are missing: " + said);
  const title = await section.locator("dd").first().getAttribute("title");
  assert(title === current, "The exact number is not reachable: " + title);
  await section.scrollIntoViewIfNeeded();
  if (theme) await theme("atelier");
  await shot("einstellungen-hell");
  if (theme) await theme("graphite");
  await shot("einstellungen-dunkel");
  const exact = section.getByRole("button", {name: "Genaue Zahlen"});
  await exact.click();
  assert(await exact.getAttribute("aria-pressed") === "true", "The exact switch is not pressed");
  await section.locator("details.token-usage-month summary").first().click();
  said = await section.innerText();
  assert(said.includes(current) && said.includes(previous), "Exact numbers are missing: " + said);
  await shot("einstellungen-genau");
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForTimeout(200);
  assert(await narrow(), "The narrow page scrolls sideways");
  await section.scrollIntoViewIfNeeded();
  await shot("einstellungen-schmal");

  // The comparison page of the same settings (Speicherbelegung), same theme and size.
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=settings&section=usage");
  await page.locator(".storage-breakdown").waitFor();
  await shot("vergleich-speicher-dunkel");

  // An account without runs.
  usage = {current: month(0), rows: []};
  await page.goto(origin + "/?app=settings&section=provider");
  await section.getByText("Noch kein Tokenverbrauch erfasst.", {exact: false}).waitFor();
  assert(!(await section.getByRole("button", {name: "Genaue Zahlen"}).count()), "The empty state offers exact numbers");
  await shot("einstellungen-leer");

  // From a refused run to the overview: the fixed words stay, the link leads there.
  usage = filled;
  await page.goto(origin + "/?app=tasks&task=" + id);
  const note = page.locator(".provider-note:visible").first();
  await note.waitFor();
  const link = note.getByRole("link", {name: "Tokenverbrauch ansehen"});
  assert(await link.getAttribute("href") === "/?app=settings&section=provider#tokenverbrauch", "The link points elsewhere");
  assert((await page.locator("body").innerText()).includes(limited), "The fixed words changed");
  await note.scrollIntoViewIfNeeded();
  await shot("ablehnung-weg");
  await link.click();
  await section.getByText("claude-fixture").first().waitFor();
  assert(await section.evaluate(element => { const box = element.getBoundingClientRect(); return box.top < window.innerHeight && box.bottom > 0; }), "The overview is not in view");
  return "token usage ok";
}
