// Emptying the trash of Code & Automation, of the Inbox rules and of Audio Studio (purge.tsx).
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const check = (value, msg) => { if (!value) throw Error(msg); };
  const errors = [], posts = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(10000);
  await page.goto("about:blank");
  await page.unrouteAll({behavior:"wait"});
  await page.addInitScript(() => {
    localStorage.setItem("lumen-language","de");
    localStorage.setItem("lumen-appearance","graphite");
    window.EventSource = class extends EventTarget {
      static OPEN = 1;
      constructor() { super(); setTimeout(()=>{this.readyState=1;this.onopen?.(new Event("open"));},0); }
      close() { this.readyState=2; }
    };
  });
  const entry = (id, title) => ({id, kind:"automation", title, description:"", definition:{}, project_id:null, favorite:false, archived:true, revision:2, last_task:null});
  let code = [entry("rule","Offerten prüfen"), entry("auto","Wochenbericht")];
  const records = [{id:"record",title:"Sitzung",mode:"meeting",revision:2,archived:true,text:"x",created:"2027-01-01T10:00:00Z",updated:"2027-01-01T10:00:00Z",attachments:[]}];
  let refuse = false, empty = false;
  await page.route("**/api/**", async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path.startsWith("/api/trash/")){
      const body=request.postDataJSON();posts.push([path,body]);
      if(refuse&&!body.confirmation){refuse=false;return route.fulfill({status:409,json:{detail:"Papierkorb geändert oder leer. Bitte erneut prüfen."}});}
      if(body.confirmation)return json({deleted:body.ids.length});
      const all=path.endsWith("rules")?code.slice(0,1):path.endsWith("audio")?records:code;
      const items=all.filter(t=>body.all||body.ids.includes(t.id)).map(t=>({id:t.id,name:t.title}));
      return json({items,stays:[],confirmation:"reviewed"});
    }
    if(path==="/api/code-library")return json({items:empty||url.searchParams.get("archived")!=="true"?[]:url.searchParams.get("trigger")?code.slice(0,1):code,next:null});
    if(path==="/api/inbox/rules")return json({items:url.searchParams.get("archived")==="true"?code.slice(0,1):[],next:null});
    if(path==="/api/media/records")return json(url.searchParams.get("archived")==="true"?records:[]);
    if(path==="/api/media/voices")return json({voices:[]});
    if(path==="/api/media/recordings")return json([]);
    if(path==="/api/project-collections")return json({items:[],next_offset:null});
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    if(path==="/api/infrastructure")return json({systems:[]});
    return json([]);
  });
  const dialog=page.locator(".lf-purge[open]");
  const button=name=>page.getByRole("button",{name,exact:true});
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  const shot=async name=>{
    check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),name+": dialog too wide");
    await screenshot(name);
  };
  const refused=async what=>{
    refuse=true;
    await button("Papierkorb leeren").click();
    await page.getByRole("alert").getByText("Papierkorb geändert oder leer. Bitte erneut prüfen.",{exact:true}).waitFor().catch(()=>{throw Error(what+": refusal not visible")});
    await page.waitForTimeout(500);
    await button("Schließen").click();await dialog.waitFor({state:"detached"});
  };
  for (const [width,height,size] of [[1440,960,"desktop"],[390,844,"phone"]]) {
    await page.setViewportSize({width,height});
    await page.goto(origin+"/?app=code");
    const options=page.locator(".lc-archive-filter");
    await options.locator("summary").click();await options.getByLabel("Papierkorb anzeigen").check();
    await page.getByText("Im Papierkorb liegen auch Regeln aus Inbox.").waitFor();
    await screenshot("library-"+size);
    await refused("library");
    await button("Papierkorb leeren").click();await dialog.waitFor();
    check((await dialog.innerText()).includes("Darunter sind Regeln aus Inbox."),"rules named in the dialog");
    await shot("library-dialog-"+size);
    await page.keyboard.press("Escape");await dialog.waitFor({state:"detached"});
    await button("Endgültig löschen: Wochenbericht").click();await dialog.waitFor();
    check(!(await dialog.innerText()).includes("Regeln aus Inbox"),"no rule among one automation");
    await confirm.click();await dialog.waitFor({state:"detached"});

    await page.goto(origin+"/?app=inbox&area=rules");
    await page.locator(".li-rules").getByRole("button",{name:"Papierkorb",exact:true}).click();
    await button("Endgültig löschen: Offerten prüfen").waitFor();
    await screenshot("rules-"+size);
    await refused("rules");
    await button("Papierkorb leeren").click();await dialog.waitFor();await shot("rules-dialog-"+size);
    await confirm.click();await dialog.waitFor({state:"detached"});

    await page.goto(origin+"/?app=media");
    await page.locator(".audio-trash").click();
    await button("Endgültig löschen: Sitzung").waitFor();
    await screenshot("audio-"+size);
    await refused("audio");
    await button("Papierkorb leeren").click();await dialog.waitFor();
    check((await dialog.innerText()).includes("Die Aufnahme bleibt in Drive."),"recording stays");
    await shot("audio-dialog-"+size);
    await confirm.click();await dialog.waitFor({state:"detached"});
  }
  // An empty bin offers nothing to delete.
  empty=true;code=[];
  await page.goto(origin+"/?app=code");
  await page.locator(".lc-archive-filter summary").click();await page.getByLabel("Papierkorb anzeigen").check();
  await page.waitForTimeout(1000);
  check(await button("Papierkorb leeren").count()===0,"button on an empty bin");
  const done=posts.filter(([,b])=>b.confirmation).map(([p,b])=>p.split("/").pop()+":"+b.ids.join());
  check(JSON.stringify(done)===JSON.stringify(["library:auto","rules:rule","audio:record","library:auto","rules:rule","audio:record"]),"only what was shown: "+done);
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
