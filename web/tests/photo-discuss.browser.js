async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  page.setDefaultTimeout(9000);
  const id = "92000000-0000-4000-8000-000000000001";
  const image = {id,name:"Bergsee.png",version:7,mime:"image/png",ready:false,created:"2026-08-18",revision:3,can_write:false,trashed:false,size:500};
  const context=page.context(), calls=[];
  await context.addInitScript(()=>localStorage.setItem("lumen-language","de"));
  await context.route("**/api/**",async route=>{
    const req=route.request(), path=new URL(req.url()).pathname;
    const embedded=req.frame().url().includes("presentation=desktop");
    calls.push({path,embedded,method:req.method()});
    let data=[];
    if(path==="/api/context/sources")data={items:[],next_offset:null};
    if(path==="/api/context/capability" && (embedded || req.postDataJSON().id!==id || req.postDataJSON().revision!==7))throw Error("Unexpected capability");
    if(path==="/api/context/capability")data={id,kind:"file",revision:7,title:image.name,mode:"reference"};
    if(path==="/api/me") data={user:{id:"demo",name:"Ada",csrf:"fixture",desktop_app:embedded?"photos":undefined,capabilities:embedded?["photos"]:["tasks","drive","photos"]},can_create:true};
    if(path==="/api/health") data={worker:true};
    if(path==="/api/events/stream")return route.fulfill({contentType:"text/event-stream",body:": fixture\n\n"});
    if(path==="/api/photos/settings")data={enabled:true,available:true,libraries:[],supported_mimes:["image/png"]};
    if(path==="/api/photos"||path==="/api/photos/albums"||path==="/api/conversations"||path==="/api/project-collections")data={items:path==="/api/photos"?[image]:[],next_cursor:null,processor_ready:false};
    if(path==="/api/photos/"+id || path==="/api/files/"+id)data=image;
    await route.fulfill({json:data});
  });
  for(const desktop of [false,true]){
    await page.goto(origin+"/?app=photos"+(desktop?"&presentation=desktop":""));
    await page.getByRole("button",{name:image.name,exact:true}).click();
    const ask=page.getByRole("button",{name:"Lumen fragen",exact:true}).first();
    if(desktop){
      await page.getByRole("link",{name:"Original herunterladen"}).first().waitFor();
      if(await ask.count())throw Error("Dead desktop button");
      continue;
    }
    await ask.click();
    const conversation=page;
    await conversation.locator(".conversation-composer textarea").first().waitFor();
    conversation.setDefaultTimeout(6500);
    await conversation.getByText("Verknüpfung · Bergsee.png · v7",{exact:true}).waitFor().catch(async e=>{
      throw Error([e.message,conversation.url(),calls.filter(r=>r.path.includes("capability")).length,(await conversation.locator("body").innerText()).slice(-420)].join(" "));
    });
    await conversation.locator(".conversation-composer .composer-tool:has(small)").click();
    await conversation.getByText("Bergsee.png · Verknüpfung · v7",{exact:true}).waitFor();
    if(await conversation.locator(".conversation-composer textarea").first().inputValue())throw Error("Unexpected prompt");
    // What she typed and did not send is only replaced when she says so.
    const words=conversation.locator(".conversation-composer textarea").first();
    await conversation.getByRole("button",{name:"Kontext schließen",exact:true}).click();
    await words.fill("Halb getippte Frage");
    await page.locator(".panorama-menu").click();
    await page.locator(".app-navigation-popover nav button").filter({hasText:"Photos"}).click();
    // The photo is still open there.
    for(const agrees of [false,true]){
      const asked=page.waitForEvent("dialog",{timeout:4000}).then(async d=>{await d[agrees?"accept":"dismiss"]();return true;},()=>false);
      await ask.click();
      if(!await asked)throw Error("The typed words went without a question");
      if(agrees){await words.waitFor();if(await words.inputValue())throw Error("The typed words stayed after a yes");}
      else if(!new URL(page.url()).search.includes("photos"))throw Error("Left Photos after a no");
    }
  }
  if(calls.some(r=>r.path==="/api/tasks"&&(r.embedded||r.method==="POST")||r.embedded&&r.path.startsWith("/api/files/")))throw Error("Unexpected permission or send");
  return {passed:true};
}
