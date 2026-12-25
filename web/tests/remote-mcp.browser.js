async (page) => {
  const checks = [], base = "http://127.0.0.1:18689/tests/remote-mcp.html";
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  await page.goto(base);
  await page.getByText("Noch keine Remote-MCP-Verbindungen freigegeben.", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Verbindung hinzufügen", exact: true }).click();
  await page.getByRole("button", { name: "Andere Adresse eintragen", exact: true }).click();
  await page.getByLabel("Name", { exact: true }).fill("Lumen Synthetic MCP");
  await page.getByLabel("Geheimer Endpunkt", { exact: true }).fill("https://remote.test/private-path?key=synthetic-query");
  await page.getByLabel("Geheime Authentifizierungsheader (JSON, optional)", { exact: true }).fill('{"Authorization":"Bearer synthetic-secret"}');
  assert(!await page.getByLabel("Ich erlaube Lumen dauerhaft", { exact: false }).isChecked(), "all-tools consent preselected");
  await page.getByLabel("Ich erlaube Lumen dauerhaft", { exact: false }).check();
  await page.getByRole("button", { name: "Verbindung speichern", exact: true }).click();
  await page.waitForFunction(() => window.remoteFixture.bodies.length === 1);
  assert(await page.locator('input[type="password"]').evaluateAll(nodes => nodes.every(n => n.value === "")), "submitted secrets remain in DOM");
  await page.evaluate(() => window.remoteFixture.release());
  await page.getByText("Lumen Synthetic MCP", { exact: true }).waitFor();
  assert(!await page.locator("body").textContent().then(t => t.includes("private-path") || t.includes("synthetic-secret")), "overview secret leak");
  checks.push("all-tools consent never preselected; secret inputs cleared during network; overview redacted");
  for (const width of [1120, 390]) {
    await page.setViewportSize({ width, height: 980 });
    for (const theme of ["glass", "graphite", "atelier", "midnight"]) {
      await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
      await page.evaluate(() => document.fonts.ready);
      await page.getByRole("heading", { name: "Remote-MCP-Verbindungen", exact: true }).scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "horizontal overflow");
      await page.screenshot({ path: "ARTIFACT_ROOT/mcp-" + theme + "-" + width + ".png", fullPage: true });
      await page.getByRole("button", { name: "Bearbeiten", exact: true }).click();
      assert(await page.locator('input[type="password"]').evaluateAll(nodes => nodes.every(n => n.type === "password" && n.value === "")), "editor disclosed credentials");
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "editor horizontal overflow");
      assert(await page.locator(".remote-mcp .checkbox-label").evaluateAll(nodes => nodes.every(n => getComputedStyle(n).flexDirection === "row")), "checkbox lost inline label layout");
      await page.screenshot({ path: "ARTIFACT_ROOT/mcp-form-" + theme + "-" + width + ".png", fullPage: true });
      await page.getByRole("button", { name: "Abbrechen", exact: true }).click();
      checks.push(theme + "@" + width + ": visible metadata and no overflow");
    }
  }
  await page.getByRole("button", { name: "Bearbeiten", exact: true }).click();
  assert(await page.locator('input[type="password"]').evaluateAll(nodes => nodes.every(n => n.value === "")), "edit read back endpoint or headers");
  await page.getByLabel("Werkzeugzugriff aktivieren", { exact: true }).uncheck();
  await page.getByLabel("Ich erlaube Lumen dauerhaft", { exact: false }).check();
  await page.getByRole("button", { name: "Verbindung speichern", exact: true }).click();
  await page.waitForFunction(() => window.remoteFixture.bodies.length === 2);
  assert(await page.evaluate(() => { const b = window.remoteFixture.bodies[1]; return b.url === undefined && b.headers === undefined && b.revision === 1 && b.enabled === false; }), "edit overwrote or exposed saved secrets");
  await page.evaluate(() => window.remoteFixture.release());
  await page.getByText("Werkzeugzugriff deaktiviert", { exact: false }).waitFor();
  // Without the switch only the apps use the connection: it saves, says so, and offers no grants for runs.
  await page.getByRole("button", { name: "Bearbeiten", exact: true }).click();
  await page.getByLabel("Werkzeugzugriff aktivieren", { exact: true }).check();
  await page.getByLabel("Ich erlaube Lumen dauerhaft", { exact: false }).uncheck();
  await page.getByRole("button", { name: "Verbindung speichern", exact: true }).click();
  await page.waitForFunction(() => window.remoteFixture.bodies.length === 3);
  assert(await page.evaluate(() => window.remoteFixture.bodies[2].allow_tools === false), "switch not sent as off");
  await page.evaluate(() => window.remoteFixture.release());
  await page.getByText("Nur für deine Apps", { exact: false }).waitFor();
  assert(await page.getByRole("button", { name: "Projektfreigaben", exact: true }).count() === 0, "grants offered for a connection without tools");
  page.once("dialog", d => d.accept());
  await page.getByRole("button", { name: "Widerrufen", exact: true }).click();
  await page.getByText("Noch keine Remote-MCP-Verbindungen freigegeben.", { exact: true }).waitFor();
  checks.push("blank edit retains encrypted values by omission; disable and explicit revoke work");
  await page.evaluate(checks => window.remoteChecks = checks, checks);
  return checks;
}
