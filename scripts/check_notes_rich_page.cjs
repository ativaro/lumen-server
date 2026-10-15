const {spawnSync}=require('node:child_process');const {writeFileSync}=require('node:fs');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI,origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli||!(/^(http:\/\/127\.0\.0\.1:\d+|https:\/\/lumen(?:-staging)?\.example\.com)$/.test(origin||'')))throw Error('Expected Lumen test origin');
const code=String.raw`async page=>{
page.removeAllListeners('dialog');page.on('dialog',d=>d.type()==='beforeunload'?d.accept():d.dismiss());page.setDefaultTimeout(10000);await page.unrouteAll({behavior:'wait'});
const assert=(ok,label)=>{if(!ok)throw Error(label)},errors=[],writes=[];
page.on('pageerror',e=>errors.push(e.message));
const blank={can_write:true,revision:1,kind:'note',collection:'',confirmed:false,ai_allowed:false,ai_override:null,updated:new Date().toISOString()};
let docs=[{...blank,id:'note-a',title:'Schreibprobe',body:'---\ntags: [Test]\n---\n# Willkommen\n\nDirekt **formatiert** schreiben.\n\n- [ ] Prüfen\n'},{...blank,id:'note-b',title:'Zweite Notiz',body:'Anderer Inhalt'}],conflict=false;
await page.route('**/api/**',async route=>{
 const req=route.request(),path=new URL(req.url()).pathname,method=req.method();let value=[];
 if(method!=='GET')writes.push({path,method});
 if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(path==='/api/me')value={user:{id:'fixture',name:'Testkonto',email:'fixture@example.test',admin:true,csrf:'fixture'},can_create:true};
 if(path==='/api/health')value={worker:true};
 if(path==='/api/provider')value={configured:false};
 if(path==='/api/security')value={totp:false};
 if(path==='/api/notifications')value={items:[],unread:0,next:null};
 if(path==='/api/documents')value=docs;
 if(path==='/api/note-drafts/tags'){
  const b=req.postDataJSON();value={tags:b.body.includes('tags: [Test, Neu]')?['Test','Neu']:['Test']};
  if(b.action==='add')value={tags:['Test','Neu'],body:b.body.replace('tags: [Test]','tags: [Test, Neu]')};
 }
 const match=path.match(/^\/api\/documents\/(note-[ab])$/);
 if(match){let d=docs.find(n=>n.id===match[1]);if(method==='PATCH'){
   if(conflict){conflict=false;return route.fulfill({status:409,json:{detail:'Die Notiz wurde inzwischen geändert.'}})}
   const body=req.postDataJSON();assert(body.revision===d.revision,'Revision contract');d={...d,...body,revision:d.revision+1};docs=docs.map(n=>n.id===d.id?d:n);
  }value=d;}
 await route.fulfill({json:value});
});
await page.goto('ORIGIN/?app=notes');
const text=page.getByRole('textbox',{name:'Notiztext',exact:true});await text.getByRole('heading',{name:'Willkommen',exact:true}).waitFor();
await page.getByRole('button',{name:'Speichern',exact:true}).waitFor();
assert(await page.getByRole('button',{name:'Speichern',exact:true}).isDisabled(),'Open stays clean');
assert(!/\*\*|tags:|\[ \]/.test(await text.innerText()),'Readable without source syntax');
await text.click();await page.keyboard.press('ControlOrMeta+End');await page.waitForFunction(()=>{const e=document.querySelector('.note-rich-text');return e.editor.state.selection.from===e.editor.view.posAtDOM(getSelection().anchorNode,getSelection().anchorOffset)});assert(await page.evaluate(()=>getSelection()?.anchorNode?.textContent)==='Prüfen','Caret after End: '+await page.evaluate(()=>JSON.stringify({text:getSelection()?.anchorNode?.textContent,offset:getSelection()?.anchorOffset})));await page.keyboard.press('Enter');await page.keyboard.press('Enter');await page.keyboard.type('Neue Zeile');
await page.keyboard.press('Home');await page.keyboard.press('Shift+End');await page.getByRole('button',{name:'Fett',exact:true}).click();
await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill('Neu');await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();
await page.getByRole('button',{name:'Tag entfernen: Neu',exact:true}).waitFor();
conflict=true;await page.getByRole('button',{name:'Speichern',exact:true}).click();await page.getByText('Die Notiz wurde inzwischen geändert.',{exact:false}).waitFor();
assert((await text.innerText()).includes('Neue Zeile'),'Conflict preserves draft');
await page.getByRole('button',{name:'Speichern',exact:true}).click();
await page.getByText('Gespeichert · Version 2',{exact:true}).waitFor();
assert(docs[0].body.includes('**Neue Zeile**')&&docs[0].body.includes('tags: [Test, Neu]'),'Saved body and tags: '+JSON.stringify(docs[0].body));
assert(await text.locator('.note-preserved').count()===0,'Standard text remains editable: '+docs[0].body);await page.getByRole('button',{name:/Zweite Notiz/}).click();assert(await text.innerText()==='Anderer Inhalt','Switch note');
await page.getByRole('button',{name:/Schreibprobe/}).click();assert((await text.innerText()).includes('Neue Zeile'),'Reopen saved note');assert(await text.locator('.note-preserved').count()===0,'Reopened standard text editable: '+docs[0].body);
await text.click();await page.keyboard.press('ControlOrMeta+End');await page.keyboard.type(' Entwurf');
await page.getByRole('button',{name:/Zweite Notiz/}).click();
assert((await text.innerText()).includes('Entwurf'),'Cancel switching keeps draft');
for(const width of [320,768,1024,1440]){await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow '+width);}
await page.screenshot({path:'output/playwright/notes-rich-page.png'});
assert(!errors.length,errors.join('\n'));
assert(writes.every(w=>w.path.startsWith('/api/note-drafts/tags')||w.path==='/api/documents/note-a'),'No other writes');
return 'PASS: complete Notes page, synthetic account, revision save, conflict preservation, tags, note switching, discard cancellation, 4 widths, no page errors';
}`.replaceAll('ORIGIN',origin);
const out=spawnSync('/bin/bash',[cli,'-s=lumen-notes-rich','run-code',code],{encoding:'utf8'});const result=out.stdout+out.stderr;
writeFileSync('output/playwright/notes-rich-page.log',result);if(out.status||result.includes('### Error')||!result.includes('PASS: complete Notes page'))throw Error(result);console.log(result.split('\n').find(l=>l.startsWith('"PASS:')));
