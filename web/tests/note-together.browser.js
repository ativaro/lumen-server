// Lumen Notes saves by itself. A change made elsewhere appears with cursor and undo where they were; typing goes on
// while a save is under way; a save that got no answer goes out again unchanged; a refused one offers the current
// state without losing her text. Synthetic loopback fixture, 1440 and 390 pixels.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const refusal = "Inzwischen geändert. Bitte den aktuellen Stand laden.";
  let note, saves, refuse, drop, slow, busy;
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url()), path = url.pathname, method = route.request().method();
    const send = (json, status = 200) => route.fulfill({status, json});
    if (path === "/api/me") return send({user: {id: "30000000-0000-4000-8000-000000000001", name: "Notes QA", admin: false, csrf: "synthetic"}, can_create: true});
    if (path === "/api/documents") return send([note]);
    if (path === "/api/documents/" + note.id && method === "PATCH") {
      const value = route.request().postDataJSON();
      saves.push(value);
      if (drop) { drop = false; return route.abort(); }
      if (busy) return send({detail: "Der Dienst ist vorübergehend nicht verfügbar."}, 503);
      if (refuse) return send({detail: refusal}, 409);
      if (slow) await new Promise(done => setTimeout(done, slow));
      // Another window added a paragraph before the first save: the server answers with both.
      note = {...note, title: value.title, body: saves.length === 1 ? value.body + "\n\nVom anderen Fenster" : value.body, revision: note.revision + 1};
      return send(note);
    }
    if (path === "/api/documents/" + note.id) return send(note);
    if (path === "/api/note-collections") return send([]);
    if (path === "/api/note-drafts/tags") return send({tags: []});
    if (path.endsWith("/connections")) return send([]);
    return route.fulfill({status: 403, json: {detail: "No other fixture data"}});
  });
  await page.addInitScript(() => localStorage.setItem("lumen-language", "de"));
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    note = {id: "50000000-0000-4000-8000-000000000002", can_write: true, title: "Einkauf", body: "Milch\n\nEier", revision: 1,
      confirmed: true, kind: "note", collection: "", ai_allowed: true, ai_override: null, tags: [], updated: "2026-12-24T12:00:00Z"};
    saves = []; refuse = false; drop = false; slow = 0; busy = false;
    await page.setViewportSize({width, height});
    await page.goto(origin + "/?app=note&document=" + note.id);
    const text = page.locator(".note-rich-text"), paragraphs = () => text.locator("p").allInnerTexts();
    const state = words => page.getByRole("status").filter({hasText: words}).waitFor();
    // What says that something is not saved is there to read as a whole, on a phone too: it wraps instead of ending in "…".
    const whole = async words => {
      await state(words);
      const line = page.locator(".knowledge-save > p");
      assert(await line.evaluate(text => { const own = text.getBoundingClientRect(), row = text.parentElement.getBoundingClientRect();
        return text.scrollWidth <= text.clientWidth && own.top >= row.top && own.bottom <= row.bottom; }), "Cut off at " + width + ": " + words);
    };
    await text.getByText("Eier", {exact: true}).waitFor();
    assert(await page.getByRole("button", {name: "Speichern", exact: true}).count() === 0, "A note has no save button");
    await text.locator("p").first().click();
    await page.keyboard.press("End");
    await page.keyboard.type(" und Brot");
    await text.getByText("Vom anderen Fenster", {exact: true}).waitFor();
    const [sent] = saves;
    assert(saves.length === 1, "One pause, one save: " + saves.length);
    assert(JSON.stringify(Object.keys(sent).sort()) === JSON.stringify(["base", "body", "operation_id", "revision", "title"]),
      "The save names more than what changed: " + JSON.stringify(Object.keys(sent)));
    assert(sent.revision === 1 && sent.base.body === "Milch\n\nEier" && sent.body === "Milch und Brot\n\nEier",
      "Not what she typed on: " + JSON.stringify(sent));
    // The cursor stayed at the end of her line, and undo takes back her typing only.
    await state("Gespeichert · Version 2");
    await text.evaluate(element => element.focus());
    await page.keyboard.type("!");
    assert(JSON.stringify(await paragraphs()) === JSON.stringify(["Milch und Brot!", "Eier", "Vom anderen Fenster"]),
      "The cursor moved: " + JSON.stringify(await paragraphs()));
    for (let step = 0; step < 4; step++) await page.keyboard.press("ControlOrMeta+z");
    const undone = await paragraphs();
    assert(undone.at(-1) === "Vom anderen Fenster" && !undone[0].includes("Brot"), "Undo lost more than her own typing: " + JSON.stringify(undone));
    await state("Gespeichert · Version");

    // Typing while a save is under way: nothing is lost and the editor never locks.
    const before = saves.length;
    slow = 1500;
    await page.keyboard.type(" eins");
    for (let step = 0; step < 100 && saves.length === before; step++) await page.waitForTimeout(100);
    await page.keyboard.type(" zwei");
    await state("Gespeichert · Version");
    slow = 0;
    const [first, second] = saves.slice(before);
    assert((await paragraphs())[0].endsWith("eins zwei"), "Typing was lost: " + JSON.stringify(await paragraphs()));
    assert(second && second.base.body === first.body && second.revision === first.revision + 1 && second.body.includes("eins zwei"),
      "The next save is not typed on the one before: " + JSON.stringify(saves.slice(before)));
    assert(note.body.includes("eins zwei"), "The server does not have all of it: " + note.body);

    // No answer: it says so, and the same request goes out again until one comes.
    const lost = saves.length;
    drop = true;
    await page.keyboard.type(" drei");
    await state("keine Verbindung");
    await state("Gespeichert · Version");
    const [gone, again] = saves.slice(lost);
    assert(again && JSON.stringify(again) === JSON.stringify(gone), "The retry is another request: " + JSON.stringify(saves.slice(lost)));

    // The server says why it cannot save now: the reason and that Lumen tries on.
    busy = true;
    await page.keyboard.type(" vier");
    await whole("Nicht gespeichert. Der Dienst ist vorübergehend nicht verfügbar. Lumen versucht es weiter.");
    if (page.lumenShot) await page.lumenShot("grund-" + width);
    if (process.env.BILDER) await page.screenshot({path: `${process.env.BILDER}/notes-grund-${width}.png`});
    busy = false;
    await state("Gespeichert · Version");

    // Refused: the current state comes on request, her own text stays beside it.
    refuse = true;
    await page.getByLabel("Notiztitel").fill("Mein Einkauf");
    const load = page.getByRole("button", {name: "Aktuellen Stand laden", exact: true});
    await load.waitFor();
    // Beside the button there is less room.
    await whole("Nicht gespeichert: " + refusal);
    if (process.env.BILDER) await page.screenshot({path: `${process.env.BILDER}/notes-abgelehnt-${width}.png`});
    note = {...note, body: "Ganz anders", revision: 90};
    await load.click();
    await text.getByText("Ganz anders", {exact: true}).waitFor();
    const own = page.getByRole("region", {name: "Dein nicht gespeicherter Text"});
    const kept = await own.locator("textarea").inputValue();
    assert(kept.startsWith("Mein Einkauf\n\n") && kept.includes("drei") && kept.includes("Vom anderen Fenster"), "Her text is gone: " + JSON.stringify(kept));
    assert(await page.evaluate(() => { const leave = new Event("beforeunload", {cancelable: true}); window.dispatchEvent(leave); return leave.defaultPrevented; }),
      "Leaving the page must ask while her text is kept here only");
    // Within reach without scrolling inside the panel: text and both buttons.
    for (const target of [own.locator("textarea"), own.getByRole("button", {name: "Kopieren", exact: true}), own.getByRole("button", {name: "Verwerfen", exact: true})]) {
      await target.scrollIntoViewIfNeeded();
      assert(await target.evaluate(element => { const box = element.getBoundingClientRect(), panel = element.closest("section").getBoundingClientRect();
        return box.top >= panel.top && box.bottom <= panel.bottom + 1 && element.closest("section").scrollTop === 0; }), "Out of reach at " + width);
    }
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "Sideways scrolling at " + width);
    if (page.lumenShot) await page.lumenShot("behalten-" + width);
    await own.getByRole("button", {name: "Verwerfen", exact: true}).click();
    await own.waitFor({state: "hidden"});
  }
  return {passed: true, mocked: true, widths: [1440, 390]};
}
