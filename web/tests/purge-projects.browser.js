// "Papierkorb leeren" and "Endgültig löschen" for projects, project tasks and the Vault, on a desktop and on a phone:
// one dialog, cancel first, exactly what was shown. The Vault runs its real crypto; the server is a stand-in.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const check = (value, msg) => { if (!value) throw Error(msg); };
  const faults = [], errors = [], posts = {}, versions = [], blobs = {};
  let refuse = false;
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(20000);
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
  const project={id:"p1",title:"Altes Vorhaben",notes:"",archived:true,revision:2,role:"manager",updated:"2026-12-01T10:00:00Z"};
  const live={...project,id:"p2",title:"Laufendes",archived:false};
  const todo={id:"t1",project_id:"p2",title:"Alte Aufgabe",notes:"",done:false,due:null,archived:true,revision:2,code_entry_id:null,code_revision:null,action:null,reminder:null,last_action:null};
  await page.route("**/api/**", async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path.startsWith("/api/trash/")){
      const body=request.postDataJSON(), kind=path.split("/").pop();
      (posts[kind] ||= []).push(body);
      if(body.confirmation){
        if(refuse){refuse=false;return route.fulfill({status:409,json:{detail:"Papierkorb geändert oder leer. Bitte erneut prüfen."}});}
        return json({deleted:body.ids.length});
      }
      const ids=body.ids||[kind==="projects"?"p1":"t1"];
      return json({items:ids.map(id=>({id,name:id==="p1"?project.title:todo.title})),stays:[],confirmation:"reviewed",goes:path.endsWith("/projects")?3:0});
    }
    if(path==="/api/project-collections")return json({items:[project,live],next_offset:null});
    if(path.endsWith("/members"))return json({revision:2,owner_id:"viewer",items:[{id:"viewer"},{id:"a"},{id:"b"}]});
    if(path==="/api/project-collections/p1")return json({project,links:[],next_offset:null});
    if(path==="/api/project-collections/p2")return json({project:live,links:[],next_offset:null});
    if(path==="/api/project-collections/p2/tasks")return json({items:url.searchParams.get("trashed")==="true"?[todo]:[]});
    if(path==="/api/vault/storage")return json({ready:true,configured:true,state:"ready",legacy:0,admin:false});
    if(path==="/api/vault/personal/versions")return json(versions);
    const made=path.match(/^\/api\/vault\/personal\/versions\/([^/]+)(\/content)?$/);
    if(made){
      if(made[2])return route.fulfill({body:blobs[made[1]],contentType:"application/octet-stream"});
      const bytes=request.postDataBuffer(), id=made[1];
      blobs[id]=bytes;
      versions.forEach(v=>v.current=false);
      const sha256=[...new Uint8Array(await crypto.subtle.digest("SHA-256",bytes))].map(b=>b.toString(16).padStart(2,"0")).join("");
      const version={id,parent:null,current:true,sha256,created:new Date().toISOString(),size:bytes.length};
      versions.unshift(version);
      return json({applied:true,version});
    }
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    if(path==="/api/chats/linked")return json({places:[],chats:[],names:{}});
    if(path.endsWith("/question-sources"))return json({project:path.includes("/p1/")?project:live,items:[],next_offset:null});
    if(path.endsWith("/conversations"))return json({items:[],next_offset:null});
    return json([]);
  });
  const dialog=page.locator(".lf-purge[open]");
  // The focus comes back to the button that asked; a refusal is on the screen whatever the page reads again.
  const focused=async name=>{ if(!await page.evaluate(()=>document.activeElement.tagName==="BUTTON"&&document.activeElement.textContent.trim()==="Endgültig löschen"))faults.push(name+": focus lost, on "+await page.evaluate(()=>document.activeElement.outerHTML.slice(0,80))); };
  const button=name=>page.getByRole("button",{name,exact:true});
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  const fits=async name=>check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),name+": page scrolls sideways");
  async function shown(name, words){
    await dialog.waitFor();
    for(const word of ["nicht zurücknehmen",...words]) await dialog.getByText(word).first().waitFor().catch(()=>{throw Error(name+": "+word)});
    check(await dialog.evaluate(()=>document.activeElement.textContent==="Abbrechen"),name+": cancel first");
    check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),name+": narrow dialog");
    await screenshot(name);
  }
  for(const [width,height,size] of [[1440,960,"desktop"],[390,844,"phone"]]){
    await page.setViewportSize({width,height});

    await page.goto(origin+"/?app=projects");
    await page.locator(".lpc-filters").getByRole("button",{name:"Papierkorb",exact:true}).click();
    await button("Papierkorb leeren").waitFor(); await screenshot("projects-button-"+size);
    await button("Papierkorb leeren").click();
    await shown("projects-"+size,["Altes Vorhaben","2 Mitglieder verlieren den Eintrag.","3 Aufgaben und Vorhaben werden mitgelöscht."]);
    await confirm.click(); await dialog.waitFor({state:"detached"});
    check(posts.projects.at(-1).confirmation==="reviewed"&&posts.projects.at(-1).ids[0]==="p1","projects: "+JSON.stringify(posts.projects.at(-1)));
    await page.getByRole("button",{name:"Altes Vorhaben",exact:true}).click();
    await button("Endgültig löschen").waitFor(); await screenshot("project-one-button-"+size);
    await button("Endgültig löschen").click();
    await shown("project-one-"+size,["2 Mitglieder verlieren den Eintrag."]);
    await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
    await focused("projects-"+size);
    await fits("projects");

    await page.goto(origin+"/?app=projects");
    await page.getByRole("button",{name:"Laufendes",exact:true}).click();
    await page.locator(".lpj-tabs").getByRole("button",{name:"Aufgaben"}).click();
    await button("Papierkorb").click();
    await button("Papierkorb leeren").waitFor(); await screenshot("tasks-button-"+size);
    await button("Papierkorb leeren").click();
    await shown("tasks-"+size,["Alte Aufgabe"]);
    refuse=true;
    await confirm.click();
    const refusal=page.getByText("Papierkorb geändert oder leer. Bitte erneut prüfen.");
    await page.waitForTimeout(1000);
    if(!await refusal.first().isVisible())faults.push("tasks-"+size+": refusal not visible");
    else{ await screenshot("tasks-refused-"+size); }
    await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
    await button("Papierkorb leeren").click(); await dialog.waitFor(); await confirm.click(); await dialog.waitFor({state:"detached"});
    check(posts["project-tasks"].at(-1).project==="p2","tasks name the project");
    await page.locator(".lpt-row-body").first().click();
    await button("Endgültig löschen").scrollIntoViewIfNeeded(); await screenshot("tasks-one-button-"+size);
    await button("Endgültig löschen").click(); await dialog.waitFor();
    await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
    await fits("tasks");

    await page.goto(origin+"/?app=vault");
    // The development server may reload the page once, when the worker first asks for its libraries: then try again.
    for(let attempt=0;;attempt++){
      try{
        await page.getByLabel("Masterpassphrase").fill("synthetic browser passphrase");
        if(!versions.length){
          await page.getByLabel("Passphrase wiederholen").fill("synthetic browser passphrase");
          await button("Tresor erstellen").click();
        }else await button("Entsperren").click();
        await button("Neuer Eintrag").waitFor({timeout:8000});
        break;
      }catch(e){ if(attempt>1)throw e; }
    }
    for(const name of ["Erster "+size,"Zweiter "+size]){
      await button("Neuer Eintrag").click();
      await page.getByLabel("Titel",{exact:true}).fill(name);
      await button("Verschlüsselt speichern").click();
      await page.getByText("Verschlüsselt gespeichert.").waitFor();
      await button("In den Papierkorb").click();
      await button("Wiederherstellen").waitFor();
    }
    await page.locator(".vault-sidebar").getByRole("button",{name:"Papierkorb"}).click();
    await button("Endgültig löschen").scrollIntoViewIfNeeded(); await screenshot("vault-one-button-"+size);
    await button("Endgültig löschen").click();
    await shown("vault-one-"+size,["Zweiter "+size,"Frühere Tresorfassungen enthalten den Eintrag noch."]);
    await confirm.click(); await dialog.waitFor({state:"detached"});
    await page.locator(".vault-entry-row",{hasText:"Zweiter "+size}).waitFor({state:"detached"});
    await button("Papierkorb leeren").scrollIntoViewIfNeeded(); await screenshot("vault-all-button-"+size);
    await button("Papierkorb leeren").click();
    await shown("vault-all-"+size,["Erster "+size]);
    await confirm.click(); await dialog.waitFor({state:"detached"});
    await page.locator(".vault-entry-row").first().waitFor({state:"detached"});
    check(await button("Papierkorb leeren").count()===0,"vault: the bin is empty");
    await screenshot("vault-empty-"+size);
    await fits("vault");
  }
  check(!faults.length,faults.join(" | "));
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
