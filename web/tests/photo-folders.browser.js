async page => {
  const origin = new URL(page.url()).origin, checks = [];
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Private loopback only");
  const browser = page.context().browser();
  const photo = { id:"10000000-0000-4000-8000-000000000001", shared_by:"Anna", shared_folder:"lake",
    family:"family", folder_id:"lake", name:"Lake.png", revision:1, version:1, size:120, mime:"image/png",
    created:"2026-01-12T00:00:00Z", ready:true, live_video_id:"movie", trashed:false, can_write:false };
  const png=Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1sAAAAASUVORK5CYII=","base64");
  for (const width of [1440,390]) {
    const ctx = await browser.newContext({viewport:{width,height:900}});
    let visible=true, granted=true, pause=false, release;
    await ctx.addInitScript(width=>{
      localStorage.setItem("lumen-language","de");
      localStorage.setItem("lumen-appearance",width===390?"atelier":"graphite");
      window.EventSource=class extends EventTarget {
        static OPEN=1; readyState=1;
        constructor(){super();window.refresh=(kind="photos.settings")=>this.onmessage?.({data:JSON.stringify({kind,payload:{}})});setTimeout(()=>this.onopen?.(),0);}
        close(){this.readyState=2;}
      };
    },width);
    await ctx.route("**/api/**",async route=>{
      const r=route.request(), url=new URL(r.url()), p=url.pathname;
      const send=json=>route.fulfill({json});
      if(p==="/api/me")return send({user:{id:"bert",name:"Bert",email:"b@test.invalid",csrf:"test"},can_create:true});
      if(p==="/api/photos/settings")return send({enabled:false,available:false,libraries:[],supported_mimes:[],shared:granted?[{id:"lake",name:"Lake",shared_by:"Anna",visible}]:[]});
      if(p.endsWith("/settings/shared/lake")){visible=r.postDataJSON().visible;return send({});}
      if(p==="/api/photos"){
        const items=visible&&granted?[photo]:[];
        if(pause){pause=false;await new Promise(resolve=>{release=resolve;});}
        return send({items,next_cursor:null,months:[]});
      }
      if(p.endsWith(photo.id))return send(photo);
      if(p.endsWith("/movie"))return send({...photo,id:"movie",mime:"video/quicktime",metadata:{}});
      if(p.endsWith("/thumbnails")){
        const form=new FormData();
        form.append(photo.id,new Blob([png],{type:"image/png"}),"thumbnail");
        const response=new Response(form);
        return route.fulfill({contentType:response.headers.get("content-type"),body:Buffer.from(await response.arrayBuffer())});
      }
      if(p.endsWith("/thumbnail")||p.endsWith("/preview"))return route.fulfill({contentType:"image/png",body:png});
      if(p==="/api/notifications")return send({items:[],unread:0});
      if(p==="/api/provider")return send({configured:false});
      return send({items:[],next_cursor:null});
    });
    const a=await ctx.newPage(), b=await ctx.newPage();
    for(const tab of [a,b]){
      tab.setDefaultTimeout(5000);
      await tab.goto(origin+"/?app=photos");
      await tab.locator(".photos-card").getByText("Von Anna",{exact:true}).first().waitFor();
    }
    await a.locator(".photos-card img").first().waitFor();
    await a.screenshot({path:`output/playwright/photo-folder-${width}.png`});
    await a.locator(".photos-card").first().click();
    await a.locator("dialog.photo-lightbox[open]").getByLabel("In meinen Fotos zeigen").waitFor();
    await a.screenshot({path:`output/playwright/photo-folder-view-${width}.png`});
    await a.keyboard.press("Escape");
    await a.getByRole("button",{name:"Bilddetails",exact:true}).click();
    await a.locator(".photos-card").first().click();
    await a.locator(".photos-detail").getByText("Von Anna",{exact:true}).waitFor();
    await a.getByRole("button",{name:"Live Photo abspielen"}).click();
    await a.locator(".photos-detail video[src*='/movie/playback']").waitFor();
    checks.push({label:"Reader "+width,passed:!await a.getByText("In den Papierkorb",{exact:true}).count() &&
      await a.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)});
    checks.push({label:"Checkbox beside its words "+width,passed:await a.getByLabel("In meinen Fotos zeigen").first()
      .evaluate(n=>getComputedStyle(n.parentElement).flexDirection==="row")});
    await a.getByLabel("In meinen Fotos zeigen").first().click();
    await a.locator(".photos-card").first().waitFor({state:"detached"});
    if(await a.getByLabel("In meinen Fotos zeigen").first().isChecked())throw Error("Hidden folder still checked");
    await a.getByLabel("In meinen Fotos zeigen").first().click();
    await a.locator(".photos-card").first().waitFor();
    pause=true;
    await b.evaluate(()=>window.refresh());
    for(let i=0;i<100&&!release;i++)await b.waitForTimeout(20);
    if(!release)throw Error("Second tab did not start loading");
    granted=false;
    for(const tab of [a,b])await tab.evaluate(()=>window.refresh());
    for(const tab of [a,b])await tab.locator(".photos-card").first().waitFor({state:"detached"});
    release();
    await b.waitForTimeout(400);
    checks.push({label:"Late page after revoke "+width,passed:!await b.getByText(/Lake.png|Von Anna/).count()});
    await Promise.all([a.close(), b.close()]);
    await ctx.close();
  }
  // Without a library of her own, beside a picture of Anna's that has no preview.
  {
    const ctx = await browser.newContext({viewport:{width:1440,height:900}});
    await ctx.addInitScript(()=>localStorage.setItem("lumen-language","de"));
    const dead={...photo,ready:false,live_video_id:null,can_write:true,task:null};
    await ctx.route("**/api/**",async route=>{
      const url=new URL(route.request().url()), p=url.pathname, send=json=>route.fulfill({json});
      if(p==="/api/me")return send({user:{id:"bert",name:"Bert",email:"b@test.invalid",csrf:"test"},can_create:true});
      if(p==="/api/photos/settings")return send({enabled:false,available:false,libraries:[],supported_mimes:[],shared:[{id:"lake",name:"Lake",shared_by:"Anna",visible:true}]});
      if(p==="/api/photos")return send({items:[dead],next_cursor:null,months:[],processor_ready:true});
      if(p.endsWith("/photos/"+photo.id))return send(dead);
      if(p==="/api/notifications")return send({items:[],unread:0});
      if(p==="/api/provider")return send({configured:false});
      return send({items:[],next_cursor:null});
    });
    const d=await ctx.newPage();
    d.setDefaultTimeout(5000);
    await d.goto(origin+"/?app=photos");
    await d.locator(".photos-card").waitFor();
    await d.waitForTimeout(600);
    checks.push({label:"No endless wait for another's preview",passed:!await d.getByText("Vorschauen werden im Hintergrund erstellt").count()});
    checks.push({label:"Her own library is one link away",passed:await d.locator('a[href="/?app=settings&section=photos"]').count()===1});
    await d.locator(".photos-card").click();
    await d.locator("dialog.photo-lightbox[open]").getByRole("button",{name:"In den Papierkorb",exact:true}).click();
    checks.push({label:"Where a shared photo comes back",passed:await d.locator("dialog.photos-dialog[open]").getByText(/Papierkorb von Lumen Drive/).count()===1});
    await ctx.close();
  }
  // Her own library beside a shared folder: news reads the list again, it does not start Photos anew.
  const ctx = await browser.newContext({viewport:{width:1440,height:900}});
  let visible=true, granted=true, gone=false, pause=false, release, reads={settings:0,feed:[]};
  const own={...photo,id:"20000000-0000-4000-8000-000000000002",shared_by:undefined,shared_folder:undefined,
    folder_id:"mine",name:"Own.mp4",mime:"video/mp4",can_write:true,live_video_id:null};
  const old={...own,id:"30000000-0000-4000-8000-000000000003",name:"Old.mp4"};
  const months=[{month:"2026-01",count:2},{month:"2025-05",count:1}];
  await ctx.addInitScript(()=>{
    localStorage.setItem("lumen-language","de");
    window.EventSource=class extends EventTarget {
      static OPEN=1; readyState=1;
      constructor(){super();window.refresh=(kind="photos.settings")=>this.onmessage?.({data:JSON.stringify({kind,payload:{}})});setTimeout(()=>this.onopen?.(),0);}
      close(){this.readyState=2;}
    };
  });
  await ctx.route("**/api/**",async route=>{
    const r=route.request(), url=new URL(r.url()), p=url.pathname, q=url.searchParams;
    const send=(json,status=200)=>route.fulfill({status,json});
    if(p==="/api/me")return send({user:{id:"bert",name:"Bert",email:"b@test.invalid",csrf:"test"},can_create:true});
    if(p==="/api/photos/settings"){reads.settings++;return send({enabled:true,available:true,supported_mimes:[],
      libraries:[{id:"mine",enabled:true,available:true,personal:true,folder_id:"mine",revision:1,can_manage:true}],
      shared:granted?[{id:"lake",name:"Lake",shared_by:"Anna",visible}]:[]});}
    if(p.endsWith("/settings/shared/lake")){visible=r.postDataJSON().visible;return send({});}
    if(p==="/api/photos"&&!q.has("warm")){
      reads.feed.push(url.search);
      const shared=visible&&granted?[photo]:[];
      if(q.has("at")&&gone)return send({detail:"Die Fotoauswahl ist nicht mehr verfügbar. Bitte neu laden."},404);
      if(q.has("before"))return send({items:[own,...shared],previous_cursor:own.id,next_cursor:old.id,months});
      if(q.get("month")==="2025-05")return send({items:[old],previous_cursor:old.id,next_cursor:null,months});
      const items=[own,...shared,...(q.has("at")?[old]:[])];
      if(pause){pause=false;await new Promise(resolve=>{release=resolve;});}
      return send({items,previous_cursor:null,next_cursor:null,months});
    }
    if(p.endsWith(own.id+"/labels"))return send({caption:"",rating:0,revision:0,updated:null});
    for(const item of [photo,own,old])if(p.endsWith("/photos/"+item.id))return send(item);
    if(p.endsWith("/thumbnails")){
      const form=new FormData();
      for(const id of url.searchParams.getAll("ids").flatMap(v=>v.split(",")))form.append(id,new Blob([png],{type:"image/png"}),"thumbnail");
      const response=new Response(form);
      return route.fulfill({contentType:response.headers.get("content-type"),body:Buffer.from(await response.arrayBuffer())});
    }
    if(p.endsWith("/thumbnail")||p.endsWith("/preview"))return route.fulfill({contentType:"image/png",body:png});
    if(p==="/api/notifications")return send({items:[],unread:0});
    if(p==="/api/provider")return send({configured:false});
    if(p==="/api/photos/timeline")return send({today:"01-20",timezone:"UTC",next_cursor:null,undated:0,memory:{count:0,cover_id:null},
      years:[{year:2026,count:1,cover_id:own.id},...(granted?[{year:2019,count:3,cover_id:photo.id}]:[])]});
    return send({items:[],next_cursor:null});
  });
  const c=await ctx.newPage();
  c.setDefaultTimeout(5000);
  await c.goto(origin+"/?app=photos");
  const tile=name=>c.locator(".photos-card").filter({hasText:name});
  await tile("Own.mp4").waitFor();
  await tile("Lake.png").waitFor();
  await c.waitForTimeout(600);
  const news=async kind=>{await c.evaluate(kind=>window.refresh(kind),kind);await c.waitForTimeout(900);};

  await c.getByRole("button",{name:"Mehrere auswählen"}).click();
  await tile("Own.mp4").click();
  await news("file.updated");
  checks.push({label:"Selection survives a changed file",passed:await c.locator(".photo-bulk p").count()===1&&
    /^1 /.test(await c.locator(".photo-bulk p").first().innerText())});
  if(await c.locator(".photo-bulk").count())await c.getByRole("button",{name:"Auswahl beenden"}).click();

  const details=c.getByRole("button",{name:"Bilddetails",exact:true});
  if(await details.getAttribute("aria-pressed")!=="true")await details.click();
  await tile("Own.mp4").click();
  const caption=c.locator(".photo-labels textarea");
  await caption.fill("halb getippt");
  await news("photos.settings");
  checks.push({label:"Half typed caption survives news",passed:await caption.count()===1&&await caption.inputValue()==="halb getippt"});

  reads={settings:0,feed:[]};
  for(let i=0;i<8;i++){await c.evaluate(()=>window.refresh());await c.waitForTimeout(20);}
  await c.waitForTimeout(900);
  checks.push({label:"A burst of news is read once ("+reads.settings+" settings, "+reads.feed.length+" lists)",
    passed:reads.settings<=2&&reads.feed.length<=2});

  await tile("Lake.png").click();
  await c.locator(".photos-detail").getByText("Von Anna",{exact:true}).waitFor();
  await c.getByLabel("In meinen Fotos zeigen").first().click();
  await c.waitForTimeout(900);
  checks.push({label:"Hidden folder leaves without any news",passed:!await tile("Lake.png").count()&&!!await tile("Own.mp4").count()});
  visible=true;
  await news("photos.settings");

  await c.locator(".photos-month-jump select").selectOption("2025-05");
  await tile("Old.mp4").waitFor();
  await c.locator(".photos-newer").click();
  await tile("Own.mp4").waitFor();
  gone=true; reads.feed=[];
  await news("file.updated");
  checks.push({label:"A thrown away anchor is read without it",passed:reads.feed.some(v=>v.includes("at="))&&
    !!await tile("Own.mp4").count()&&!await c.getByText("Die Fotoauswahl ist nicht mehr verfügbar").count()});
  gone=false;
  await c.reload();
  await tile("Lake.png").waitFor();
  await c.waitForTimeout(600);

  await c.getByRole("button",{name:"Rückblicke",exact:true}).click();
  await c.getByRole("button",{name:/2019/}).waitFor();
  granted=false;
  await news("photos.settings");
  checks.push({label:"Revoked years leave an open look back",passed:!await c.getByRole("button",{name:/2019/}).count()&&
    !!await c.getByRole("button",{name:/2026/}).count()});
  granted=true;
  await c.reload();
  await tile("Lake.png").waitFor();
  await c.waitForTimeout(600);

  pause=true; release=undefined;
  await c.evaluate(()=>window.refresh());
  for(let i=0;i<100&&!release;i++)await c.waitForTimeout(20);
  if(!release)throw Error("The list did not start loading");
  granted=false;
  await news("photos.settings");
  release();
  await c.waitForTimeout(400);
  checks.push({label:"Revoked beside her own, late page",passed:!await c.getByText(/Lake.png|Von Anna/).count()&&
    !!await tile("Own.mp4").count()});
  await ctx.close();
  // The runner only counts what is thrown.
  const failed=checks.filter(c=>!c.passed).map(c=>c.label);
  if(failed.length)throw Error(failed.join("; "));
  return checks.length+" checks";
}
