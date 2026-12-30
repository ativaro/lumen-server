async (page, screenshot = async () => {}) => {
  const origin = new URL(page.url()).origin;
  const assert = (ok, why) => { if (!ok) throw Error(why); };
  const actor = "10000000-0000-4000-8000-000000000001", id = "20000000-0000-4000-8000-000000000001";
  const created = new Date().toISOString();
  const message = { id:"70000000-0000-4000-8000-000000000001", seq:1, sender:actor, text:"@Lumen Wann fährt der Zug?", created };
  const chat = { id:"60000000-0000-4000-8000-000000000001", kind:"group", name:"Reise", icon:"house", muted:false,
    unread:0, members:[{id:actor,since:0,read:1,delivered:1}], last:message };
  const names = {[actor]:"Anna"}, errors = [];
  let task, side, denied, hold, release, full, tails, lists;
  page.setDefaultTimeout(5000);
  page.on("pageerror", e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem("lumen-language","de");
    Object.defineProperty(navigator, "clipboard", {value:{writeText: async text => { window.copied = text; }}});
    const subtle = crypto.subtle;
    window.hash = async bytes => Array.from(new Uint8Array(await subtle.digest("SHA-256",new Uint8Array(bytes))),
      b => b.toString(16).padStart(2,"0")).join("");
    window.EventSource = class extends EventTarget {
      constructor(url) { super(); if (url.startsWith("/api/events/")) window.live = this; }
      close() {}
    };
  });
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url()), path = url.pathname;
    let data = [];
    if (path === "/api/me") data = { user:{id:actor, name:names[actor], csrf:"fixture", admin:false}, can_create:true };
    if (path === "/api/chats") data = {chats:[chat],names};
    if (path === "/api/meetings") data = {on:false,meetings:[]};
    if (path === "/api/health") data = {worker:true};
    if (path === "/api/persona") data = {presets:[],profile:{}};
    if (path === "/api/notifications") data = {items:[],unread:0,next:null};
    if (path === "/api/conversations") data = {items:denied?[]:[task],next:null};
    if (path === "/api/tasks") { lists++; data = denied?[]:[task]; }
    if (path === "/api/tasks/"+id || path === "/api/chats/"+chat.id) {
      if (denied) return route.fulfill({status:404,json:{detail:"Nicht gefunden."}});
      if (url.searchParams.has("progress")) {
        const n = Number(url.searchParams.get("progress")), bytes = new TextEncoder().encode(task.result);
        tails.push(n);
        const prefix = await page.evaluate(async values => window.hash(values), [...bytes.slice(0,n)]);
        data = {id, state:task.state, prefix, result:new TextDecoder().decode(bytes.slice(n))};
      } else {
        full++;
        data = path.startsWith("/api/tasks/") ? {...task} : {...chat,names,messages:[message],marks:[],reactions:[],links:[],pins:[],
          runs:[{task:id,state:task.state,result:task.result,steps:0,waiting:0,key:"k1",message:side?null:message.id,question:side?task.prompt:null,created}]};
        if (hold) { hold = false; await new Promise(resolve => { release = resolve; }); }
      }
    }
    if (path.endsWith("/sources")) data = {items:[],unavailable:0};
    await route.fulfill({json:data});
  });
  const changedAt = "2026-11-04T12:34:56Z";
  const change = async (words, progress=true) => {
    task.result = words;
    await page.evaluate(event => window.live.onmessage({data:JSON.stringify(event)}),
      {kind:"task.changed",created:changedAt,payload:{id,progress}});
  };
  for (const view of ["conversations","tasks","chat","side"]) {
    side = view === "side";
    const room = side || view === "chat";
    const area = page.locator(({ conversations:".conversation-message--assistant", tasks:".task-detail", chat:".ch-lumen", side:".ch-turn" })[view]);
    const answer = area.locator(".answer");
    const visible = text => answer.getByText(text,{exact:true}).waitFor();
    const prefix = "Morgen 🌍";
    task = {id,conversation_id:id,actor_id:actor,kind:"assistant",state:"running",title:"Fahrplan",prompt:message.text,result:"",revision:1,created};
    full = lists = 0; tails = []; denied = hold = false; release = undefined;
    await page.setViewportSize({width:side?390:1440,height:900});
    await page.evaluate(light => localStorage.setItem("lumen-appearance",light?"atelier":"glass"),room);
    await page.goto(origin + (room ? "/?app=chat&chat="+chat.id : "/?app="+view+"&task="+id));
    if (side) await page.getByRole("button",{name:"Lumen öffnen"}).click();
    await area.waitFor();
    await page.waitForFunction(() => !!window.live?.onmessage);
    await page.evaluate(() => window.live.onopen());
    await page.waitForTimeout(550);
    if (side) await page.evaluate(() => {
      Object.defineProperty(crypto,"subtle",{value:undefined});
    });
    const before = full, listed = lists;
    await change(prefix);
    await visible(prefix);
    await change(prefix+" um");
    await visible(task.result);
    // The running task already had a fresh permission check on each suffix.
    if (!room) {
      for (const more of [" z","e","h","n"]) {
        await page.waitForTimeout(1000);
        await change(task.result+more);
        await visible(task.result);
      }
    }
    if (full !== before || lists !== listed || !tails.includes(0) || !tails.includes(new TextEncoder().encode(prefix).length)) {
      errors.push(view+": expected only suffix reads, got "+(full-before)+" full, "+(lists-listed)+" lists and offsets "+tails);
      continue;
    }
    if (view === "conversations") {
      await page.getByRole("button",{name:"Antwort kopieren"}).click();
      assert(await page.evaluate(() => window.copied) === task.result,"Copied an earlier answer");
    }
    if (view === "tasks") {
      const at = await page.evaluate(date => new Date(date).toLocaleString("de-CH"),changedAt);
      assert((await area.innerText()).includes(at),"Last activity did not follow the answer");
    }
    if (room) {
      assert(!await area.getByText("Übernehmen").count(),"Offered unfinished answer");
      assert(await answer.locator("..").getAttribute("aria-live")==="off","Announced unfinished answer");
    }
    // A step requires a full read. It returns after the next word, in the middle of the answer.
    hold = true;
    await change(prefix+" um zehn U",false);
    for (let i=0; i<50 && !release; i++) await page.waitForTimeout(40);
    assert(release,view+": ordinary change did not refresh");
    await change(prefix+" um zehn Uhr.");
    await visible(task.result);
    await answer.evaluate(node => {
      window.observed = [];
      new MutationObserver(() => window.observed.push(node.textContent)).observe(node,{subtree:true,childList:true,characterData:true});
    });
    release();
    await page.waitForTimeout(400);
    assert(await answer.textContent()===task.result && await page.evaluate(text=>window.observed.every(t=>t===text),task.result),view+": slow read lost words");
    await screenshot(view);
    if (side) {
      await page.locator(".ch-side .ch-close").click();
      await area.waitFor({ state:"detached" });
      await change(task.result+" Ohne Umsteigen.");
      await page.getByRole("button",{name:"Lumen öffnen"}).click();
      await visible(task.result);
    }
    await change("Heute schon um sieben Uhr.");
    await visible(task.result);
    assert(await answer.textContent()===task.result,view+": mixed attempts");
    await change("Heute");
    await visible(task.result);
    await page.evaluate(() => window.live.onerror());
    task.result = "Heute um acht";
    await page.evaluate(() => window.live.onopen());
    await visible(task.result);
    await page.evaluate(() => {
      Object.defineProperty(document,"visibilityState",{value:"hidden", configurable:true});
      Object.defineProperty(document,"hidden",{value:true, configurable:true});
      document.dispatchEvent(new Event("visibilitychange"));
    });
    task.result += " Uhr.";
    await page.evaluate(() => {
      delete document.visibilityState; delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await visible(task.result);
    await change(task.result+" Gleis drei.");
    await visible(task.result);
    // The final word can arrive just as the next progress read starts. The whole new state wins.
    task.state = "completed";
    await change("Der Zug fährt heute.");
    await visible(task.result);
    if (room) {
      await area.getByText("Übernehmen",{exact:true}).waitFor();
      assert(await answer.locator("..").getAttribute("aria-live")==="polite","No final announcement");
    }
    task.state = "running";
    task.result = "Nächster Versuch";
    await page.reload();
    if (side) await page.getByRole("button",{name:"Lumen öffnen"}).click();
    await page.waitForFunction(() => !!window.live?.onmessage);
    await visible(task.result);
    await change("Nächster Versuch mit Text.");
    await visible(task.result);
    // A change of state she missed: the page still holds the run as waiting while Lumen writes. The words come all the same.
    task.state = "queued"; task.result = "";
    await page.reload();
    if (side) await page.getByRole("button",{name:"Lumen öffnen"}).click();
    await area.waitFor();
    await page.waitForFunction(() => !!window.live?.onmessage);
    await page.evaluate(() => window.live.onopen());
    await page.waitForTimeout(550);
    task.state = "running";
    await change("Doch noch Text.");
    await visible(task.result).catch(() => errors.push(view+": no words while the page held the run as waiting"));
    denied = true;
    await change(task.result);
    await answer.waitFor({state:"detached"});
  }
  assert(!errors.length,errors.join(" | "));
  return "Conversation, task, chat and private column";
}
