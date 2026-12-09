async (page, screenshot, desktop = true) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback browser only");
  function assert(value, message) { if (!value) throw Error(message); }
  const note = {id:"50000000-0000-4000-8000-000000000001",can_write:true,title:"Anforderungen an das Licht",
    body:"Der Schreibtisch soll am Abend angenehm beleuchtet sein. Die Leuchte soll dimmbar sein und wenig Platz benötigen.",
    revision:1,confirmed:true,kind:"note",collection:"Planung/Büro",ai_allowed:true,ai_override:null,tags:[],updated:"2026-10-24T12:00:00Z"};
  const rules = [{collection:"Planung",allowed:true,edit_notes:false,revision:1}];
  let saves = 0;
  await page.route("**/api/**", async route => {
    const url = new URL(route.request().url()), p = url.pathname;
    const send = json => route.fulfill({json});
    if (p==="/api/me") return send({user:{id:"30000000-0000-4000-8000-000000000001",name:"Notes QA",admin:false,csrf:"synthetic",desktop_app:desktop ? "notes" : undefined,capabilities:desktop ? ["notes"] : undefined},can_create:true});
    if (p==="/api/chats/linked") return send({places:[],chats:[],names:{}});
    if (p==="/api/documents") return send([note]);
    if (p==="/api/documents/"+note.id && route.request().method()==="PATCH") {
      const value = route.request().postDataJSON();
      assert(!("ai_allowed" in value), "Save must let the server calculate effective access");
      note.ai_override=value.ai_override; note.ai_allowed=value.ai_override ?? true; note.revision++; saves++; return send(note);
    }
    if (p==="/api/note-collections") return send([{name:note.collection,count:1,can_write:true}]);
    if (p==="/api/knowledge-permissions") return send(rules);
    if (p==="/api/note-drafts/tags") return send({tags:[]});
    if (p.endsWith("/connections")) return send([]);
    return route.fulfill({status:403,json:{detail:"No other fixture data"}});
  });
  const nav = page.locator("#notes-navigation-pane"), list = page.locator("#notes-list-pane");
  const editor = page.locator(".knowledge-editor");
  const bounds = async () => Promise.all([nav,list,editor].map(async node => Math.round((await node.boundingBox()).width)));
  const drag = async (handle, dx) => {
    const b = await handle.boundingBox();
    await page.mouse.move(b.x + b.width/2, b.y + 50); await page.mouse.down();
    await page.mouse.move(b.x + b.width/2 + dx, b.y + 50,{steps:6}); await page.mouse.up();
  };
  await page.setViewportSize({width:1440,height:900});
  await page.goto(origin+"/?app=note"+(desktop ? "&presentation=desktop" : ""));
  await editor.waitFor();
  await page.evaluate(() => document.documentElement.dataset.theme="graphite");
  const handles=page.getByRole("separator");
  const initial=await bounds();
  assert(await handles.count()===2 && initial[0]===224 && initial[1]===356 && initial[2]>=340,"Wide defaults: "+initial);
  await drag(handles.nth(0),54);
  const first=await bounds();
  assert(first[0]===initial[0]+54 && first[1]===initial[1]-54 && first[2]===initial[2],"First divider must share adjacent width");
  await drag(handles.nth(1),76);
  const changed=await bounds();
  assert(changed[1]===first[1]+76 && changed[2]===first[2]-76,"Second divider must resize the editor");
  await page.reload(); await editor.waitFor();
  assert(JSON.stringify(await bounds())===JSON.stringify(changed),"Saved widths must survive reload");
  await handles.nth(1).focus(); await page.keyboard.press("ArrowLeft");
  assert((await bounds())[1]===changed[1]-16,"Arrow key must adjust the list");
  await page.keyboard.press("End");
  assert((await bounds())[2]>=340,"Editor minimum width");
  await page.keyboard.press("Enter");
  await handles.nth(0).dblclick();
  assert(JSON.stringify(await bounds())===JSON.stringify(initial),"Reset must restore responsive defaults");
  await page.getByRole("heading",{name:"Lumen Notes"}).click();
  if (screenshot) await screenshot("wide");
  const access=state=>page.getByRole("button",{name:"KI-Zugriff auf diese Notiz: "+state});
  await access("Lumen darf lesen").click();
  await page.getByRole("menuitemradio",{name:"Lesen für diese Notiz sperren"}).click();
  await page.getByText("Ungespeicherte Änderungen",{exact:true}).waitFor();
  assert(saves===0 && note.ai_allowed,"A pending choice must not change the saved access");
  await page.getByRole("button",{name:"Speichern",exact:true}).click();
  await page.getByText("Gespeichert · Version 2",{exact:true}).waitFor();
  await access("Für Lumen gesperrt").click();
  await page.getByRole("menuitemradio",{name:"Regel der Sammlung übernehmen"}).click();
  await page.getByRole("button",{name:"Speichern",exact:true}).click();
  await access("Lumen darf lesen").waitFor();
  assert(saves===2 && note.ai_override===null,"Inheritance restored");
  await nav.getByRole("button",{name:/Planung\/Büro/}).first().click();
  await page.getByRole("button",{name:"Lumen-Zugriff auf die Sammlung: Lesen erlaubt"}).click();
  assert(await page.getByRole("menuitemradio",{name:"Erben · Lesen erlaubt"}).getAttribute("aria-checked")==="true","Collection must inherit parent");
  if (screenshot) await screenshot("collection");
  await page.keyboard.press("Escape");
  await page.setViewportSize({width:1000,height:900});
  await page.waitForFunction(()=>document.querySelector("[data-note-layout]")?.dataset.noteLayout==="compact");
  assert(await handles.count()===1,"Compact shows one adjustable boundary");
  const compact=await bounds(); await drag(handles.first(),48);
  assert((await bounds())[1]===compact[1]+48,"Compact drag");
  if (screenshot) await screenshot("compact");
  await page.setViewportSize({width:390,height:844});
  await page.waitForFunction(()=>document.querySelector("[data-note-layout]")?.dataset.noteLayout==="stacked");
  assert(await handles.count()===0,"Mobile stacks the panes");
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),"Mobile overflows");
  if (screenshot) await screenshot("mobile");
  return {initial,changed,compact,saves};
}
