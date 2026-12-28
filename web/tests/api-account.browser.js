async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback only");
  await page.unrouteAll({ behavior: "wait" });
  await page.goto(origin + "/tests/api-deadline.html");
  const failures = await page.evaluate(async () => {
    const { api, setCsrf } = await import("/src/api.ts");
    const { uploadDrive } = await import("/src/drive-upload.ts");
    window.originalFetch = window.fetch;
    const calls = [], failures = [];
    const check = (ok, what) => { if (!ok) failures.push(what); };
    const sign = owner => { setCsrf(owner ? "synthetic-" + owner : "", owner); };
    sign("first");
    window.fetch = async (url, init) => {
      calls.push([url, new Headers(init.headers).get("X-Lumen-Account"), init.signal]);
      return Response.json({ id: "synthetic", offset: 1, size: 1 });
    };
    await api("/tasks");
    await api("/chats", {});
    check(calls.every(([, owner]) => owner === "first"), "account missing on reads or writes");
    // Switch while hashing a private attachment, before even the first upload request.
    let resume, reached;
    const wait = new Promise(done => { resume = done; }), started = new Promise(done => { reached = done; });
    const file = new File(["x"], "private.txt");
    file.slice = () => ({ arrayBuffer: async () => { reached(); await wait; return new Uint8Array([1]).buffer; } });
    const send = () => uploadDrive(file, "first", null, undefined, () => {}).then(() => true, () => false);
    const pending = send();
    await started;
    sign(""); sign("second"); resume();
    check(!await pending && calls.length === 2, "attachment started on the second account");
    sign("first");
    let aborts = 0, part, headers = {};
    const putting = new Promise(done => { part = done; });
    window.XMLHttpRequest = class {
      upload = {};
      open() {}
      setRequestHeader(name, value) { headers[name.toLowerCase()] = value; }
      send() { part(); }
      abort() { aborts++; this.onabort(); this.onloadend(); }
    };
    window.fetch = async () => Response.json({ id: "synthetic", offset: 0, size: 1 });
    const put = send();
    await putting;
    sign("");
    check(headers["x-lumen-account"] === "first" && aborts === 1, "part unbound or not stopped");
    if (aborts) check(!await put, "cancelled part succeeded");
    return failures;
  });
  if (failures.length) throw Error(failures.join(", "));
  // A tab whose cookie now belongs to another account restarts before showing an answer.
  await page.route("**/api/tasks", route => route.fulfill({ status: 412, json: { detail: "changed" } }));
  const reloaded = page.waitForEvent("load", { timeout: 5000 });
  await page.evaluate(async () => {
    const { api, setCsrf } = await import("/src/api.ts");
    window.fetch = window.originalFetch;
    setCsrf("synthetic", "first");
    void api("/tasks").catch(() => {});
  }).catch(() => {});
  await reloaded;
  return { passed: true };
}
