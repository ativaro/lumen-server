async page => {
  // A jump to a mention, hidden replies and a private run under a closed tab. No real account or model.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback only");
  await page.unrouteAll({behavior: "ignoreErrors"});
  const id = n => "40000000-0000-4000-8000-" + String(n).padStart(12, "0");
  const anna = { id: id(1), name: "Anna", email: "anna@test.invalid", admin: false, csrf: "synthetic" };
  const ben = id(2), names = { [anna.id]: "Anna", [ben]: "Ben" };
  const failures = [], reads = [], visible = [];
  const now = new Date().toISOString();
  const message = (seq, more) => ({ id: id(seq + 1000), seq, sender: ben, text: "Zeile " + seq, created: now, ...more });
  const check = (ok, why) => { if (!ok) failures.push(why); };
  const notice = "Die Einladung ist im Chat angekommen. Bei Ben hat der Kalendereintrag nicht geklappt.";
  const task = id(7), run = { task, key: id(8), created: now, message: null, question: "Privat", state: "completed",
    result: "Antwort privat", steps: 0, waiting: 0, cards:[{id:id(9), state:"done", effect:{notice}}] };
  const rooms = [true, false, false, false].map((older, n) => {
    const messages = n < 2 ? Array.from({length: n ? 60 : 25}, (_, i) => message(n ? 11 + i : 76 + i))
      : n === 2 ? [message(10), message(11, {thread:10, mentions:[anna.id]}), message(12, {thread:10}), message(13, {thread:10,sender:anna.id})]
      : [message(10)];
    if (n < 2) messages.at(-1).mentions = [anna.id];
    return { id:id(20+n), kind:"group", name:"Raum " + n, icon:"house", older, more:false,
      members:[anna.id, ben].map(id => ({ id, since:0, read:10, delivered:100 })), last:messages.at(-1), messages,
      unread:[90,60,2,0][n], names, marks:[], pins:[], links:[], reactions:[], runs:n === 3 ? [run] : [] };
  });
  await page.addInitScript(() => localStorage.setItem("lumen-language", "de"));
  await page.route("**/api/**", async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname.slice(4);
    const send=json=>route.fulfill({json}).catch(()=>{});
    if (path === "/me") return send({user:anna,can_create:true});
    if (path === "/status") return send({ready:true});
    if (path === "/health") return send({worker:true});
    if (path === "/sync-preferences") return send({profile:{language:"de",appearance:"glass"},enabled:false,revision:0});
    if (path === "/chats") return send({chats:rooms,names});
    const room = rooms.find(row=>path.startsWith("/chats/"+row.id));
    if (room && path.endsWith("/read")) { reads.push({id:room.id,...request.postDataJSON()}); return send({id:room.id}); }
    if (room) {
      if (request.headers()["x-lumen-visible"]) visible.push(room.id);
      return send(room);
    }
    if (path === "/events/stream") return route.fulfill({contentType:"text/event-stream",body:": fixture\n\n"});
    if (path === "/meetings") return send({on:false,meetings:[]});
    if (["/code-library","/conversations","/project-collections"].includes(path)) return send({items:[], next:null});
    return send([]);
  });
  await page.setViewportSize({width:1440,height:920});
  const stream = page.locator(".ch-stream");
  for (const [index,room] of rooms.entries()) {
    reads.length = 0;
    await page.goto(origin+"/?app=chat&chat="+room.id+(index<2 ? "&message="+room.last.id : ""));
    await stream.getByText("Zeile "+(index<2?room.last.seq:10),{exact:true}).first().waitFor({timeout:4000});
    await page.waitForTimeout(400);
    check(!reads.some(item=>item.id===room.id), "unseen read "+index+" "+JSON.stringify(reads));
    if (index === 2) {
      await stream.locator(".ch-thread").click();
      await stream.getByText("Zeile 11",{exact:true}).waitFor();
      await page.waitForTimeout(400);
      check(reads.some(item=>item.seq===13), "opening the thread does not read its replies");
    }
  }
  await page.evaluate(async id => (await import("/src/api.ts")).api("/chats/"+id+"?probe=background"), rooms[0].id);
  check(!visible.length, "loading a room reported its runs as visible");
  await page.locator("button[aria-controls=ch-side]").first().click();
  await page.locator("#ch-side").getByText("Antwort privat").waitFor();
  await page.waitForTimeout(450);
  check(reads.some(item=>item.id===rooms[3].id && item.shown?.task===task && item.shown.state==="completed" && !item.seq), "visible private answer not confirmed");
  check(await page.locator("#ch-side").getByText(notice).isVisible(), "missing calendar notice");
  check(!await stream.getByText(notice).count(), "private notice in the chat");
  if (failures.length) throw Error(failures.join(" / "));
  return {passed:true};
}
