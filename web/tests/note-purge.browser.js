// The Notes bin: empty it or delete one for good, with what stays and why (purge.tsx beside the bin's own dialog).
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const check = (value, msg) => { if (!value) throw Error(msg); };
  const errors = [], posts = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(10000);
  await page.addInitScript(() => { localStorage.setItem("lumen-language","de"); localStorage.setItem("lumen-appearance","graphite"); });
  const note = (n, title) => ({id:"10000000-0000-4000-8000-00000000000"+n, title, body:"Text", kind:"note", collection:"",
    revision:2, can_write:true, restorable:true, deleted:true, updated:"2026-12-03T10:00:00Z"});
  let bin = [note(1,"Einkauf"), note(2,"Neustart"), note(3,"Reise")];
  const reason = "„Neustart“ ist für ein System freigegeben und bleibt im Papierkorb. Stelle die Notiz wieder her und nimm die Freigabe in Infrastruktur zurück.";
  await page.route("**/api/**", route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/events/stream")return route.fulfill({status:204});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path==="/api/notes/trash")return json(bin);
    if(path==="/api/trash/notes"){
      const body=request.postDataJSON();posts.push(body);
      if(body.confirmation){bin=bin.filter(n=>!body.ids.includes(n.id));return json({deleted:body.ids.length});}
      const chosen=bin.filter(n=>body.all||body.ids.includes(n.id));
      return json({items:chosen.filter(n=>n.title!=="Neustart").map(n=>({id:n.id,name:n.title})),
        stays:chosen.filter(n=>n.title==="Neustart").map(n=>({id:n.id,name:n.title,reason})),confirmation:"reviewed"});
    }
    const other={"/api/conversations":{items:[],next:null},"/api/persona":{profile:{},presets:[]},"/api/sync-preferences":{enabled:false},
      "/api/health":{worker:true},"/api/notifications":{items:[],unread:0,next:null},"/api/note-drafts/tags":{tags:[]},
      "/api/chats/linked":{places:[],chats:[],names:{}}}[path];
    return json(other??[]);
  });
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+"/?app=note");
  await page.getByRole("button",{name:"Papierkorb",exact:true}).click();
  const recovery=page.locator(".note-recovery[open]"), dialog=page.locator(".lf-purge[open]");
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  await recovery.getByRole("button",{name:"Papierkorb leeren",exact:true}).click();
  await dialog.waitFor();
  const text=await dialog.innerText();
  for(const word of ["2 Einträge endgültig löschen?","Einkauf","Reise","Infrastruktur"]) check(text.includes(word),word);
  check(await dialog.evaluate(()=>document.activeElement.textContent==="Abbrechen"),"cancel first");
  await screenshot("note-purge-desktop");
  await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
  check(await recovery.isVisible(),"the bin stays open");
  await page.setViewportSize({width:390,height:844});
  await recovery.getByRole("button",{name:/^Einkauf/}).click();
  await recovery.getByRole("button",{name:"Endgültig löschen",exact:true}).click();
  await dialog.waitFor();
  check((await dialog.innerText()).includes("„Einkauf“ endgültig löschen?"),"one by name");
  check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),"narrow dialog");
  await screenshot("note-purge-phone");
  await confirm.click(); await dialog.waitFor({state:"detached"});
  await recovery.getByRole("button",{name:/^Einkauf/}).waitFor({state:"detached"});
  await screenshot("note-bin-phone");
  check(JSON.stringify(posts.at(-1).ids)===JSON.stringify(["10000000-0000-4000-8000-000000000001"]),"only what was shown");
  check(await recovery.evaluate(d=>d.scrollWidth<=d.clientWidth+1),"narrow bin");
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
