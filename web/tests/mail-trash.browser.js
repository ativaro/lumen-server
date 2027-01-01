// The provider's trash folder (inbox-mail-trash.tsx): number and first names, cancel first, portions one by one.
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
  let rows = [1,2,3].map(uid=>({reference_id:"mail-"+uid, reference_revision:1, account_id:"account", folder:"Trash", uid, validity:"7",
    subject:"Altes Angebot "+uid, sender:"Nordlicht <team@example.test>", sent:"2026-12-29T06:10:00Z", unread:false, favorite:false,
    snoozed_until:null, followup_at:null, wait_for_reply:false}));
  await page.route("**/api/**", async route => {
    const request=route.request(), path=new URL(request.url()).pathname;
    const json = data=>route.fulfill({json:data});
    if(path==="/api/me")return json({user:{id:"viewer",name:"Test",email:"trash@test.invalid",csrf:"fixture"},can_create:true});
    if(path==="/api/inbox/accounts")return json([{id:"account",title:"Persönliche Post",address:"synthetic@example.test",preferences:{trash_folder:"Trash"},revision:1}]);
    if(path==="/api/inbox/preferences")return json({poll_minutes:0,default_account:"account"});
    if(path.endsWith("/folders"))return json({folders:[{id:"INBOX",name:"Posteingang"},{id:"Trash",name:"Trash"}]});
    if(path==="/api/inbox/accounts/account/messages")return json({messages:rows,before:null});
    if(path.endsWith("/sync"))return json({revision:1,folders_total:2,folders_done:2,complete:true,limited:false,error:""});
    if(path==="/api/inbox/labels")return json({items:[]});
    if(path==="/api/trash/mail"){
      const body=request.postDataJSON();posts.push(body);
      if(body.confirmation){
        // She goes on to the inbox while the portions still run.
        if(body.uids[0]===3)await page.getByLabel("Postansicht").selectOption("inbox");
        const gone=rows.filter(r=>body.uids.includes(r.uid)).map(r=>r.reference_id);
        rows=rows.filter(r=>!body.uids.includes(r.uid));
        return json({deleted:body.uids.length,left:0,marked:false,forgotten:gone});
      }
      return json({total:3,names:["Altes Angebot 3","Altes Angebot 2"],folder:"Trash",validity:7,
        portions:[{uids:[1,2],confirmation:"a"},{uids:[3],confirmation:"b"}]});
    }
    if(path==="/api/sync-preferences")return json({enabled:false,revision:1,profile:{}});
    if(path==="/api/persona")return json({presets:[],profile:{}});
    if(path==="/api/infrastructure")return json({systems:[]});
    return json([]);
  });
  await page.setViewportSize({width:1440,height:960});
  await page.goto(origin+"/?app=inbox");
  await page.getByRole("button",{name:"Weitere Ordner",exact:true}).click();
  await page.locator(".li-mailboxes").getByRole("button",{name:"Papierkorb",exact:true}).click();
  const empty=page.getByRole("button",{name:"Papierkorb leeren",exact:true});
  const dialog=page.locator(".lf-purge[open]");
  const confirm=dialog.getByRole("button",{name:"Endgültig löschen",exact:true});
  await screenshot("mail-trash-desktop");
  await empty.click(); await dialog.waitFor();
  const text=await dialog.innerText();
  for(const word of ["3 Einträge endgültig löschen?","nicht zurücknehmen","bei synthetic@example.test gelöscht","Beim Mailanbieter gibt es kein Zurück","Angaben zu den Mails","Altes Angebot 3","1 weiterer Eintrag"])
    check(text.includes(word),word);
  check(await dialog.evaluate(()=>document.activeElement.textContent==="Abbrechen"),"cancel first");
  await screenshot("mail-trash-dialog");
  await page.keyboard.press("Escape"); await dialog.waitFor({state:"detached"});
  check(posts.length===1,"asked only");
  await page.setViewportSize({width:390,height:844});
  await empty.click(); await dialog.waitFor();
  check(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth+1),"narrow dialog");
  await screenshot("mail-trash-phone");
  await confirm.click(); await dialog.waitFor({state:"detached"});
  await page.getByRole("status").getByText("3 Mails endgültig gelöscht.").waitFor();
  check(JSON.stringify(posts.slice(2).map(p=>[p.uids,p.confirmation,p.validity,p.folder]))==='[[[1,2],"a",7,"Trash"],[[3],"b",7,"Trash"]]',"portions as shown");
  await screenshot("mail-trash-done");
  check(!errors.length,errors.join(" | "));
  return {passed:true};
}
