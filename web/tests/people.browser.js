// Run on a loopback build with a fresh browser context. All API replies are synthetic.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  await page.unrouteAll({behavior: "wait"});
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const errors = [], requests = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => requests.push([request.method(), new URL(request.url()).pathname]));
  const names = ["Alex Beispiel", "Alina Demo", "Amir Muster", "Andrea Beispiel", "Bea Demo", "Ben Muster", "Chris Beispiel", "Clara Demo"];
  const people = Array.from({length: 201}, (_, i) => {
    const name = names[i] ?? (i === 69 ? names[0] : "Person " + (i + 1));
    const email = i < 8 ? name.toLowerCase().replace(" ", ".") : "p" + (i + 1);
    return {id: String(i + 1), name, email: email + "@lumen.invalid", admin: [2, 5, 13, 50].includes(i), active: i !== 5, version: 0, actions: i === 5 ? ["enable"] : i === 13 ? [] : ["role","disable","password"]};
  });
  let accounts = people.slice(0, 70), admin = true, status = 200, language = "de", hold;
  // Revoked with the next read of the list: what /me says turns with the refusal, not before it.
  let changes = [], conflict = false, revoke = false;
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    const params = new URL(route.request().url()).searchParams;
    if (route.request().method() !== "GET") {
      // Unlocking is only confirmed: the fixture's person stays locked for the checks below.
      if (path === "/api/people/6/enable" && route.request().postDataJSON().version === 0) return route.fulfill({json:{ok:true}});
      if (!admin || path !== "/api/people/1/role" || route.request().method() !== "POST") return route.abort();
      const body = route.request().postDataJSON();
      if (body.role !== "admin" || body.version !== 0 || conflict) return route.fulfill({status:409,json:{detail:"Conflict"}});
      people[0].admin = true;
      people[0].version++;
      changes.unshift({id:9,kind:"role",actor_id:"14",target_id:"1",old_admin:false,new_admin:true,created:new Date().toISOString()});
      return route.fulfill({json:{ok:true}});
    }
    if (path === "/api/people/history") {
      const items = changes.filter(c => c.id < Number(params.get("before") || 100));
      return route.fulfill({json:{items:items.slice(0,8),next:items.length > 8 ? items[7].id : null}});
    }
    if (path === "/api/events/stream") return route.fulfill({contentType:"text/event-stream", body:": fixture\n\n"});
    if (path === "/api/people") {
      await hold;
      if (revoke) { admin = false; revoke = false; }
      const code = admin ? status : 403;
      return route.fulfill({status: code, json: code === 200 ? accounts.slice(Number(params.get("after")), Number(params.get("after")) + 200) : {detail: "Synthetic failure"}});
    }
    const data = {
      "/api/me": {user: {...people[13], admin, csrf: "fixture"}},
      "/api/health": {worker:true},
      "/api/notifications": {items:[], next:null, unread:0},
      "/api/sync-preferences": {enabled:false, revision:0, profile:{language, appearance:"graphite"}},
    };
    return route.fulfill({json: data[path] ?? []});
  });
  await page.addInitScript(() => {
    const params = new URLSearchParams(location.search);
    localStorage.setItem("lumen-language", params.get("lang") || "de");
    localStorage.setItem("lumen-appearance", params.get("theme") || "graphite");
  });
  const url = origin + "/?app=settings&section=people";
  const shell = page.locator(".settings-layout");
  const button = name => shell.getByRole("button", {name, exact:true});
  const title = "Personen und Rollen";
  const search = shell.getByRole("searchbox", {name:"Name oder E-Mail suchen"});
  const role = shell.getByLabel("Nach Rolle filtern"), state = shell.getByLabel("Nach Status filtern");
  const rows = shell.getByRole("region", {name:/Personen und Rollen|People and roles/}).getByRole("listitem");
  const reads = () => requests.filter(([,path]) => path === "/api/people").length;
  async function allPages() {
    const seen = [];
    for (;;) {
      const addresses = await rows.locator("small").allTextContents();
      check(addresses.length && seen.length < accounts.length, "Empty or repeated page");
      seen.push(...addresses);
      if (seen.length >= accounts.length) break;
      await button("Weiter").press("Enter");
      await rows.first().and(page.locator(":focus")).waitFor();
    }
    check(seen.sort().join() === accounts.map(p => p.email).sort().join(), "Missing or duplicated account");
    check(await button("Weiter").isDisabled(), "Next still enabled");
    return seen.length;
  }
  await page.setViewportSize({width:1440, height:1040});
  await page.goto(origin + "/?app=settings");
  const accountRole = (await shell.locator(".settings-account").innerText()).split("·").pop().trim();
  await button("Verwaltung").click();
  await shell.locator(".settings-main").getByRole("button", {name:title, exact:true}).click();
  await shell.getByText("70 Konten · davon 3 aktive Verwalter", {exact:true}).waitFor();
  check(!await shell.getByText(/unvollständig/).count(), "Early limit warning");
  check(accountRole === "Verwalter", "Account role");
  const first = await allPages();
  await button("Zurück").click();
  await rows.first().and(page.locator(":focus")).waitFor();
  check(!(await rows.allInnerTexts()).join().includes(people[69].email), "Back did not change page");
  await search.fill("P70@LUMEN.INVALID");
  check(await rows.count() === 1 && (await rows.innerText()).includes(people[69].email), "Address search");
  await search.fill("alex beispiel");
  check(await rows.count() === 2, "Duplicate names");
  await search.fill("");
  await role.selectOption({label:"Verwalter"});
  await state.selectOption({label:"Aktiv"});
  check(await rows.count() === 3, "Active administrators");
  await state.selectOption({label:"Gesperrt"});
  check(await rows.count() === 1 && /Ben Muster.*Verwalter.*Gesperrt/s.test(await rows.innerText()), "Blocked administrator");
  await role.selectOption({label:"Mitglied"});
  await shell.getByText("Keine Person gefunden").waitFor();
  await button("Suche und Filter zurücksetzen").press("Enter");
  check(await search.evaluate(input => document.activeElement === input), "Reset lost focus");
  check(reads() === 1, "Filtering or paging refetched accounts");
  await button("Person einladen").click();
  await button("Einladung erstellen").waitFor();
  const settingsSearch = shell.getByLabel("Einstellungen durchsuchen");
  await settingsSearch.fill(title);
  await shell.getByRole("region", {name:"Suchergebnisse"}).getByRole("button", {name:/Personen und Rollen/}).waitFor();
  await settingsSearch.press("Escape");
  revoke = true;
  await shell.getByRole("navigation").getByRole("button", {name:"Verwaltung", exact:true}).click();
  await shell.locator(".settings-main").getByRole("button", {name:title, exact:true}).click();
  await shell.getByRole("heading", {name:title, exact:true}).waitFor({state:"detached"});
  check(!await shell.getByText(title, {exact:true}).count(), "Forbidden entry persisted");
  check(reads() === 2 && !await shell.getByText(people[0].email).count(), "Stale data after denial");
  admin = false;
  await page.goto(url);
  await button("Ich").waitFor();
  check(!await button("Verwaltung").count() && !await shell.getByText(title).count() && reads() === 2, "Member deep link");
  await shell.getByLabel("Einstellungen durchsuchen").fill(title);
  check(!await shell.getByText(title).count(), "Member search exposed page");
  const denied = await page.evaluate(async () => (await fetch("/api/people")).status);
  check(denied === 403, "Member fixture");
  admin = true;
  status = 500;
  let release;
  hold = new Promise(resolve => { release = resolve; });
  await page.goto(url);
  await shell.getByText("Personen werden geladen …").waitFor();
  release();
  await shell.getByRole("alert").filter({hasText:/geladen/}).waitFor();
  status = 200;
  accounts = [];
  await button("Neu laden").click();
  await shell.getByText("Keine Konten vorhanden.").waitFor();
  accounts = [people[0], people[5]];
  await page.reload();
  await shell.getByText("Kein aktiver Verwalter in dieser Liste.").waitFor();
  await shell.getByText("2 Konten · davon 0 aktive Verwalter").waitFor();
  accounts = [people[2]];
  await page.reload();
  await shell.getByText("1 Konto · davon 1 aktiver Verwalter").waitFor();
  accounts = people.slice(0, 199);
  await page.reload();
  await search.waitFor();
  check(!await shell.getByText(/unvollständig/).count(), "Warning at 199");
  accounts = people.slice(0, 200);
  await page.reload();
  await shell.getByText("200 Konten · davon 3 aktive Verwalter").waitFor();
  check(!await shell.getByText(/unvollständig/).count(), "Obsolete warning at 200");
  accounts = people;
  await page.reload();
  await shell.getByText("201 Konten · davon 3 aktive Verwalter").waitFor();
  const full = await allPages();
  await search.fill("p201@");
  check(await rows.count() === 1 && (await rows.innerText()).includes(people[200].email), "Search past 200");
  accounts = people.slice(0, 70);
  for (const theme of ["graphite", "glass", "atelier", "midnight"]) {
    await page.goto(url + "&theme=" + theme);
    await search.waitFor();
    await page.evaluate(() => document.fonts.ready);
    check(await page.locator("html").getAttribute("data-theme") === theme, "Wrong theme");
    for (const width of [1440, 390]) {
      await page.setViewportSize({width, height:width === 390 ? 844 : 1040});
      check(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll(".settings-main,li")].every(
        node => node.scrollWidth <= node.clientWidth + 1)), "Overflow " + theme + width);
      check(await search.evaluate(input =>
        input.getBoundingClientRect().left + parseFloat(getComputedStyle(input).paddingLeft) >
        input.closest("label").querySelector("svg").getBoundingClientRect().right
      ), "Search icon covers text at " + width);
      if (width === 1440) check(await button("Weiter").evaluate(button =>
        button.getBoundingClientRect().bottom <= button.closest(".settings-main").getBoundingClientRect().bottom
      ), "Pager clipped in reference viewport");
      await page.screenshot({path:"output/playwright/people-" + theme + "-" + width + ".png"});
    }
  }
  await shell.locator(".settings-main").getByRole("button", {name:"Verwaltung"}).first().click();
  await shell.getByRole("navigation").getByRole("button", {name:"Einladungen und System", exact:true}).click();
  await shell.locator(".settings-main").getByRole("button", {name:title, exact:true}).click();
  await search.waitFor();
  await button("Weiter").click();
  await rows.first().and(page.locator(":focus")).waitFor();
  language = "en";
  await page.goto(url + "&lang=en");
  await shell.getByRole("heading", {name:"People and roles"}).waitFor();
  await shell.getByRole("searchbox", {name:"Search name or email"}).fill("ben.muster");
  await shell.getByText("70 accounts · 3 active administrators").waitFor();
  check(/Ben Muster.*Administrator.*Locked/s.test(await rows.innerText()), "English role and status");
  await button("Change log").click();
  await shell.getByText("No changes yet.").waitFor();
  language = "de";
  await page.goto(url);
  await search.fill("p14@");
  check(!await rows.getByRole("button").count(), "Own actions");
  await search.fill("ben.muster");
  check(await rows.getByRole("button").count() === 1, "Blocked actions");
  await rows.getByRole("button", {name:/Entsperren/}).click();
  const unlock = page.getByRole("dialog");
  await unlock.getByText("Gesperrt → Aktiv").waitFor();
  const promised = await unlock.innerText();
  for (const part of ["Geplante Mails, die im Browser bestätigt wurden, werden gesendet",
    "Am iPhone oder in Lumen Desktop bestätigte muss die Person neu bestätigen."])
    check(promised.includes(part), "Unlocking says: " + part + "\n" + promised);
  for (const part of ["Ihre Routinen und Automationen laufen wieder.", "werden gesendet, auch wenn ihr Termin vorbei ist.",
    "Ihre Gastlinks gelten wieder, soweit sie nicht verfallen sind", "wer ihren Infrastruktur-Bestand mitbetreut, sieht ihn wieder"])
    check(promised.includes(part), "Unlocking also says: " + part + "\n" + promised);
  await page.screenshot({path:"output/playwright/unlock.png"});
  check(!requests.some(([method]) => method !== "GET"), "Write before unlocking was confirmed");
  await unlock.getByRole("button", {name:"Person entsperren"}).click();
  await shell.getByText("Ben Muster · Konto entsperrt").waitFor();
  await search.fill("alex.beispiel");
  const edit = rows.getByRole("button", {name:/Rolle ändern/});
  const dialog = page.getByRole("dialog");
  await edit.press("Enter");
  await dialog.getByText("Mitglied → Verwalter").waitFor();
  await dialog.press("Escape");
  await edit.and(page.locator(":focus")).waitFor();
  await rows.getByRole("button", {name:/Sperren/}).click();
  await dialog.getByRole("button", {name:"Abbrechen"}).click();
  check(requests.filter(([method]) => method !== "GET").length === 1, "Write before confirmation");
  changes = Array.from({length:8}, (_,i)=>({id:8-i,kind:"disable",actor_id:"14",target_id:"6",created:new Date().toISOString()}));
  await edit.click();
  await page.screenshot({path:"output/playwright/confirm.png"});
  await dialog.getByRole("button", {name:"Rolle ändern"}).click();
  await rows.filter({hasText:/Verwalter/}).first().waitFor();
  await button("Änderungsprotokoll").click();
  await shell.getByText("Mitglied → Verwalter").waitFor();
  await page.screenshot({path:"output/playwright/history.png"});
  await button("Weiter").click();
  await shell.getByText("Konto gesperrt", {exact:true}).waitFor();
  await button("Zurück").click();
  await shell.getByText("Mitglied → Verwalter").waitFor();
  await button("Personen").click();
  await search.fill("alex.beispiel");
  conflict = true;
  await edit.click();
  await dialog.getByRole("button", {name:"Rolle ändern"}).click();
  await button("Neu laden").waitFor();
  revoke = true;
  await button("Neu laden").click();
  await shell.getByRole("heading", {name:title, exact:true}).waitFor({state:"detached"});
  check(!await shell.getByText(people[0].email).count(), "Stale data after revocation");
  // The server refuses the list and still calls her an administrator: the page comes back once, then its message stands.
  admin = true; status = 403;
  const start = reads(), heading = shell.getByRole("heading", {name:title, exact:true});
  await page.goto(url);
  await page.waitForTimeout(1500);
  check(reads() - start === 2, "A refused list is read " + (reads() - start) + " times");
  await shell.getByRole("alert").filter({hasText:/geladen/}).waitFor();
  await button("Neu laden").click();
  await page.waitForTimeout(1500);
  check(reads() - start === 3 && await heading.count() === 1, "Trying again goes round: " + (reads() - start));
  // Then the role is really gone: the next refusal takes the page away.
  revoke = true;
  await button("Neu laden").click();
  await heading.waitFor({state:"detached"});
  const writes = requests.filter(([method]) => method !== "GET");
  check(writes.map(([m,p]) => m + " " + p).join() === "POST /api/people/6/enable,POST /api/people/1/role,POST /api/people/1/role", JSON.stringify(writes));
  check(!errors.length, errors.join("\n"));
  return {first, full, denied, reads:reads(), requests:requests.length, writes};
}
