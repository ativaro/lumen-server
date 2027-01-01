// The one dialog for deleting for good (purge.tsx), on the bookmarks' trash: exact list, cancel first, only what was shown.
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
  const tile = (id, name) => ({id, name, url:"https://"+name.toLowerCase()+".example", group:"", position:0, note:"", noted:null,
    state:"unchecked", title:"", checked:null, logo:false, system:null, trashed:true});
  let trash = [tile("one","Rezepte"), tile("two","Fahrplan")], refuse = true;
  await page.route("**/api/**", async route => {
    const request=route.request(), path=new URL(request.url()).pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path==="/api/bookmarks")return json({tiles:[],trash});
    if(path==="/api/bookmarks/check")return json({tiles:[]});
    if(path==="/api/trash/bookmarks"){
      const body=request.postDataJSON();posts.push(body);
      if(body.confirmation){
        if(refuse){refuse=false;return route.fulfill({status:409,json:{detail:"Papierkorb geändert oder leer. Bitte erneut prüfen."}});}
        trash=trash.filter(t=>!body.ids.includes(t.id));return json({deleted:body.ids.length});
      }
      const items=trash.filter(t=>body.all||body.ids.includes(t.id)).map(({id,name})=>({id,name}));
      return json({items,stays:[],confirmation:"reviewed"});
    }
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    if(path==="/api/infrastructure")return json({systems:[]});
    return json([]);
  });
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+"/?app=bookmarks");
  await page.locator(".bm-trash summary").click();
  const dialog=page.locator(".lf-purge[open]");
  const empty=page.getByRole("button",{name:"Papierkorb leeren",exact:true});
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  await empty.click(); await dialog.waitFor();
  const text=await dialog.innerText();
  for(const word of ["2 Einträge endgültig löschen?","nicht zurücknehmen","Serversicherungen","Gespräche behalten ihren Text","Rezepte","Fahrplan"])
    check(text.includes(word),word);
  check(await dialog.evaluate(()=>document.activeElement.textContent==="Abbrechen"),"cancel first");
  await screenshot("purge-desktop");
  await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
  check(posts.length===1&&posts[0].all===true,"preview only");
  await empty.click(); await confirm.click();
  await page.getByRole("alert").getByText("Papierkorb geändert oder leer. Bitte erneut prüfen.",{exact:true}).waitFor();
  check(trash.length===2,"refused");
  await dialog.getByRole("button",{name:"Schließen",exact:true}).click(); await dialog.waitFor({state:"detached"});
  await page.setViewportSize({width:390,height:844});
  await page.locator(".bm-trash li").first().getByRole("button",{name:"Endgültig löschen",exact:true}).click();
  await dialog.waitFor();
  check((await dialog.innerText()).includes("„Rezepte“ endgültig löschen?"),"one by name");
  check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),"narrow dialog");
  await screenshot("purge-phone");
  await confirm.click(); await dialog.waitFor({state:"detached"});
  const last=posts[posts.length-1];
  check(last.confirmation==="reviewed"&&JSON.stringify(last.ids)==='["one"]',"only what was shown");
  await page.getByRole("status").getByText("Endgültig gelöscht.").waitFor();
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
