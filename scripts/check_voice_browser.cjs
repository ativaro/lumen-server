// Run against an isolated static web/dist fixture with an already open Playwright CLI session.
// LUMEN_PLAYWRIGHT_CLI=/path/to/playwright_cli.sh LUMEN_BROWSER_TEST_URL=http://127.0.0.1:18676 node scripts/check_voice_browser.cjs
// Mocked accounts/APIs, generated tone only: never opens a real microphone or contacts a provider.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const interrupt = process.argv.includes("--interrupt");
const origin = process.env.LUMEN_BROWSER_TEST_URL;
const session = process.env.LUMEN_PLAYWRIGHT_SESSION || "lumen-recorder-check";
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || ""))
  throw Error("Explicit CLI and isolated loopback HTTP fixture required.");
function run(code) {
  const output = execFileSync(
    "/bin/bash",
    [cli, "--session", session, "run-code", code],
    { encoding: "utf8" },
  );
  if (output.includes("### Error")) throw Error(output);
  const pass = output.split("\n").find((l) => l.includes("PASS:"));
  if (pass) process.stdout.write(pass + "\n");
}
run(String.raw`async (page) => {
  page.removeAllListeners('dialog'); page.on('dialog', d=>d.accept());
  const now=new Date().toISOString();
  let ticks=1000;
  const tasks=[
    {id:'t1',title:'Wochenbericht erstellen',prompt:'Erstelle einen Wochenbericht.',state:'running',created:now,result:null,error:null},
    {id:'t2',title:'Rechnungen sortieren',prompt:'Bitte Rechnungen sortieren.',state:'waiting_device',created:now,result:null,error:null},
    {id:'t3',title:'Notizen zusammenfassen',prompt:'Meine Notizen zusammenfassen.',state:'completed',created:now,result:'Ein fertiger **Testbericht**.',error:null},
  ];
  await page.route('**/api/**', route=>{
    const url=new URL(route.request().url());
    if(url.pathname==="/api/events/stream")return route.fulfill({contentType:"text/event-stream",body:": fixture\n\n"});
    let data=[];
    if(url.pathname==='/api/me') data={user:{id:'preview',name:'Testkonto',email:'preview@test.invalid',admin:true,csrf:'fixture'},workspaces:[{id:'preview',title:'Mein Bereich',private:true,role:'owner'}]};
    if(url.pathname==='/api/conversations') data={items:[],next:null};
    if(url.pathname==='/api/tasks') data=tasks;
    if(url.pathname==='/api/provider') data={provider:'opencode',model:'',model_name:'',base_url:'',has_key:false,configured:false,verified_at:null};
    if(url.pathname==='/api/security') data={totp:false};
    if(url.pathname==='/api/health') data={worker:true};
    if(url.pathname==='/api/system') {ticks+=100;data={scope:'host',cpu_total:ticks,cpu_busy:Math.round(ticks*.14),memory_total:16*1024**3,memory_used:4.2*1024**3};}
    if(url.pathname==='/api/devices') data=[{id:'d1',name:'Arbeitsplatz',revoked:false,last_seen:now,last_backup:now},{id:'d2',name:'Notebook',revoked:false,last_seen:'2026-09-01T00:00:00Z',last_backup:null}];
    return route.fulfill({json:data});
  });
  await page.route("${origin}/",async route=>{const response=await route.fetch();await route.fulfill({response,headers:{...response.headers(),"Content-Security-Policy":"default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; font-src 'self'; img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"}})});
  await page.setViewportSize({width:1586,height:992});
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.goto("${origin}");
  await page.getByRole('heading',{name:'Dein Server arbeitet weiter.'}).waitFor();
  await page.screenshot({path:'output/playwright/server-redesign-desktop.png',fullPage:true});
}`);
run(String.raw`async page=>{
let turns=0, voices=0, transcripts=0, cancels=[];
const jobs={};
await page.route('**/api/speech/status',r=>r.fulfill({json:{ready:true}}));
await page.route('**/api/voice/status',r=>r.fulfill({json:{ready:true,resources:true}}));
await page.route('**/api/speech/dictate?*',r=>{transcripts++;return r.fulfill({json:{text:'Frage '+transcripts}});});
await page.route('**/api/tasks',async r=>{
 if(r.request().method()==='GET')return r.fulfill({json:Object.values(jobs)});
 const data=r.request().postDataJSON();turns++;
 if(turns===2 && data.parent_id!=='chat1')throw Error('Follow-up lost context');
 const task={id:'chat'+turns,kind:'assistant',prompt:data.prompt,title:data.prompt,state:turns===2?'running':'completed',result:turns===2?null:'Deine **Sicherung** ist bereit.',created:new Date().toISOString()};jobs[task.id]=task;
 if(turns===2)await new Promise(resolve=>setTimeout(resolve,700));return r.fulfill({json:task});});
await page.route('**/api/tasks/**',r=>{const id=new URL(r.request().url()).pathname.split('/')[3];if(r.request().url().endsWith('/cancel')){cancels.push(id);jobs[id].state='cancelled';return r.fulfill({json:{ok:true}});}return r.fulfill({json:jobs[id]});});
await page.route('**/api/media/speak',r=>{voices++;const data=r.request().postDataJSON();if(data.text.includes('**')||data.text!=='Deine Sicherung ist bereit.')throw Error('Markdown was spoken');return r.fulfill({json:{id:'voice1',kind:'speech',state:'completed',artifact_id:'wav',result:'Audio ready'}});});
const wav=Buffer.alloc(44+24000*2*2);wav.write('RIFF');wav.writeUInt32LE(wav.length-8,4);wav.write('WAVEfmt ',8);wav.writeUInt32LE(16,16);wav.writeUInt16LE(1,20);wav.writeUInt16LE(1,22);wav.writeUInt32LE(24000,24);wav.writeUInt32LE(48000,28);wav.writeUInt16LE(2,32);wav.writeUInt16LE(16,34);wav.write('data',36);wav.writeUInt32LE(wav.length-44,40);for(let i=0;i<48000;i++)wav.writeInt16LE(Math.round(Math.sin(i*2*Math.PI*300/24000)*1000),44+i*2);
await page.route('**/api/files/wav/content',r=>r.fulfill({body:wav,contentType:'application/octet-stream'}));
await page.evaluate(()=>{
window.captureCalls=0;window.testTracks=[];window.denyMic=false;
navigator.mediaDevices.getUserMedia=async()=>{
window.captureCalls++;if(window.denyMic)throw new DOMException('Denied','NotAllowedError');
const context=new AudioContext({sampleRate:16000,sinkId:{type:"none"}}),osc=context.createOscillator(),gain=context.createGain(),dest=context.createMediaStreamDestination();
osc.frequency.value=300;gain.gain.value=0.1;osc.connect(gain);gain.connect(dest);osc.start();await context.resume();
gain.gain.setValueAtTime(0,context.currentTime+1);
window.testTracks.push(...dest.stream.getTracks());
const stop=dest.stream.getTracks()[0].stop.bind(dest.stream.getTracks()[0]);dest.stream.getTracks()[0].stop=()=>{stop();if(context.state!=="closed")context.close();};
return dest.stream;};});


const field=page.getByRole('textbox',{name:'Nachricht an Lumen'});await field.fill('Ungesendeter Entwurf');
await page.getByRole('button',{name:'Diktieren',exact:true}).click();await page.getByRole('button',{name:'Gespräch',exact:true}).click();
if(await page.evaluate(()=>window.captureCalls))throw Error('Implicit capture');
await page.getByRole('button',{name:'Gespräch starten',exact:true}).click();
await page.getByRole('status').filter({hasText:'Lumen spricht'}).waitFor({timeout:15000});
if(await page.evaluate(()=>window.testTracks.some(t=>t.readyState==='live')))throw Error('Microphone during playback');
await page.screenshot({path:'output/playwright/voice-dialog.png',fullPage:true});
if(await page.getByRole('button',{name:'Antwort abspielen',exact:true}).count())await page.getByRole('button',{name:'Antwort abspielen',exact:true}).click();
if(${interrupt})await page.getByRole('button',{name:'Antwort unterbrechen',exact:true}).click();
await page.waitForFunction(()=>window.captureCalls===2,{},{timeout:15000});
await page.getByRole('status').filter({hasText:'Lumen denkt'}).waitFor({timeout:10000});
const cancelledResponse=page.waitForResponse(r=>r.url().endsWith('/chat2/cancel'));
await page.getByRole('button',{name:'Gespräch beenden',exact:true}).click();await cancelledResponse;
await page.waitForFunction(()=>!window.testTracks.some(t=>t.readyState==='live'));
await page.getByRole('region',{name:'Diktieren'}).waitFor({state:'hidden'});
if(turns!==2||voices!==1||!cancels.includes('chat2'))throw Error('Missing flow or cancellation: '+JSON.stringify({turns,voices,cancels}));
if(await field.inputValue()!=='Ungesendeter Entwurf')throw Error('Lost draft');
await page.getByRole('button',{name:'Diktieren',exact:true}).click();
for(const width of [390,768,1440]){await page.setViewportSize({width,height:1000});const b=await page.getByRole('region',{name:'Diktieren'}).boundingBox();if(b.x<0||b.x+b.width>width+1||b.height>875)throw Error('Panel overflow '+width);}
await page.getByLabel('Sprache / Language').selectOption('en');await page.getByRole('heading',{name:'Talk to Lumen'}).waitFor();
return 'PASS: consented speech loop, real browser capture/playback, no microphone during playback, silence end, preserved context/draft, Markdown plaintext, cancellation, DE/EN/responsive.';
}`);
