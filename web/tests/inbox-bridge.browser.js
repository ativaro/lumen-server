// Run on a fresh loopback build in Chromium with service workers blocked, Europe/Zurich.
async (page, capture) => {
  const p = page,
    origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  await p.setViewportSize({ width: 1440, height: 940 });
  await p.addInitScript(() => {
    localStorage.setItem("lumen-appearance", "graphite");
    localStorage.setItem("lumen-language", "de");
  });

  let ambiguous = false;
  let profileReady = false,
    failed = false,
    saved,
    changed = false,
    writes = 0;
  const me = {
    id: "36000000-0000-4000-8000-000000000001",
    address: "lena@proton.example",
    senders: ["lena@proton.example", "studio@atelier.example"],
    mail_login: "https://personal.invalid/mail/",
    dav_login: "https://personal.invalid/dav/",
  };
  let book = [
    {
      id: "56000000-0000-4000-8000-000000000002",
      revision: "abc",
      fields: { name: "Mara Sommer", email: "mara@demo.example", phone: "", note: "Original" },
    },
  ];
  function fixture(r, path, send) {
    const fail = (detail, status = 502) => r.fulfill({ json: { detail }, status });
    let body = r.request().postDataJSON();
    const message = {
      account_id: saved?.id,
      reference_id: "73000000-0000-4000-8000-000000000001",
      reference_revision: 1,
      folder: "INBOX",
      uid: 10,
      validity: "7",
      subject: "Probe",
      sender: "team@example.test",
      to: "studio@atelier.example",
      body: "Termin?",
      sent: "2026-12-22T11:00:00Z",
      unread: false,
      favorite: false,
      labels: [],
      attachments: [],
    };
    if (path.endsWith("/messages"))
      return send({ messages: [message], before: null, folders: [{ id: "INBOX", name: "INBOX" }] });
    if (path.endsWith("/compose"))
      return send({
        id: "78000000-0000-4000-8000-000000000009",
        source_id: message.reference_id,
        from_address: ambiguous ? "" : me.senders[1],
        account_id: saved.id,
        subject: "Re: Probe",
        recipients: [message.sender],
        body: "Gerne!",
        cc: [],
        bcc: [],
        forward: false,
      });
    if (path.endsWith("/reference") || path.endsWith(message.reference_id)) return send(message);
    if (path.endsWith("/links") || path.endsWith("/thread")) return send({ items: [] });
    const calid = "77000000-0000-4000-8000-000000000003",
      eid = "77000000-0000-4000-8000-000000000004";
    const event = (hour) => ({
      id: eid,
      calendar_id: calid,
      title: "Lichtprobe",
      description: "Test",
      location: "Bühne",
      revision: 1,
      start: "2026-12-22T" + hour + ":00:00+01:00",
      end: "2026-12-22T" + hour + ":30:00+01:00",
      external: { account_id: saved?.id, path: "/cal/1.ics", etag: '"current"', readonly: false },
    });
    if (path === "/api/calendar/overview")
      return send([
        {
          id: calid,
          title: "Proton Calendar",
          account_id: saved?.id,
          source: "caldav",
          role: "owner",
          revision: 1,
          rights_known: true,
        },
      ]);
    if (path === "/api/inbox/preferences/calendar")
      return send({ week_start: "monday", visible: [calid], view: "month", colors: {} });
    if (path === "/api/calendar/proposals")
      return send([
        {
          id: eid,
          state: "conflict",
          before: event(14),
          after: event(15),
          account_id: saved?.id,
          compare_ref: { calendar_id: calid, event_id: eid },
        },
      ]);
    if (path.endsWith("/events")) return send({ items: [event(16)], next: null, cached: false });
    if (path === "/api/inbox/bridges/prepare") {
      if (profileReady || !body || Object.keys(body).length) return fail("unexpected assignment");
      profileReady = true;
      return send({ ...me, address: "", senders: [] });
    }
    if (path === "/api/inbox/bridges") {
      if (body && ("mail_password" in body || "dav_password" in body)) return fail("credential in browser");
      if (!body) return send(profileReady ? [me] : []);
      if (body.action === "check" && (!saved || body.id !== saved.id || body.mail_password || body.dav_password))
        return fail("invalid check");
      if (body.action === "mail" && !failed) {
        failed = true;
        return fail("Mailverbindung fehlgeschlagen.");
      }
      if (body.action === "save") {
        if (!body.consent || !body.experimental || body.default !== me.senders[1]) return fail("consent or default");
        if (
          saved &&
          (body.id !== saved.id ||
            body.revision !== saved.revision ||
            body.profile !== me.id)
        )
          return fail("wrong rebind");
        saved = {
          id: body.id,
          address: me.address,
          title: "Proton Mail",
          revision: body.revision + 1,
          preferences: { bridge: { provider: "proton", profile: me.id, senders: body.senders, default: body.default } },
        };
        return send(saved);
      }
      return send({ verified: true, profile: me });
    }
    if (path === "/api/inbox/accounts") return send(saved ? [saved] : []);
    if (path.endsWith("/address-book")) {
      if (body.change) {
        if (!changed) {
          changed = true;
          book[0].revision = "xyz";
          book[0].fields.note = "Remote angepasst";
          return fail("Konflikt", 409);
        }
        if (body.change.previous !== "xyz") return fail("stale", 409);
        writes++;
        book[0].fields = body.change.value;
      }
      return send(book);
    }
    if (
      path.endsWith("/labels") ||
      path.endsWith("/messages") ||
      path.endsWith("/search") ||
      path.endsWith("/organized")
    )
      return send({ items: [], messages: [], next: null });
    if (path.startsWith("/api/inbox/contacts")) return send({ items: [], next: null });
    if (path.startsWith("/api/inbox/drafts/") || path === "/api/inbox/drafts")
      return send(body?.id ? { ...body, revision: 1, state: "pending" } : { items: [], next: null });
    if (path === "/api/inbox/preferences") return send({});
    if (path.startsWith("/api/inbox/") || path.includes("/calendar")) return send([]);
  }
  await p.route("**/*", (r) => {
    const u = new URL(r.request().url()),
      path = u.pathname,
      send = (x) => r.fulfill({ json: x });
    if (u.origin !== origin) return r.abort();
    if (!path.startsWith("/api/")) return r.fallback();
    if (path.startsWith("/api/inbox/") || path.includes("/calendar")) return fixture(r, path, send);
    if (path === "/api/me")
      return send({
        user: {
          id: "40000000-0000-4000-8000-000000000001",
          name: "Demo",
          csrf: "synthetic",
          admin: false,
          account_role: "member",
        },
        can_create: true,
      });
    if (path === "/api/health") return send({ worker: true });
    if (path === "/api/server-updates") return send({});
    if (path === "/api/sync-preferences")
      return send({ profile: { language: "de", appearance: "graphite" }, enabled: false, revision: 0 });
    if (path === "/api/events/stream") return r.fulfill({ contentType: "text/event-stream", body: ": fixture\n\n" });
    if (["/api/code-library", "/api/conversations", "/api/project-collections"].includes(path))
      return send({ items: [], next: null });
    if (
      [
        "/api/tasks",
        "/api/services",
        "/api/services/mcp",
        "/api/documents",
        "/api/routines",
        "/api/notifications",
        "/api/vault/assistant/requests",
        "/api/vault/assistant/catalogue",
        "/api/users",
        "/api/projects",
        "/api/agents",
      ].includes(path)
    )
      return send([]);
    return send({});
  });
  const button = (name, scope = p) => scope.getByRole("button", { name, exact: true }).first();
  const hit = async (name, scope = p) => button(name, scope).click();
  const verify = (condition, msg) => {
    if (!condition) throw Error(msg);
  };
  const shot = async (name) => {
    await p.evaluate(() => document.fonts.ready);
    if (capture) await capture(name);
    const width = await p.evaluate(() => [
      document.documentElement.scrollWidth,
      document.documentElement.clientWidth,
      ...[...document.querySelectorAll(".li-bridge, .li-dav, .lb-columns")].map((x) => x.scrollWidth - x.clientWidth),
    ]);
    verify(width[0] <= width[1] && width.slice(2).every((x) => x <= 1), "overflow");
  };

  await p.goto(origin + "/?app=inbox&area=accounts");
  await hit("Konto hinzufügen");
  await hit("Proton verbinden · Experimentell");
  await p.getByText("Deine persönliche Verbindung").waitFor();
  await shot("prepare");
  verify((await p.locator("input[type=password]").count()) === 0, "credentials without profile");
  await hit("Verbindung einrichten");
  await p.getByText("Dein Proton-Konto einrichten").waitFor();
  for (const width of [1440, 390, 320, 1024, 1440]) {
    await p.setViewportSize({ width, height: width === 1440 ? 940 : 844 });
    await shot("setup-" + width);
  }
  await hit("Mail verbinden");
  verify((await p.locator("input[type=password]").count()) === 0, "no copy of credentials");
  await hit("Verbindung prüfen");
  await p.getByText("Mailverbindung fehlgeschlagen.", { exact: true }).waitFor();
  await hit("Verbindung prüfen");
  await hit("Abgleich einrichten");
  await p.getByRole("checkbox").first().check();
  verify((await p.locator("input[type=password]").count()) === 0, "no copy of credentials");
  await hit("Verbindung prüfen");
  await hit("Weiter");
  await p.getByLabel("Standard für neue Nachrichten").selectOption("studio@atelier.example");
  await shot("senders");
  await hit("Weiter");
  verify(await button("Verbindung speichern").isDisabled(), "missing consent");
  await p.getByRole("checkbox", { name: /Ich erlaube/ }).check();
  await hit("Verbindung speichern");
  await button("Proton verwalten").waitFor();
  await shot("paired");
  await hit("Verbindung prüfen");
  await p.getByText(/Mail, Kalender und Kontakte antworten/).waitFor();
  // A Bridge update may rotate its application password. Reuse the existing pair,
  // keep the other login on the server and retain the user's sender selection.
  const linked = saved.id;
  await hit("Proton verwalten");
  await hit("Mail verbinden");
  verify((await p.locator("input[type=password]").count()) === 0, "no credentials during renewal");
  await hit("Verbindung prüfen");
  await hit("Abgleich einrichten");
  await p.getByRole("checkbox").first().check();
  verify((await p.locator("input[type=password]").count()) === 0, "no DAV password during renewal");
  await hit("Verbindung prüfen");
  await hit("Weiter");
  verify((await p.getByLabel("Standard für neue Nachrichten").inputValue()) === me.senders[1], "default lost");
  await hit("Weiter");
  await p.getByRole("checkbox", { name: /Ich erlaube/ }).check();
  await hit("Verbindung speichern");
  await button("Proton verwalten").waitFor();
  verify(saved.id === linked && saved.revision === 2, "account recreated");
  await hit("Kontakte");
  await hit("Proton");
  await p.getByRole("button", { name: /Mara/ }).click();
  await p.locator(".li-dav textarea").fill("Lokal angepasst");
  await hit("In Proton speichern");
  await p.getByText("Zwei Stände vergleichen").waitFor();
  verify((await p.locator(".compare").innerText()).includes("Remote angepasst"), "missing remote");
  await shot("contact-conflict");
  await hit("Mit meinem Entwurf weiterarbeiten");
  await hit("In Proton speichern");
  await p.getByText("Änderung im Adressbuch bestätigt.").waitFor();
  verify(book[0].fields.note === "Lokal angepasst" && writes === 1, "contact duplicated");
  await hit("Post");
  await hit("Neue Nachricht");
  const select = p.locator(".li-compose-fields select").last();
  await select.waitFor();
  verify((await select.inputValue()) === "studio@atelier.example", "default");
  await select.selectOption("lena@proton.example");
  await shot("compose");
  for (ambiguous of [false, true]) {
    await p.goto(origin + "/?app=inbox&area=mail");
    await p.locator(".li-message-open").first().click();
    await hit("Antworten");
    const choice = p.locator(".li-compose-fields select").last();
    await choice.waitFor();
    verify((await choice.inputValue()) === (ambiguous ? "" : "studio@atelier.example"), "reply identity");
    if (ambiguous) {
      verify(await button("Senden").isDisabled(), "ambiguous can send");
      await choice.selectOption("lena@proton.example");
    }
    await shot("reply-" + ambiguous);
  }
  await p.goto(origin + "/?app=inbox&area=calendar");
  await p.locator(".li-calendar-options>summary").click();
  await p.locator("summary").filter({ hasText: "Terminänderungen prüfen" }).first().click();
  await p.locator(".li-calendar-options .li-draft-row").first().click();
  await p.locator("dialog.li-compare").waitFor();
  await p.getByText("In Proton", { exact: true }).waitFor();
  await shot("event-conflict");
  await p.setViewportSize({ width: 390, height: 844 });
  await shot("event-390");
  await p.locator(".li-compare .li-options button").first().click();
  await hit("Zeit übernehmen");
  await p.setViewportSize({ width: 1440, height: 940 });
  await p.locator("input[type=datetime-local]").first().waitFor();
  verify((await p.locator("input[type=datetime-local]").first().inputValue()).includes("15:00"), "wrong event time");
  verify(errors.length === 0, "Unexpected browser error");
};
