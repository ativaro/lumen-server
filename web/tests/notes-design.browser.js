// Lumen Notes against synthetic responses: a calm page, open checklist items and "Mit Lumen besprechen".
// Playwright callback like the other *.browser.js files; `screenshot(name)` is optional.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const now = new Date().toISOString();
  let sequence = 0;
  const note = (title, collection, updated, body, extra = {}) => ({id: "50000000-0000-4000-8000-" + String(++sequence).padStart(12, "0"),
    can_write: true, title, body, revision: 1, confirmed: true, kind: "note", collection, ai_allowed: true, ai_override: null, updated, ...extra});
  const notes = [
    note("stefan day 2", "isa", now, "Erste Gedanken zum Tag\n\n- [ ] Rückruf vorbereiten\n- [ ] Unterlagen sortieren\n- [x] Termin bestätigen\n"),
    note("Neue Notiz", "isa", now, ""),
    note("2026-10-17", "Journal", "2026-11-12T09:00:00Z", "## Heute wichtig\n\n- [x] \n\n## Notizen\n\nhttps://example.org #blau\n"),
    note("fasDF", "", "2026-11-06T22:36:00Z", "Datum: 2026-11-06 · 23:36\n\n## Ergebnisse\n\n## Aufgaben\n\n- [ ] \n"),
    note("2026-10-25", "Journal", "2026-10-25T09:00:00Z", "## Heute wichtig\n\n- [ ] \n\n## Notizen\n\nKurzer Eintrag\n"),
    note("2026-10-21", "Journal", "2026-10-21T09:00:00Z", "## Heute wichtig\n\n- [ ] Einkauf planen\n- [x] Sicherung prüfen\n\n## Notizen\n", {ai_allowed: false, ai_override: false}),
    note("2026-10-20", "Journal", "2026-10-20T09:00:00Z", "## Heute wichtig\n\n- [ ] Fotos sortieren\n\n## Notizen\n"),
  ];
  const folders = new Set(["isa", "Journal", "Leer", "Planung/Arbeitszimmer/Beleuchtung und Möbel für den Abend"]);
  const rules = [{collection: "Journal", allowed: true, edit_notes: false, revision: 1}];
  // The fixture mirrors the server's reading (rust/src/note_checklist.rs) for these plain bodies only.
  const checklist = body => {
    const items = body.split("\n").map((line, index) => ({line: index, match: /^- \[( |x)\] +(\S.*)$/.exec(line)})).filter(item => item.match);
    const open = items.filter(item => item.match[1] === " ").map(item => ({line: item.line, text: item.match[2].trim()}));
    return {done: items.length - open.length, total: items.length, open};
  };
  const shown = row => ({...row, tags: [...row.body.matchAll(/#([\w/-]+)/g)].map(match => match[1]), checklist: checklist(row.body)});
  const calls = [], tasks = new Map(), proposals = new Map();
  let delay = 0, dialogs = 0;
  page.on("dialog", dialog => { dialogs++; void dialog.accept(); });
  await page.unroute("**/api/**");
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method();
    const send = (json, status = 200) => route.fulfill({status, json});
    const input = method === "GET" || method === "DELETE" ? null : request.postDataJSON();
    if (method !== "GET") calls.push({method, path, input});
    const found = id => notes.find(row => row.id === id);
    const change = row => { row.revision++; row.updated = new Date().toISOString(); return shown(row); };
    if (path === "/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Notes QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/documents" && method === "GET") {
      const kind = url.searchParams.get("kind"), collection = url.searchParams.get("collection"), q = (url.searchParams.get("q") || "").toLowerCase();
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      if (kind === "memory") return send([{...note("Bevorzugte Sprache", "", now, "Antworten auf Deutsch."), kind: "memory", memory_meta: {kind: "preference"}}]);
      return send(notes.filter(row => (collection === null || row.collection === collection) && (row.title + row.body).toLowerCase().includes(q))
        .sort((a, b) => b.updated.localeCompare(a.updated)).map(shown));
    }
    if (path === "/documents" && method === "POST") { const row = note(input.title, input.collection || "", new Date().toISOString(), input.body || ""); notes.push(row); return send(shown(row)); }
    if (path === "/chats/linked") return send({places: [], chats: [], names: {}});
    if (path === "/notes/daily") {
      let row = notes.find(item => item.title === input.day && item.collection === "Journal");
      if (!row) { row = note(input.day, "Journal", new Date().toISOString(), "# " + input.day + "\n\n## Heute wichtig\n\n- [ ] \n\n## Notizen\n\n"); notes.push(row); }
      folders.add("Journal"); return send(shown(row));
    }
    const checked = /^\/notes\/([^/]+)\/checklist$/.exec(path);
    if (checked) {
      const row = found(checked[1]);
      if (row.revision !== input.revision) return send({detail: "Inzwischen geändert. Bitte den aktuellen Stand laden."}, 409);
      const lines = row.body.split("\n");
      assert(/^- \[[ x]\] \S/.test(lines[input.line]), "Ticked line must be a checklist item with text");
      lines[input.line] = lines[input.line].replace(/^- \[[ x]\]/, input.done ? "- [x]" : "- [ ]"); row.body = lines.join("\n");
      return send(change(row));
    }
    if (path.endsWith("/connections")) return send([]);
    const single = /^\/documents\/([^/]+)$/.exec(path);
    if (single && method === "GET") return found(single[1]) ? send(shown(found(single[1]))) : send({detail: "Eintrag nicht gefunden."}, 404);
    if (single && method === "PATCH") {
      const row = found(single[1]);
      assert(!("ai_allowed" in input) && !("checklist" in input), "Save must leave derived fields to the server");
      // Only what changed is named; the server keeps the rest.
      if (row.revision !== input.revision) return send({detail: "Inzwischen geändert. Bitte den aktuellen Stand laden."}, 409);
      Object.assign(row, Object.fromEntries(["title", "body", "collection", "ai_override"].filter(key => key in input).map(key => [key, input[key]])));
      row.ai_allowed = row.ai_override ?? (rules.find(rule => rule.collection === row.collection)?.allowed ?? true);
      folders.add(row.collection); return send(change(row));
    }
    if (single && method === "DELETE") { notes.splice(notes.indexOf(found(single[1])), 1); return send({ok: true}); }
    if (path === "/note-collections" && method === "GET")
      return send([...new Set(["", ...folders, ...notes.map(row => row.collection)])].sort().map(name => ({name, count: notes.filter(row => row.collection === name).length, can_write: true})));
    if (path === "/note-collections" && method === "POST") { folders.add(input.collection); return send({name: input.collection}); }
    if (path === "/note-collections" && method === "PATCH") {
      folders.delete(input.collection); folders.add(input.target);
      for (const row of notes) if (row.collection === input.collection) row.collection = input.target;
      return send({name: input.target});
    }
    if (path === "/note-collections" && method === "DELETE") { folders.delete(input?.collection ?? request.postDataJSON().collection); return send({ok: true}); }
    if (path === "/knowledge-permissions" && method === "GET") return send(rules);
    if (path === "/knowledge-permissions" && method === "PUT") {
      const rule = rules.find(row => row.collection === input.collection) ?? rules[rules.push({collection: input.collection, revision: 0}) - 1];
      Object.assign(rule, {allowed: input.allowed, edit_notes: input.edit_notes, revision: rule.revision + 1}); return send(rule);
    }
    if (path === "/note-drafts/tags") return send({body: input.body, tags: [...input.body.matchAll(/#([\w/-]+)/g)].map(match => match[1])});
    if (path === "/note-templates") return send([{key: "project", title: "Projekt", id: null, revision: null}]);
    // A conversation task: the fixture plays the engine, the page only shows what the server reports.
    if (path === "/tasks" && method === "POST") {
      const source = found(input.attachments[0].id), id = "70000000-0000-4000-8000-" + String(tasks.size + 1).padStart(12, "0");
      // The first run asks her one step before it goes on.
      const task = {id, title: "Notiz", prompt: input.prompt, state: tasks.size ? "running" : "waiting_approval", result: null, error: null, revision: 1, created: now, kind: "assistant", can_write: true, polls: 0};
      tasks.set(id, task);
      proposals.set(id, {id: "80000000-0000-4000-8000-" + String(tasks.size).padStart(12, "0"), document_id: source.id, operation: "remember", title: source.title,
        body: "## Kurz gesagt\n\nDrei Punkte, zwei offen.\n\n" + source.body, before: {title: source.title, body: source.body, kind: "note", revision: source.revision, review: {reason: "Zusammenfassung vorangestellt", targets: []}},
        created: now, task_id: id, state: "pending", expired: false, applied_automatically: false});
      return send(task);
    }
    const task = /^\/tasks\/([^/]+)(\/tools|\/proposals|\/cancel)?$/.exec(path);
    if (task && tasks.has(task[1])) {
      const row = tasks.get(task[1]), done = row.state === "completed";
      if (task[2] === "/tools") return send([{id: "s1", name: "lumen_notes_read", label: "Notiz lesen", state: "completed", error: null}, {id: "s2", name: "lumen_notes_propose_edit", label: "Notizänderung vorbereiten", state: done ? "completed" : "started", error: null}]);
      if (task[2] === "/proposals") return send(done ? [proposals.get(row.id)] : []);
      if (row.state === "running" && ++row.polls >= 2) Object.assign(row, {state: "completed", result: "Ich habe eine kurze Zusammenfassung vorangestellt. Bitte prüfe den Vorschlag.", revision: 2});
      return send(row);
    }
    const step = /^\/tasks\/([^/]+)\/(tool-approvals|approvals\/tool\/web)$/.exec(path);
    if (step && tasks.has(step[1])) {
      const row = tasks.get(step[1]);
      if (step[2] === "tool-approvals") return send(row.state === "waiting_approval" ? [{id: "web", title: "Internetseite lesen", body: "https://example.org/angebot", together: false}] : []);
      row.state = "running";
      return send({state: "queued"});
    }
    const decision = /^\/proposals\/([^/]+)(\/approve|\/undo)?$/.exec(path);
    if (decision) {
      const proposal = [...proposals.values()].find(row => row.id === decision[1]), row = found(proposal.document_id);
      if (decision[2] === "/approve") { row.body = proposal.body; change(row); proposal.state = "applied"; }
      else if (decision[2] === "/undo") { row.body = proposal.before.body; change(row); proposal.state = "undone"; }
      else proposal.state = "revoked";
      return send(proposal);
    }
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });

  const nav = page.locator("#notes-navigation-pane"), list = page.locator("#notes-list-pane"), editor = page.locator(".knowledge-editor");
  const rows = list.locator(".doc-row");
  const collection = name => nav.locator(".knowledge-collection > button:first-child").filter({hasText: name});
  const parts = ["#notes-navigation-pane", "#notes-list-pane", ".knowledge-editor", ".knowledge-search", ".knowledge-list-heading", ".knowledge-views",
    ".knowledge-note-list", ".knowledge-editor-heading", ".knowledge-editor .title-input", ".note-format-bar", ".knowledge-save", ".knowledge-layout"];
  const geometry = () => page.evaluate(selectors => JSON.stringify(selectors.map(selector => {
    const box = document.querySelector(selector).getBoundingClientRect();
    return [selector, Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)];
  })), parts);
  const settled = () => page.waitForFunction(() => document.querySelector(".knowledge-note-list")?.getAttribute("aria-busy") === "false");

  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + "/?app=note");
  await editor.waitFor(); await settled();
  await page.evaluate(() => { document.documentElement.dataset.theme = "graphite"; });

  // Part 1: a collection changes the list content and nothing else.
  const first = await editor.getAttribute("data-document-id"), frame = await geometry();
  assert(await collection("Alle Notizen").locator("small").innerText() === "7" && await collection("Ohne Sammlung").locator("small").innerText() === "1"
    && await collection("Journal").locator("small").innerText() === "4", "Every collection shows its count");
  assert(await page.locator(".knowledge-consent, .knowledge-more, #note-ai-status, .note-ai-permission select").count() === 0, "Replaced controls are gone");
  assert(await nav.evaluate(pane => [...pane.querySelectorAll(".knowledge-collection")].filter(row => !row.textContent.includes("Papierkorb")).every(row => row.getBoundingClientRect().right <= pane.getBoundingClientRect().right
    && row.querySelector("small").getBoundingClientRect().right <= row.getBoundingClientRect().right)), "A long collection name must not push counts out of the navigation");
  delay = 400;
  for (const name of ["isa", "Journal", "Ohne Sammlung", "Leer", "Alle Notizen"]) {
    await collection(name).click();
    await page.waitForFunction(() => document.querySelector(".knowledge-note-list")?.getAttribute("aria-busy") === "true");
    assert(name === "Alle Notizen" || (await rows.count() > 0 && await page.locator(".knowledge-note-list [role=status]").count() === 0), "The previous list stays visible while " + name + " loads");
    assert(await geometry() === frame, "Loading " + name + " must not move a pane");
    await settled();
    assert(await geometry() === frame, name + " must not move or resize a pane: " + await geometry() + " / " + frame);
    assert(await editor.getAttribute("data-document-id") === first, "The open note stays open in " + name);
    assert(await page.locator(".knowledge-list-heading > h2").innerText() === name, "List heading names " + name);
    if (screenshot && name !== "Alle Notizen") await screenshot("sammlung-" + name.toLowerCase().replace(" ", "-"));
  }
  delay = 0;
  await page.getByLabel("Notiztitel").fill("stefan day 2 – Entwurf");
  await collection("Journal").click(); await settled();
  assert(dialogs === 0 && await page.getByLabel("Notiztitel").inputValue() === "stefan day 2 – Entwurf", "A collection change keeps the unsaved draft without asking");
  assert(await geometry() === frame, "An unsaved draft must not move a pane");
  await page.getByText(/Gespeichert · Version 2/).waitFor();
  await collection("Alle Notizen").click(); await settled();

  // Rows: title, date, one line of text, collection, tags and progress from the server's reading.
  const row = rows.filter({hasText: "2026-10-21"});
  assert((await row.innerText()).includes("1 von 2 erledigt") && !/\[[ x]\]/.test(await list.innerText()), "Rows show progress instead of raw boxes: " + await row.innerText());
  assert(await rows.filter({hasText: "2026-10-17"}).getByLabel("Tags").innerText() === "#blau", "Rows show tags");
  assert(await rows.evaluateAll(nodes => nodes.every(node => node.getBoundingClientRect().height === 80)), "Rows keep one height");
  const search = page.getByLabel("Notizen finden"), hint = page.locator("#note-tag-search-hint");
  assert(!await hint.isVisible(), "The tag hint is hidden while the search is not focused");
  await search.focus(); assert(await hint.isVisible() && await geometry() === frame, "The tag hint overlays the list");
  await page.getByRole("heading", {name: "Lumen Notes"}).click();

  // Tidy controls: one "Neu" with a menu, collection menu, access badges.
  await page.getByRole("button", {name: /Weitere Arten/}).click();
  await page.getByRole("menuitem", {name: "Tagesnotiz"}).click();
  await page.waitForFunction(id => document.querySelector(".knowledge-editor")?.dataset.documentId !== id, first);
  assert(await page.locator(".knowledge-list-heading > h2").innerText() === "Alle Notizen" && await collection("Alle Notizen").getAttribute("aria-current") === "page", "A daily note keeps the selected collection");
  await settled();
  assert(await geometry() === frame, "A daily note must not move a pane");
  const more = page.getByRole("button", {name: "Mehr", exact: true});
  await more.focus(); await page.keyboard.press("Enter");
  await page.getByRole("menu", {name: "Mehr", exact: true}).waitFor();
  assert(await page.evaluate(() => document.activeElement?.getAttribute("role") === "menuitem"), "A menu opened by keyboard focuses its first item");
  await page.keyboard.press("ArrowDown");
  assert(await page.evaluate(() => document.activeElement?.textContent?.includes("Als Markdown exportieren")), "Arrow keys move through the menu");
  await page.keyboard.press("ArrowDown");
  assert(await page.evaluate(() => document.activeElement?.textContent?.includes("Notiz entfernen")), "Arrow keys reach the last entry");
  await page.keyboard.press("Escape");
  assert(await more.evaluate(node => node === document.activeElement), "Escape returns focus to the menu button");
  await collection("Leer").hover();
  await page.getByRole("button", {name: "Sammlung verwalten: Leer"}).click();
  assert(await page.getByRole("menuitem", {name: /Umbenennen oder verschieben/}).isVisible(), "Collection menu offers renaming");
  await page.getByRole("menuitem", {name: "Leere Sammlung entfernen"}).click();
  await collection("Leer").waitFor({state: "detached"});
  await collection("Journal").click(); await settled();
  await page.getByRole("button", {name: "Lumen-Zugriff auf die Sammlung: Lesen erlaubt"}).click();
  assert(await page.getByRole("menuitemradio", {name: "Lesen für diese Sammlung erlauben"}).getAttribute("aria-checked") === "true", "Collection rule is shown in its menu");
  if (screenshot) await screenshot("sammlung-zugriff");
  await page.getByRole("menuitemradio", {name: "Lesen für diese Sammlung sperren"}).click();
  await page.getByRole("button", {name: "Lumen-Zugriff auf die Sammlung: gesperrt"}).waitFor();
  assert(calls.some(call => call.method === "PUT" && call.input.allowed === false) && await geometry() === frame, "Collection rule is saved without moving a pane");
  await page.getByRole("button", {name: "Lumen-Zugriff auf die Sammlung: gesperrt"}).click();
  await page.getByRole("menuitemradio", {name: "Lesen für diese Sammlung erlauben"}).click();
  await page.getByRole("button", {name: "Lumen-Zugriff auf die Sammlung: Lesen erlaubt"}).waitFor();
  await collection("Alle Notizen").click(); await settled();

  // Part 2: open checklist items of the selection, ticked through the revision-checked route.
  await page.getByRole("button", {name: /^Offene Punkte/}).click();
  assert(await page.locator(".knowledge-segment b").innerText() === "4" && await list.locator(".knowledge-points label").count() === 4, "Open items with text only");
  assert(await geometry() === frame, "The open-items view must not move a pane");
  const point = list.getByLabel("Einkauf planen");
  const before = notes.find(item => item.title === "2026-10-21").revision;
  await point.check();
  await page.waitForFunction(() => document.querySelector(".knowledge-segment b")?.textContent === "3");
  const sent = calls.findLast(call => call.path.endsWith("/checklist"));
  assert(sent.input.revision === before && sent.input.line === 2 && sent.input.done === true, "Tick names revision and line: " + JSON.stringify(sent.input));
  assert(await point.isChecked() && await list.locator(".knowledge-points label.done").count() === 1, "A ticked item stays until the view is left");
  if (screenshot) await screenshot("offene-punkte");
  await point.uncheck();
  await page.waitForFunction(() => document.querySelector(".knowledge-segment b")?.textContent === "4");
  await point.check();
  await page.waitForFunction(() => document.querySelector(".knowledge-segment b")?.textContent === "3");
  await page.getByRole("button", {name: "Notizen", exact: true}).click();
  await page.getByRole("button", {name: /^Offene Punkte/}).click();
  assert(await list.locator(".knowledge-points label").count() === 3, "Leaving the view drops ticked items");
  await page.getByRole("button", {name: "Notizen", exact: true}).click();
  assert((await rows.filter({hasText: "2026-10-21"}).innerText()).includes("2 von 2 erledigt"), "The row counter follows the tick");

  // Part 3: Lumen proposes a change to the saved note; the user decides.
  await rows.filter({hasText: "2026-10-21"}).click();
  await page.getByRole("button", {name: "KI-Zugriff auf diese Notiz: Für Lumen gesperrt"}).waitFor();
  const discuss = page.getByRole("button", {name: "Mit Lumen besprechen"}), sheet = page.getByRole("complementary", {name: "Mit Lumen besprechen"});
  await discuss.click(); await sheet.waitFor();
  assert(await geometry() === frame, "The sheet lies over the editor and moves no pane");
  assert(await sheet.getByText("Diese Notiz ist für Lumen gesperrt.").isVisible() && await sheet.getByRole("textbox").count() === 0, "A locked note cannot be discussed");
  if (screenshot) await screenshot("lumen-gesperrt");
  await sheet.getByRole("button", {name: "Lesen für diese Notiz erlauben"}).click();
  await sheet.getByRole("button", {name: "Kurz zusammenfassen"}).waitFor();
  assert(!calls.some(call => call.path === "/tasks"), "Allowing asks nothing by itself");
  const source = notes.find(item => item.title === "2026-10-21");
  await sheet.getByRole("button", {name: "Kurz zusammenfassen"}).click();
  // What the run asks her stands in the sheet, on the card of the conversation.
  const allow = sheet.getByRole("button", {name: "Erlauben", exact: true});
  await allow.waitFor();
  assert((await sheet.innerText()).includes("https://example.org/angebot"), "What the step would read is not shown");
  if (screenshot) await screenshot("lumen-schritt");
  await allow.click();
  await sheet.locator(".note-discuss-working").waitFor();
  assert(calls.filter(call => call.path.endsWith("/approvals/tool/web")).length === 1, "Her yes to the step is not one call");
  const asked = calls.find(call => call.path === "/tasks").input;
  assert(JSON.stringify(asked.attachments) === JSON.stringify([{id: source.id, kind: "note", revision: source.revision, mode: "reference"}]), "The note is attached as a reference at its saved revision");
  assert(asked.prompt.includes("Vorschlag") && asked.kind === "assistant", "The request is a prompt for the model");
  await sheet.getByRole("button", {name: "Einmal erlauben"}).waitFor();
  assert(source.body.startsWith("## Heute wichtig") && await sheet.getByText("Wartet auf deine Erlaubnis").isVisible(), "Nothing changes before the user agrees");
  if (screenshot) await screenshot("lumen-vorschlag");
  await sheet.getByRole("button", {name: "Einmal erlauben"}).click();
  await sheet.getByRole("button", {name: "Änderung zurücknehmen"}).waitFor();
  await page.locator(".note-rich-text").getByText("Kurz gesagt").waitFor();
  await sheet.getByRole("button", {name: "Änderung zurücknehmen"}).click();
  await sheet.getByText("Zurückgenommen").waitFor();
  await page.locator(".note-rich-text").getByText("Kurz gesagt").waitFor({state: "detached"});
  await page.keyboard.press("Escape");
  await sheet.waitFor({state: "detached"});
  assert(await discuss.evaluate(node => node === document.activeElement), "Escape closes the sheet and returns focus");

  // Narrow layouts keep every control reachable.
  await page.setViewportSize({width: 1000, height: 900});
  await page.waitForFunction(() => document.querySelector("[data-note-layout]")?.dataset.noteLayout === "compact");
  await page.getByRole("button", {name: "Sammlungen", exact: true}).click();
  await collection("isa").click(); await settled();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "Compact layout overflows");
  if (screenshot) await screenshot("schmal-1000");
  await page.setViewportSize({width: 390, height: 844});
  await page.waitForFunction(() => document.querySelector("[data-note-layout]")?.dataset.noteLayout === "stacked");
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "Mobile layout overflows");
  if (screenshot) await screenshot("schmal-390");

  // A note from the Audio Studio links back to its recording; "Link öffnen" follows a Lumen link here.
  await page.setViewportSize({width: 1440, height: 900});
  const record = "60000000-0000-4000-8000-000000000001", back = `?app=media&record=${record}`;
  const heard = note("Küche: Angebote vergleichen", "", new Date().toISOString(), `Aus der Aufnahme [„Küche: Angebote vergleichen“](${back}) vom 30.11.2026\n\n[00:09](${back}&t=9) Brenner liegt bei 14.800 Euro.\n`);
  notes.push(heard);
  await page.goto(origin + "/?app=note&document=" + heard.id);
  const mark = page.locator(".note-rich-text a", {hasText: "00:09"});
  await mark.waitFor();
  assert(await mark.getAttribute("href") === back + "&t=9", "The time mark lost its link to the recording");
  assert(!await page.getByRole("button", {name: "Link öffnen", exact: true}).count(), "Link öffnen shown outside a link");
  await mark.click();
  await page.getByRole("button", {name: "Link öffnen", exact: true}).click();
  await page.waitForURL(url => url.searchParams.get("app") === "media" && url.searchParams.get("record") === record);
  return {passed: true, apiMocked: true, frame: JSON.parse(frame), dialogs};
}
