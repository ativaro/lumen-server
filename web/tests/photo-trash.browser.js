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
  const photos = ["See.jpg","Steg.mov","Projekt.jpg"].map((name,i) => ({
    name,id:"file-"+i,family:"file-"+i,folder_id:i===2?"team":"own",in_project:i===2,
    mime:i===1?"video/quicktime":"image/jpeg",trashed:true,can_write:true,ready:false,
    version:1,revision:1,size:123,created:"2026-11-12",display_time:"2026-11-12"
  }));
  let removed = false;
  await page.route("**/api/**", async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"photos@test.invalid",csrf:"fixture"},can_create:true});
    if(path==="/api/photos/settings")return json({enabled:true,available:true,supported_mimes:[],
      libraries:["own","team"].map(id=>({id,personal:id==="own",enabled:true,available:true,can_write:true,folder_id:id}))});
    if(path==="/api/photos/collections")return json({library:0,favorites:0,trash:removed?2:3,can_empty:true});
    if(path==="/api/photos/albums")return json({items:[],next_cursor:null});
    if(path==="/api/photos/formats")return json({accept:".jpg",formats:[{extension:".jpg",mime:"image/jpeg"}]});
    if(path==="/api/photos")return json({items:url.searchParams.get("trash")==="true"?photos.slice(removed?1:0):[],next_cursor:null,months:[]});
    if(path==="/api/drive/trash"){
      const body=request.postDataJSON();posts.push(body);
      if(body.confirmation){removed=true;return json({deleted:true});}
      const files=body.all?Array.from({length:10000},(_,i)=>({name:"Bild "+i,id:String(i),versions:1})):[{...photos[0],versions:2}];
      return json({files,versions:body.all?10000:2,folders:[],shares:0,confirmation:"reviewed"});
    }
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    return json([]);
  });
  const button = name=>page.getByRole("button",{name,exact:true});
  const dialog=page.getByRole("dialog",{name:/Endgültig löschen|Papierkorb leeren/});
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+"/?app=photos");
  await page.locator(".photos-nav button").filter({hasText:"Papierkorb"}).click();
  await button("See.jpg").waitFor();
  await button("Papierkorb leeren").click();
  await dialog.waitFor();
  check(await dialog.evaluate(d=>document.activeElement.textContent==="Abbrechen"),"cancel first");
  const text=await dialog.innerText(), count=await dialog.getByRole("listitem").count();
  check(count>0 && count<100 && text.replace(/[.’\s,]/g,"").includes(String(10000-count)), "bounded list and remainder");
  await dialog.getByRole("button",{name:/^Alle .* anzeigen$/}).click();
  check(await dialog.getByRole("listitem").count()===10000, "every name on request");
  for(const word of ["Versionen","Vorschauen","Beschriftungen","Auswertungen","Gespräche","Serversicherungen","externen","nicht zurücknehmen"])
    check(text.includes(word),word);
  await screenshot("photo-trash-all");
  await page.keyboard.press("Escape");
  await dialog.waitFor({state:"hidden"});
  check(posts.length===1 && posts[0].all && posts[0].library==="own","preview only");
  await button("Mehrere auswählen").click();
  await button("Projekt.jpg").click();
  check(!(await button("Endgültig löschen").count()),"no project deletion");
  await button("Projekt.jpg").click();
  await button("See.jpg").click();
  await button("Endgültig löschen").click();
  await dialog.waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.evaluate(async ()=>{
    document.documentElement.dataset.theme="atelier";
    await Promise.all(document.getAnimations().filter(a=>a instanceof CSSTransition).map(a=>a.finished));
  });
  check((await dialog.innerText()).includes("See.jpg"),"preview includes selected name");
  check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),"narrow dialog");
  await screenshot("photo-trash-selection");
  await dialog.getByRole("button",{name:"Endgültig löschen",exact:true}).click();
  await dialog.waitFor({state:"hidden"});
  await button("See.jpg").waitFor({state:"hidden"});
  check(posts.length===3 && posts[2].confirmation==="reviewed" && posts[2].library==="own"
    && JSON.stringify(posts[2].files)==='["file-0"]',"only signed selection");
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
