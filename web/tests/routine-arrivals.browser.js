async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  const actor = "40000000-0000-4000-8000-000000000001";
  const routine = {id:"60000000-0000-4000-8000-000000000001", name:"Wochenblick", kind:"assistant",
    prompt:"Sieh nach, was diese Woche wichtig ist.", enabled:true, revision:1, trigger:"interval", interval_minutes:60,
    timezone:"Europe/Zurich", source_ids:[], service_refs:[], can_write:true, only_new:true};
  const run = {id:"90000000-0000-4000-8000-000000000001", state:"failed", created:"2026-12-12T07:00:00Z",
    kind:"assistant", actor_id:actor, can_control:true, routine_id:routine.id, revision:3, error:"Das Modell hat keine Antwort geliefert.",
    arrivals:["Lumen hat 12 von 50 Mails geöffnet.", "Neues in 2 Chats.", "Nicht zu öffnen: 2", "Die neuen Sachen bleiben offen."]};
  const wake = {...run, can_write:true, conversation_id:run.id, lumens_text:true, woken:true,
    result:"", prompt:"Worte des Weckens", attachments:[]};
  let language, appearance, retries = 0;
  await page.route("**/api/**", route => {
    const path = new URL(route.request().url()).pathname;
    const send = json => route.fulfill({json});
    if (path === "/api/me") return send({user:{id:actor,name:"QA",csrf:"synthetic"},can_create:true});
    if (path === "/api/health") return send({worker:true});
    if (path === "/api/sync-preferences") return send({profile:{language,appearance},enabled:false,revision:0});
    if (path === "/api/events/stream") return route.fulfill({contentType:"text/event-stream",body:": fixture\n\n"});
    if (path === "/api/routines") return send([routine]);
    if (path.endsWith("/sources")) return send({items:[],sources:[],changes:[]});
    if (path === "/api/tasks") return send([wake]);
    if (path === "/api/conversations") return send({items:[wake],next:null});
    if (path === "/api/routines/" + routine.id + "/history") return send([{...run, retry_revision:run.revision}]);
    if (path === "/api/tasks/" + run.id) return send(wake);
    if (path === "/api/tasks/" + run.id + "/rerun") {
      if (route.request().postDataJSON().revision !== run.revision) throw Error("Wrong run");
      retries++;
      return send({...run, state:"queued"});
    }
    if (path === "/api/automation-budget") return send({used:0,remaining:480000000,limit:480000000,max_limit:480000000,revision:1});
    if (path === "/api/chats") return send({chats:[],names:{}});
    if (["/api/code-library","/api/conversations","/api/project-collections"].includes(path)) return send({items:[],next:null});
    if (path === "/api/notifications") return send({items:[],next:null,unread:0});
    return send([]);
  });
  await page.addInitScript(() => {
    const lang = new URL(location.href).searchParams.get("lang");
    localStorage.setItem("lumen-language", lang);
    localStorage.setItem("lumen-appearance", lang === "en" ? "atelier" : "glass");
  });
  language = "de";
  appearance = "glass";
  await page.goto(origin + "/?app=conversations&lang=de&task=" + run.id);
  const again = page.locator(".conversation-message--assistant").getByRole("button",{name:"Erneut versuchen",exact:true});
  await again.waitFor({timeout:5000});
  if (await page.getByText(wake.prompt, {exact:true}).count()) throw Error("Wake shown as her own request");
  for (const en of [false,true]) {
    language = en ? "en" : "de";
    appearance = en ? "atelier" : "glass";
    await page.setViewportSize({width:en ? 390 : 1440,height:900});
    await page.goto(origin + "/?app=routines&lang=" + language);
    const main = page.locator("#main-content");
    await main.getByRole("row").filter({hasText:routine.name}).getByRole("button",{name:en ? "Open" : "Öffnen",exact:true}).click();
    const article = main.locator(".routine-events article");
    await article.waitFor();
    const text = await article.innerText();
    for (const sentence of en ? ["Lumen opened 12 of 50 mails.","New items in 2 chats.","Could not open: 2","The new items stay open."] : run.arrivals) {
      if (!text.includes(sentence)) throw Error(sentence + " missing from " + text);
    }
    if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw Error("Overflow");
    if (await page.evaluate(() => document.documentElement.dataset.theme) !== appearance) throw Error("Wrong theme");
    if (screenshot) await screenshot(language);
    const retry = article.getByRole("button",{name:en ? "Try again" : "Erneut versuchen"});
    await retry.focus();
    await Promise.all([
      page.waitForResponse(response => response.url().endsWith("/rerun")),
      page.waitForResponse(response => response.url().endsWith("/history")),
      page.keyboard.press("Enter"),
    ]);
    if (retries !== (en ? 2 : 1)) throw Error("Retry did not reach this run exactly once");
  }
}
