// Real settings navigation, synthetic administrator and addresses. Never follow a link out of this fixture.
async (page, capture) => {
  const here = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(here)) throw Error("Loopback required");
  await page.unrouteAll({behavior:"wait"});
  const errors = [], edits = [];
  page.on("pageerror", e => errors.push(e.message));
  const installation = "https://home.invalid", second = "https://second.invalid";
  const token = "x".repeat(43);
  let admin = true, language = "de", appearance = "graphite", reads = 0;
  const state = {installation, addresses:[installation], main:installation};
  const check = (ok, name) => { if (!ok) throw Error(name); };
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/api/events/stream") return route.fulfill({contentType:"text/event-stream",body:": test\n\n"});
    if (path === "/api/people/invitations") return route.fulfill({json:{token, main_address:state.main}});
    if (path === "/api/server-addresses") {
      if (!admin) throw Error("Member opened address management");
      if (request.method() === "GET") reads++;
      else {
        check(request.method() === "POST", "Wrong method");
        const {action,address} = request.postDataJSON();
        edits.push(action);
        if (action === "add") state.addresses.push(new URL(address).origin);
        if (action === "main") {
          check(address === here, "Only adopt the open address");
          if (!state.addresses.includes(here)) state.addresses = [state.installation, here];
          state.main = address;
        }
        if (action === "remove") {
          state.addresses = state.addresses.filter(a => a !== address);
          if (state.main === address) state.main = installation;
        }
      }
      return route.fulfill({json:{...state, services_redirect:state.main+"/api/services/mcp/oauth/callback", inbox_redirect:state.main+"/api/inbox/oauth/callback/microsoft"}});
    }
    const data = {
      "/api/me":{user:{id:"1",name:"Alex",email:"alex@example.invalid",csrf:"fixture",admin}},
      "/api/health":{worker:true}, "/api/notifications":{items:[],unread:0,next:null},
      "/api/sync-preferences":{enabled:false,revision:0,profile:{language,appearance}}
    };
    return route.fulfill({json:data[path] ?? []});
  });
  await page.addInitScript(() => {
    const query = new URLSearchParams(location.search);
    localStorage.setItem("lumen-language",query.get("lang") || "de");
    localStorage.setItem("lumen-appearance",query.get("theme") || "graphite");
  });
  const url = here + "/?app=settings&section=server-addresses";
  const shell = page.locator(".settings-layout"), screen = shell.locator(".server-addresses");
  const button = name => screen.getByRole("button",{name,exact:true});
  const shot = async name => {
    check(await screen.evaluate(el => el.scrollWidth <= el.clientWidth + 1), "Address page overflows");
    const form = screen.locator("form");
    check(await form.evaluate(el => el.offsetHeight < 180), "Add form is stretched vertically");
    if (capture) await capture(name);
  };
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(here+"/?app=settings");
  await shell.getByRole("button",{name:"Verwaltung",exact:true}).click();
  await shell.locator(".settings-main").getByRole("button",{name:"Serveradressen",exact:true}).click();
  await screen.waitFor();
  check((await screen.innerText()).includes("Kubernetes"), "Explain who sets up the certificate");
  await button("Diese IP-Adresse aufnehmen").press("Enter");
  await button("Zur Hauptadresse machen").waitFor();
  await screen.getByLabel("Weitere Serveradresse").fill("HTTPS://SECOND.invalid:443/");
  await button("Hinzufügen").click();
  const row = screen.getByRole("listitem").filter({hasText:second});
  const link = row.getByRole("link");
  check(await link.getAttribute("href") === second+"/?app=settings&section=server-addresses", "Open there");
  check(await button("Zur Hauptadresse machen").count() === 1, "Only here can become main");
  check(await button("Entfernen").count() === 1, "Protected addresses");
  await button("Zur Hauptadresse machen").click();
  for (const path of ["/api/services/mcp/oauth/callback","/api/inbox/oauth/callback/microsoft"]) {
    await screen.locator('input[readonly]').first().waitFor();
    check(await screen.locator('input[readonly]').evaluateAll((fields,url)=>fields.some(f=>f.value===url),here+path),path);
  }
  await shot("wide");
  await button("Entfernen").click();
  await screen.getByText(/In Lumen Desktop trennst du dafür zuerst die Verbindung und verbindest ihn dann mit einem neuen Link/).waitFor();
  await button("Abbrechen").click();
  check(edits.join() === "add,add,main", "Cancel wrote changes");
  await button("Entfernen").click();
  await button("Adresse entfernen").click();
  await row.waitFor({state:"detached"});
  // A different administrator has chosen the other address. Removal restores the installation.
  state.addresses.push(second);
  state.main=second;
  await page.goto(url);
  await row.getByText("Hauptadresse",{exact:true}).waitFor();
  await row.getByRole("button",{name:"Entfernen",exact:true}).click({timeout:3000});
  await button("Adresse entfernen").click();
  await row.waitFor({state:"detached"});
  await screen.getByRole("listitem").filter({hasText:installation}).getByText("Hauptadresse",{exact:true}).waitFor();
  state.addresses=[installation, "https://[2001:db8::1]"];
  await page.reload();
  await screen.waitFor();
  const question = "Hat dein Server eine neue IP-Adresse bekommen? Dann übernimm sie als Hauptadresse. Die bisherige IP-Adresse hat danach kein passendes Zertifikat mehr.";
  check((await screen.innerText()).includes(question), "Explain IP replacement");
  check(await button("Diese IP-Adresse aufnehmen").count()===0, "Second IP offered");
  await shot("replace-ip");
  const before = edits.length;
  await button("Als Hauptadresse übernehmen").press("Enter");
  await screen.getByRole("listitem").filter({hasText:here}).getByText("Hauptadresse",{exact:true}).waitFor();
  check(edits.slice(before).join() === "main" && state.main === here, "Adopt in one request");
  check(!(await screen.innerText()).includes("2001:db8"), "Previous additional IP remains");
  state.installation="https://192.0.2.10";
  state.addresses=[state.installation];
  state.main=state.installation;
  language="en"; appearance="atelier";
  await page.setViewportSize({width:360,height:800});
  await page.goto(url+"&lang=en&theme=atelier");
  await screen.getByText("Main address",{exact:true}).waitFor();
  check((await screen.innerText()).includes("Kubernetes"), "English certificate notice");
  check((await screen.innerText()).includes("new IP address"), "English IP replacement");
  await shot("replace-installation");
  await page.goto(here+"/?app=settings&section=administration&lang=en&theme=atelier");
  await page.evaluate(() => Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>window.copied=text}}));
  await shell.getByRole("button",{name:"Create invitation",exact:true}).click();
  await shell.getByRole("button",{name:"Copy invitation link",exact:true}).click();
  check(await page.evaluate(()=>window.copied)===state.main+"/#invite="+token,"Invite must use the main IP");
  check((await shell.locator(".invitation-card small").innerText()).includes("192.0.2.10 · Single use"),"Show the same IP in English");
  await page.goto(url+"&lang=en&theme=atelier");
  await button("Use as main address").click();
  await screen.getByRole("listitem").filter({hasText:here}).getByText("Main address",{exact:true}).waitFor();
  check(state.addresses.includes(state.installation), "Lost installation");
  await shot("narrow");
  const count=reads;
  admin=false;
  await page.goto(url+"&lang=en&theme=atelier");
  await shell.waitFor();
  check(await screen.count()===0 && reads===count, "Member view");
  check(errors.length===0,errors.join());
}
