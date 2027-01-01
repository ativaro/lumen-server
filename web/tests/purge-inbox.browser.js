// "Papierkorb leeren" and "Endgültig löschen" in the calendar, contacts, drafts and tasks of the Inbox: each bin
// offers them through the one dialog (purge.tsx) and sends exactly what was shown, on a desktop and on a phone.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const check = (value, msg) => { if (!value) throw Error(msg); };
  const errors = [], posts = {};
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
  const account = {id:"a1",title:"Post",address:"me@test.invalid",preferences:{},can_manage:true,username:"me"};
  const draft=id=>({id,account_id:"a1",recipients:["x@test.invalid"],subject:id==="one"?"Alter Entwurf":"Entwurf "+id,state:"declined",revision:2,detail:""});
  let refuse = "";
  await page.route("**/api/**", async route => {
    const request=route.request(), url=new URL(request.url()), path=url.pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path.startsWith("/api/trash/")){
      const body=request.postDataJSON(), kind=path.split("/").pop();
      (posts[kind] ||= []).push(body);
      if(refuse&&(refuse==="first")===!body.confirmation){refuse="";return route.fulfill({status:409,json:{detail:"Papierkorb geändert oder leer. Bitte erneut prüfen."}});}
      if(body.confirmation)return json({deleted:body.ids.length});
      const ids=body.ids||["one","two"];
      return json({items:ids.map(id=>({id,name:"Eintrag "+id})),stays:[],confirmation:"reviewed"});
    }
    if(path==="/api/inbox/accounts")return json([account]);
    if(path.startsWith("/api/inbox/accounts/")||path==="/api/inbox/labels"||path.startsWith("/api/inbox/messages"))return json({messages:[],items:[],folders:[],next:null,validity:1,unread:0});
    if(path==="/api/inbox/contacts")return json({items:url.searchParams.get("trash")==="true"?[{id:"one",revision:2,name:"Alter Kontakt",email:"",organization:"",phone:"",note:"",favorite:false,trashed:true}]:[],next:null});
    if(path==="/api/inbox/tasks")return json({items:url.searchParams.get("trash")==="true"?[{id:"one",operation_id:"o",title:"Alte Aufgabe",due:null,done:false,trashed:true,state:"ready",revision:2,source_id:null}]:[],next:null});
    if(path==="/api/inbox/tasks/one/content")return json({body:"Text"});
    if(path==="/api/inbox/drafts")return json(url.searchParams.get("before")?[draft("older")]:Array.from({length:100},(_,i)=>draft(i?"p"+i:"one")));
    if(path==="/api/calendar/overview"||path==="/api/calendar/local")return json([{id:"c1",title:"Verein",role:"owner",source:"native",revision:1,archived:false}]);
    if(path==="/api/calendar/local/c1/trash")return json({items:[{id:"e1",calendar_id:"c1",title:"Alter Termin",start:"2026-10-20T18:00:00+02:00",end:"2026-10-20T19:00:00+02:00",revision:2,occurrence_key:"2026-10-20T16:00:00+00:00"}],next:null});
    if(path==="/api/calendar/proposals")return json([]);
    if(path==="/api/inbox/preferences/calendar")return json({revision:1,colors:{},event_styles:{},visible:null,view:"month",week_start:"monday"});
    if(path.startsWith("/api/calendar/"))return json({items:[],next:null,limited:false});
    if(path==="/api/inbox/preferences")return json({revision:1,saved_searches:[],recipient_groups:[],templates:[],calendar:{colors:{},event_styles:{},visible:null,view:"month"},week_start:"monday"});
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    if(path==="/api/chats/linked")return json({places:[],chats:[],names:{}});
    return json([]);
  });
  const dialog=page.locator(".lf-purge[open]");
  const button=(name)=>page.getByRole("button",{name,exact:true});
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  // Empties the whole bin, then one entry by its own button; both send exactly what the dialog showed.
  async function both(kind, one, ids, shot){
    await button("Papierkorb leeren").first().waitFor();
    await screenshot(kind+"-list-"+(await page.evaluate(()=>innerWidth<600?"phone":"desktop")));
    // A refusal is on the screen, at the first call and at the confirmation, whatever the page reads again.
    for(const at of ["first","confirmation"]){
      refuse=at;
      await button("Papierkorb leeren").first().click();
      if(at==="confirmation")await confirm.click();
      await page.getByRole("alert").getByText("Papierkorb geändert oder leer. Bitte erneut prüfen.",{exact:true}).waitFor().catch(()=>{throw Error(kind+": refusal not visible, "+at)});
      await page.waitForTimeout(500);
      await button("Schließen").click(); await dialog.waitFor({state:"detached"});
    }
    await button("Papierkorb leeren").first().click(); await dialog.waitFor().catch(e=>{throw Error(kind+": "+e.message)});
    check(await dialog.evaluate(()=>document.activeElement.textContent==="Abbrechen"),kind+": cancel first");
    await screenshot(shot);
    await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
    await one(); await dialog.waitFor();
    check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),kind+": narrow dialog");
    await confirm.click(); await dialog.waitFor({state:"detached"});
    const last=posts[kind][posts[kind].length-1];
    check(last.confirmation==="reviewed"&&JSON.stringify(last.ids)===JSON.stringify(ids),kind+": "+JSON.stringify(last));
  }
  const fits=async kind=>check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),kind+": page scrolls sideways");
  for(const [width,height,size] of [[1440,960,"desktop"],[390,844,"phone"]]){
    await page.setViewportSize({width,height});

    await page.goto(origin+"/?app=inbox&area=contacts");
    await button("Papierkorb").click();
    await page.getByText("Alter Kontakt").first().waitFor();
    await both("contacts",async()=>{await page.locator(".li-contact-row").click();await button("Endgültig löschen").waitFor();await screenshot("contacts-detail-"+size);await button("Endgültig löschen").click();},["one"],"contacts-"+size);
    await fits("contacts");

    await page.goto(origin+"/?app=inbox&area=tasks");
    await button("Papierkorb").click();
    await page.getByText("Alte Aufgabe").first().waitFor();
    await both("tasks",async()=>{await page.locator(".li-task-row .inbox-message").click();await button("Endgültig löschen").waitFor();await screenshot("tasks-detail-"+size);await button("Endgültig löschen").click();},["one"],"tasks-"+size);
    await fits("tasks");

    await page.goto(origin+"/?app=inbox");
    // A phone picks the folder from the list, a desktop from the sidebar.
    if(size==="phone")await page.getByLabel("Postansicht").selectOption("drafts"); else await button("Entwürfe").first().click();
    await page.locator(".li-drafts").getByRole("button",{name:"Papierkorb",exact:true}).click();
    // The dev server mounts twice and drops the first load; reading again is what the button is for.
    await button("Aktualisieren").click();
    await page.getByText("Alter Entwurf").waitFor();
    await both("drafts",()=>page.locator(".li-drafts").getByRole("button",{name:"Endgültig löschen",exact:true}).first().click(),["one"],"drafts-"+size);
    await fits("drafts");
    check(posts.drafts.some(body=>body.ids?.length===101&&!body.confirmation),"drafts: the older pages belong to the bin");

    await page.goto(origin+"/?app=inbox&area=calendar");
    await page.locator(".li-calendar-options>summary").click();
    await button("Papierkorb").click();
    await page.getByText("Alter Termin").waitFor();
    await screenshot("calendar-list-"+size);
    await both("calendar",()=>button("Endgültig löschen").click(),["e1/2026-10-20T16:00:00+00:00"],"calendar-"+size);
    check(posts.calendar.every(body=>body.calendar==="c1"),"the calendar is named");
    await fits("calendar");
  }
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
