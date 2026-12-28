// Even a small recording needs a Drive upload session before the first bytes leave the browser.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Loopback fixture required");
  await page.goto(origin + "/tests/audio-studio.html");
  const upload = page.getByLabel("Aufnahme hochladen", {exact:true});
  await upload.waitFor();
  await page.evaluate(() => {
    const mocked = window.fetch;
    window.fetch = (input, init = {}) => {
      const path = new URL(input, location.origin).pathname;
      if (init.method === "POST" && (path === "/api/files" || path.startsWith("/api/drive/uploads/"))) {
        window.firstUpload = {path, numbered: JSON.parse(init.body).numbered};
        // Stop at the start of the transfer. Nothing reaches a server.
        return Promise.resolve(Response.json({detail:"Test"}, {status:409}));
      }
      return mocked(input, init);
    };
  });
  await upload.setInputFiles({name:"short.wav", mimeType:"audio/wav", buffer:Buffer.from("RIFF0000WAVE")});
  await page.waitForFunction(() => window.firstUpload);
  const {path, numbered} = await page.evaluate(() => window.firstUpload);
  if (numbered !== true) throw Error("A recording needs the next free name");
  if (!/^\/api\/drive\/uploads\/[\da-f-]+$/.test(path)) throw Error("No Drive session for a small recording: " + path);
}
