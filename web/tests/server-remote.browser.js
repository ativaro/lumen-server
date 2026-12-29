async (page, capture) => {
  const here = new URL(page.url()).origin;
  await page.unrouteAll({behavior:"wait"});
  const check = (ok, hint) => { if (!ok) throw Error(hint); };
  let admin = true, language = "de", appearance = "graphite", https = true;
  let cluster = false, installation = "https://home.invalid";
  let available = true, outdated = false, ownCA = true, refusal = "", polls = 0, silent = false;
  const waiting = "Der Update-Dienst antwortet gerade nicht. Die Seite versucht es weiter.";
  const calls = [];
  await page.route("**/lumen-server-ca.crt", route => route.fulfill({
    body: ownCA ? "-----BEGIN CERTIFICATE-----\nfixture" : "<html></html>"
  }));
  const row = {id:"tailscale", revision:0, state:"off", download:true, bytes:63942099, address:"", management:"", retained:false};
  const bird={...row,id:"netbird",bytes:21376633};
  const providers = [row,bird];
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/api/events/stream") return route.fulfill({contentType:"text/event-stream",body:": test\n\n"});
    if (path === "/api/server-remote") {
      check(admin && request.method() === "POST", "Only the administration page may reconcile addresses");
      const body = request.postDataJSON();
      if (body.op === "sync") polls++;
      if (silent) return route.fulfill({status:503,json:{detail:waiting}});
      if(body.op !== "sync") {
        if (refusal) return route.fulfill({status:409,json:{detail:refusal}});
        const item = providers.find(p=>p.id===body.provider);
        check(body.revision === item.revision,"Outdated change");
        calls.push(body);
        item.revision++; item.download=false;
        item.state = body.op === "enable" ? "online" : "off";
        item.retained = body.op !== "forget";
        item.address = body.op === "enable" ? (item===bird?"https://lumen.example.netbird.cloud:18443":"https://lumen.example.ts.net") : "";
        if (item===bird) item.management=body.management || "";
      }
      return route.fulfill({json:{https,available,outdated,cluster,installation,providers}});
    }
    const data = {
      "/api/me":{user:{id:"1",name:"Alex",email:"alex@example.invalid",csrf:"fixture",admin}},
      "/api/health":{worker:true}, "/api/notifications":{items:[],unread:0,next:null},
      "/api/sync-preferences":{enabled:false,revision:0,profile:{language,appearance}}
    };
    return route.fulfill({json:data[path] ?? []});
  });
  await page.addInitScript(() => {
    const q=new URLSearchParams(location.search);
    localStorage.setItem("lumen-language",q.get("lang") || "de");
    localStorage.setItem("lumen-appearance",q.get("theme") || "graphite");
  });
  const url=here+"/?app=settings&section=remote";
  const shell=page.locator(".settings-layout"), screen=shell.locator(".server-remote");
  const ts=screen.locator('[data-provider="tailscale"]');
  const nb=screen.locator('[data-provider="netbird"]');
  const shot=async label=>{
    check(await screen.evaluate(el=>el.scrollWidth<=el.clientWidth+1),"Overflow");
    if(capture) await capture(label);
  };
  await page.setViewportSize({width:1440,height:990});
  await page.goto(here+"/?app=settings");
  await shell.getByRole("button",{name:"Verwaltung",exact:true}).click();
  await shell.locator(".settings-main").getByRole("button",{name:"Unterwegs",exact:true}).click({timeout:4500});
  await ts.waitFor();
  check((await ts.textContent()).includes("64 MB"),"Download size before click");
  await page.evaluate(()=>document.fonts.ready);
  await nb.locator('a[href="/geraet-einrichten"]').waitFor();
  await shot("graphite-1440-start");
  check((await screen.textContent()).includes("genügt"),"Explain that one provider is enough");
  check((await screen.textContent()).includes("Über Tailscale und NetBird werden Ton und Bild von Besprechungen nicht übertragen."),"Say that meetings have no sound or picture this way");
  check(await screen.locator("a[download]").count()===1, "Missing guide");
  check((await ts.locator("li").count())===3 && (await ts.locator("li").last().textContent()).includes("abläuft"),"Missing expiry instructions");
  check((await nb.locator("li").first().textContent()).includes("Konto") && (await ts.locator("li").first().textContent()).includes("Konto"),"Explain account setup");
  await ts.locator('input[type="password"]').fill("unused");
  await shell.locator(".settings-back").click();
  await shell.locator('[data-section="remote"]').waitFor();
  check(!await screen.count(),"Inactive page still has the key form and address polling");
  await shell.locator('[data-section="remote"]').click();
  await ts.locator('input[type="password"]').fill("synthetic-login");
  await ts.getByRole("button",{name:"Laden und einschalten"}).press("Enter");
  await ts.getByRole("link",{name:"https://lumen.example.ts.net"}).waitFor();
  check(calls[0].key==="synthetic-login" && !await ts.locator('input[type="password"]').count(),"Discard key");
  check(await ts.locator("img").count()===1,"QR");
  for (const theme of ["graphite","atelier"]) for(const width of [1440,390]){
    appearance=theme;
    await page.setViewportSize({width,height:width===390?844:990});
    await page.goto(url+"&theme="+theme);
    await ts.locator("img").waitFor();
    await page.evaluate(()=>document.fonts.ready);
    await shot(theme+"-"+width);
    if (width === 390) {
      await nb.evaluate(el => el.scrollIntoView({block:"start",behavior:"instant"}));
      await shot(theme+"-"+width+"-netbird");
    }
  }
  await nb.locator("input[type=checkbox]").check({timeout:4000});
  const first = await nb.locator("li").first().textContent();
  check(first.includes("eigenen Server") && !first.includes("Konto"), "Own server: choose it in the app, no cloud account");
  await nb.locator("input[type=url]").fill("https://control.example.invalid");
  await nb.locator("input[type=password]").fill("synthetic-second");
  await nb.getByRole("button",{name:"Laden und einschalten"}).click();
  await nb.locator("img").waitFor();
  check(calls.at(-1).management==="https://control.example.invalid" && await screen.locator("img").count()===2,"Two connections");
  await page.setViewportSize({width:1440,height:990});
  await page.goto(url+"&theme=atelier");
  await ts.locator("img").waitFor();
  await nb.locator("img").waitFor();
  await page.evaluate(()=>document.fonts.ready);
  await shot("atelier-1440-beide");
  await ts.getByRole("button",{name:"Ausschalten",exact:true}).click();
  check(await nb.locator("img").count()===1,"Independent connections");
  await ts.getByRole("button",{name:"Einschalten",exact:true}).waitFor();
  check(calls.at(-1).op==="disable","Stop");
  check(!(await ts.textContent()).includes("64 MB"),"No download size on reuse");
  row.state="failed"; row.https_required=true;
  await page.goto(url);
  await ts.getByRole("status").waitFor();
  check(await ts.locator("li").count()===3 && await ts.getByRole("status").locator('a[href$="/admin/dns"]').count()===1, "HTTPS retry needs guidance and steps");
  await shot("graphite-1440-https");
  check(!(await ts.textContent()).includes("Auth Key") && !await ts.locator("input").count(), "A confirmed sign-in needs no further key on HTTPS failure");
  row.https_required=false; row.state="offline";
  await page.goto(url);
  await ts.getByRole("status").waitFor();
  check((await ts.textContent()).includes("wieder ein") && !(await ts.locator("input").count()),"Explain offline retry");
  row.state="off"; ownCA=false;
  bird.state="off"; bird.address=""; bird.retained=false;
  await page.goto(url);
  await nb.locator('a[href*="custom-zones"]').first().waitFor({timeout:4000});
  check(!await nb.locator('a[href="/geraet-einrichten"]').count(),"A public certificate needs a DNS step");
  refusal="Ungültige Verwaltungsadresse.";
  await ts.getByRole("button",{name:"Einschalten",exact:true}).click();
  await screen.getByRole("alert").filter({hasText:refusal}).waitFor({timeout:4000});
  const count=polls;
  await page.waitForResponse(r=>r.url().endsWith("/api/server-remote") && r.request().postDataJSON().op==="sync",{timeout:8000});
  check(polls>count && await screen.getByRole("alert").textContent()===refusal, "Polling erased the action error");
  refusal="";
  await ts.getByRole("button",{name:"Einschalten",exact:true}).click();
  await ts.locator("img").waitFor();
  check(!await screen.getByRole("alert").count(),"Next action did not clear the error");
  row.state="off";row.address="";
  bird.state="online";bird.address="https://device.netbird.cloud";bird.retained=true;
  await page.goto(url);
  await nb.getByRole("link",{name:installation,exact:true}).waitFor({timeout:4000});
  check(!(await nb.textContent()).includes(bird.address),"Use the certified domain on the phone");
  available=false;
  await page.goto(url);
  const needs = screen.getByText("Dafür braucht Lumen den Update-Dienst.");
  await needs.waitFor({timeout:4000});
  await screen.getByText("sudo /srv/lumen/lumen updates start").waitFor({timeout:4000});
  await shot("graphite-1440-ohne-dienst");
  cluster=true;
  await page.goto(url);
  await needs.waitFor({timeout:4000});
  check(!await screen.locator("code").count(),"No Docker command on Kubernetes");
  const old = screen.getByText(/Der Update-Dienst ist dafür noch zu alt\./);
  cluster=false; outdated=true;
  await page.goto(url);
  await old.waitFor({timeout:4000});
  check((await screen.locator("code").textContent()).includes("install.sh") && !await needs.count(),
    "An old service needs the command that brings a new one");
  await page.setViewportSize({width:390,height:844});
  await shot("graphite-390-dienst-alt");
  await page.setViewportSize({width:1440,height:990});
  cluster=true;
  await page.goto(url);
  await old.waitFor({timeout:4000});
  check(!await screen.locator("code").count() && !(await old.textContent()).includes(":"),"No command, so no lead-in to one");
  cluster=false; outdated=false; available=true; silent=true;
  await page.goto(url);
  await screen.getByRole("alert").filter({hasText:waiting}).waitFor({timeout:4000});
  check(!await needs.count() && !await screen.locator("code").count(),"A silent service is not one to set up");
  await shot("graphite-1440-still");
  silent=false;
  await ts.waitFor({timeout:8000});
  silent=true;
  await screen.getByRole("alert").filter({hasText:waiting}).waitFor({timeout:8000});
  check(await ts.isVisible(),"A short silence must not take the connections away");
  silent=false; cluster=true;
  bird.state="domain"; bird.address=""; bird.retained=false;
  await page.goto(url);
  await nb.getByText(/eigene Domain/).first().waitFor({timeout:4000});
  check(!await nb.locator("input").count() && (await nb.textContent()).includes("Kubernetes"),"Cluster without own domain");
  bird.state="off";
  await page.goto(url);
  await nb.locator("input[type=password]").waitFor();
  check(!(await nb.textContent()).includes("Stammzertifikat") && (await nb.textContent()).includes("NetBird-DNS"),"Use own domain and certificate");
  bird.state="address";
  await page.goto(url);
  await nb.getByRole("button",{name:"Ausschalten"}).waitFor();
  check((await nb.textContent()).includes("Serveradresse") && !await nb.locator("img").count(),"Unusable address must not give a link");
  installation=here; bird.state="online"; bird.address=here;
  await page.goto(url);
  await nb.getByRole("button",{name:"Ausschalten"}).waitFor({timeout:4000});
  https=false;
  await page.goto(url);
  await screen.getByText(/nur.*HTTP/).waitFor({timeout:4000});
  check(!await screen.locator('a[href*="section=server-addresses"]').count(),"HTTP installation has no upgrade link");
  check(!await screen.locator('input[type=password]').count(),"No key over HTTP");
  https=true; language="en"; bird.state="off";bird.address="";bird.management="";
  await page.goto(url+"&lang=en");
  await ts.getByRole("button",{name:"Switch on",exact:true}).waitFor();
  check((await screen.textContent()).includes("one service") && (await nb.textContent()).includes("account"),"English setup");
  check((await screen.textContent()).includes("Tailscale and NetBird do not carry the sound or picture of meetings."),"English: meetings");
  admin=false;
  await page.goto(url);
  await shell.waitFor();
  check(!await screen.count(),"Member saw admin page");
}
