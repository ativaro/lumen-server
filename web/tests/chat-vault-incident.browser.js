// Run against a disposable real server. Start in the open test chat as the owner of a new
// personal vault, with one other member, a configured storage target and a managed system.
async (page, { message, text, system, chatName, passphrase, screenshot }) => {
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(new URL(page.url()).origin)) throw Error("Disposable loopback server required");
  const check = (value, what) => { if (!value) throw Error(what); };
  const source = page.locator(`[data-message="${message}"]`);
  const dialog = page.getByRole("dialog", { name: "Daraus anlegen" });
  async function menu(kind) {
    await source.locator(".ch-more").click();
    await page.getByRole("button", { name: "Daraus anlegen", exact: true }).click();
    await dialog.getByLabel("Was").selectOption(kind);
  }
  async function back() {
    const places = page.locator(".lk-in").filter({ hasText: "daraus entstanden" });
    if (!await places.locator("details").evaluate(e => e.open)) await places.locator("summary").click();
    await places.getByRole("button").filter({ hasText: chatName }).click();
    await page.waitForFunction(id => document.activeElement?.getAttribute("data-message") === id, message);
  }

  let privateFieldSent = false, published = false;
  const checkUpload = request => {
    const data = request.postDataBuffer();
    if (data && ["Privater Titel", "Nur im Tresor geändert"].some(value => data.includes(value))) privateFieldSent = true;
    if (data && new URL(request.url()).pathname.startsWith("/api/vault/personal/versions/")
      && data.subarray(0, 8).toString("hex") === "03d9a29a67fb4bb5") published = true;
  };
  page.on("request", checkUpload);
  await menu("vault");
  await dialog.getByRole("button", { name: "Im Tresor öffnen" }).click();
  await page.getByLabel("Masterpassphrase").fill(passphrase);
  await page.getByLabel("Passphrase wiederholen").fill(passphrase);
  await page.getByRole("button", { name: "Tresor erstellen" }).click();
  const notes = page.getByRole("textbox", { name: "Notizen", exact: true });
  check(await notes.inputValue() === text, "The secure note begins with the source text");
  check(await page.getByLabel("Für Lumen nicht freigeben").isChecked(), "Sharing remains a separate choice");
  await notes.fill("Nur im Tresor geändert");
  await page.getByLabel("Titel", { exact: true }).fill("Privater Titel");
  await page.getByRole("button", { name: "Verschlüsselt speichern" }).click();
  await back();
  await source.getByRole("button", { name: /Tresor-Eintrag/ }).click();
  await page.getByLabel("Masterpassphrase").fill(passphrase);
  await page.getByRole("button", { name: "Entsperren", exact: true }).click();
  await page.getByRole("heading", { name: "Privater Titel" }).waitFor();
  check(await notes.inputValue() === "Nur im Tresor geändert", "The linked entry opens with the edited note");
  await back();

  page.off("request", checkUpload);
  check(published && !privateFieldSent, "Only encrypted vault data carries the edited fields");

  await menu("incident");
  const submit = dialog.getByRole("button", { name: "Melden" });
  check(await submit.isDisabled(), "Choose a system before reporting");
  await dialog.getByRole("combobox", { name: "System", exact: true }).selectOption(system);
  if (screenshot) await screenshot(page, "dialog");
  const size = page.viewportSize();
  await page.setViewportSize({ width: 390, height: 844 });
  check(await dialog.evaluate(e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().width <= innerWidth), "Narrow dialog fits");
  if (screenshot) await screenshot(page, "narrow");
  await page.setViewportSize(size);
  await submit.click();
  await source.getByRole("button", { name: /Chatmeldung/ }).click();
  await page.getByRole("heading", { name: /Störfall.*Chatmeldung/ }).waitFor();
  await back();
}
