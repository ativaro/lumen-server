const {spawnSync}=require('node:child_process');const {writeFileSync}=require('node:fs');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI,origin=process.env.LUMEN_BROWSER_TEST_URL;
const phase=process.env.LUMEN_NOTES_PHASE || 'after';
if(!cli||!(/^(http:\/\/127\.0\.0\.1:\d+|https:\/\/lumen(?:-staging)?\.example\.com)$/.test(origin||'')))throw Error('Expected Lumen test origin');
const code=String.raw`async page=>{
page.removeAllListeners('dialog');page.on('dialog',d=>d.type()==='beforeunload'?d.accept():d.dismiss());page.setDefaultTimeout(10000);await page.unrouteAll({behavior:'wait'});
const assert=(ok,label)=>{if(!ok)throw Error(label)},errors=[],writes=[],fontResponses=[];
page.on('pageerror',e=>errors.push(e.message));
page.on('response',response=>{if(/\.woff2?(?:\?|$)/.test(response.url()))fontResponses.push({path:new URL(response.url()).pathname,status:response.status()});});
const blank={can_write:true,revision:1,kind:'note',collection:'',confirmed:false,ai_allowed:false,ai_override:null,updated:'2026-10-19T10:00:00Z'};
let docs=[{...blank,id:'note-a',title:'Schreibprobe',body:'---\ntags: [Test]\n---\n# Willkommen\n\nDirekt **formatiert** schreiben.\n\n- [ ] Prüfen\n'},{...blank,id:'note-b',title:'Zweite Notiz',body:'Anderer Inhalt'}],conflict=false,revoked=false,holdTag=false,pendingTag=null,tagAdds=0;
await page.route('**/api/**',async route=>{
 const req=route.request(),path=new URL(req.url()).pathname,method=req.method();let value=[];
 if(method!=='GET')writes.push({path,method});
 if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(path==='/api/me')value={user:{id:'fixture',name:'Testkonto',email:'notes@test.invalid',admin:true,csrf:'fixture'},can_create:true};
 if(path==='/api/health')value={worker:true};
 if(path==='/api/provider')value={configured:false};
 if(path==='/api/security')value={totp:false};
 if(path==='/api/notifications')value={items:[],unread:0,next:null};
 if(path==='/api/documents')value=docs;
 if(path==='/api/note-drafts/tags'){
  const b=req.postDataJSON(), match=b.body.match(/^tags: \[([^\]]*)\]/m),tags=match?match[1].split(',').map(t=>t.trim()).filter(Boolean):[];value={tags};
  if(b.action==='add'){tagAdds++;const next=[...new Set([...tags,b.tag])];value={tags:next,body:match?b.body.replace(match[0],'tags: ['+next.join(', ')+']'):'---\ntags: ['+next.join(', ')+']\n---\n'+b.body};if(holdTag){pendingTag=()=>route.fulfill({json:value});return;}}
 }
 const match=path.match(/^\/api\/documents\/(note-[ab])$/);
 if(match){let d=docs.find(n=>n.id===match[1]);if(method==='PATCH'){
   if(revoked)return route.fulfill({status:403,json:{detail:'Keine Schreibrechte mehr.'}});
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
await page.keyboard.press('Home');await page.keyboard.press('Shift+End');await page.waitForFunction(()=>{const editor=document.querySelector('.note-rich-text')?.editor,selection=editor?.state.selection;return String(getSelection())==='Neue Zeile'&&selection&&editor.state.doc.textBetween(selection.from,selection.to)==='Neue Zeile'});await page.getByRole('button',{name:'Fett',exact:true}).click();
if ('PHASE' !== 'before') await page.locator('.note-tag-entry summary').click();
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
await page.evaluate(()=>document.fonts.ready);
const fonts=await page.evaluate(()=>({loaded:[...document.fonts].filter(f=>f.family.includes('DM Sans')&&f.status==='loaded').length,family:getComputedStyle(document.querySelector('.note-rich-text')).fontFamily,check:document.fonts.check('14px \"DM Sans\"')}));
assert(fonts.loaded>0 && fonts.check && fonts.family.includes('DM Sans'),'Actual DM Sans font loaded: '+JSON.stringify(fonts));
assert(fontResponses.length>0 && fontResponses.every(f=>f.status===200),'Font network: '+JSON.stringify(fontResponses));
const measurements=[];
await page.waitForTimeout(500);
for(const language of ['de','en']) {
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption(language);
 await page.locator('.note-tag').first().waitFor();
 for(const theme of ['glass','graphite','atelier','midnight']) {
  await page.evaluate(theme=>{localStorage.setItem('lumen-appearance',theme);document.documentElement.dataset.theme=theme;},theme);
  const token=await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--window').trim());
  assert(token===({glass:'#20343f',graphite:'#222529',atelier:'#f2efe8',midnight:'#10151f'})[theme],'Actual theme token '+theme+': '+token);
  await page.mouse.move(0,0);
  for(const width of [1280,768,320]) {
   await page.setViewportSize({width,height:800});
   await page.evaluate(()=>window.scrollTo(0,0));
   await page.screenshot({animations:'disabled',path:'output/playwright/PHASE-'+language+'-'+theme+'-'+width+'.png'});
   if(width<=760 && 'PHASE'!=='before')await page.screenshot({animations:'disabled',path:'output/playwright/PHASE-'+language+'-'+theme+'-'+width+'-full.png',fullPage:true});
   const metrics=await page.evaluate(()=>{const box=s=>{const e=document.querySelector(s),r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,maxHeight:getComputedStyle(e).maxHeight}};return {overflow:document.documentElement.scrollWidth>innerWidth+1,list:box('.knowledge-note-list'),editor:box('.knowledge-editor'),save:box('.knowledge-save'),heading:box('.knowledge-editor-heading'),writing:box('.note-editor > div:has(> .note-rich-text)')}});
   assert(!metrics.overflow,'Horizontal overflow '+language+theme+width);
   if ('PHASE' !== 'before' && width>760) {assert(metrics.list.maxHeight==='none','Unbounded list');assert(metrics.writing.h>=140,'Usable writing viewport '+width+': '+metrics.writing.h);assert(metrics.save.y+metrics.save.h<=800,'Visible save '+width);}
   measurements.push({language,theme,width,...metrics});
  }
 }
}
await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
await page.setViewportSize({width:1280,height:800});

if ('PHASE' !== 'before') {
 const tag = page.locator('.note-tag-entry summary'), more = page.locator('.knowledge-more summary');
 await tag.focus();await page.keyboard.press('Enter');
 await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).waitFor();
 await page.waitForFunction(()=>document.activeElement?.getAttribute('aria-label')==='Tag hinzufügen');
 await page.keyboard.press('Escape');assert(await tag.evaluate(e=>e===document.activeElement),'Tag Escape restores focus');
 await tag.press('Enter');await more.click();assert(!await page.locator('.note-tag-entry').evaluate(e=>e.open),'Only one header panel open');
 await more.press('Escape');assert(await more.evaluate(e=>e===document.activeElement),'More Escape focus');
 const addsBeforeCancel=tagAdds;
 await tag.click();await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill('Verwerfen');
 await page.getByRole('button',{name:'Abbrechen',exact:true}).click();await tag.click();
 assert(await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).inputValue()==='','Before submit Cancel discards input');
 await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill('Auch-verwerfen');await page.keyboard.press('Escape');await tag.click();
 assert(await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).inputValue()==='' && tagAdds===addsBeforeCancel,'Before submit Escape discards without request');
 holdTag=true;pendingTag=null;
 await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill('Verzoegert');await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();
 for(let i=0;!pendingTag && i<100;i++)await page.waitForTimeout(10);
 assert(pendingTag,'Successful tag request deferred');
 assert(await page.getByRole('button',{name:'Abbrechen',exact:true}).isDisabled(),'In-flight Cancel disabled');
 await page.keyboard.press('Escape');assert(await page.locator('.note-tag-entry').evaluate(e=>e.open),'In-flight Escape does not cancel/close');
 assert(tagAdds===addsBeforeCancel+1,'Exactly one Add request in flight');
 await page.screenshot({animations:'disabled',path:'output/playwright/tag-pending-1280x800.png'});
 await pendingTag();holdTag=false;pendingTag=null;
 await page.getByRole('button',{name:'Tag entfernen: Verzoegert',exact:true}).waitFor();
 assert(await page.getByRole('button',{name:'Tag entfernen: Verzoegert',exact:true}).count()===1 && tagAdds===addsBeforeCancel+1,'Late success adopted once');
 await page.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('Gespeichert · Version 3',{exact:true}).waitFor();
 assert(docs[0].body.split('Verzoegert').length===2,'Deferred tag saved once');
 for(let i=0;i<8;i++) {
  await page.getByRole('button',{name:i%2===0?/Zweite Notiz/:/Schreibprobe/}).click();
  await page.locator('.note-tag-entry summary').click();
  await page.keyboard.press('Escape');
  assert(await page.locator('.note-tag-entry').count()===1 && await page.locator('.knowledge-more').count()===1,'Single header controls after switch');
 }
 const longTag='planung-'+ 'lang'.repeat(24);
 await page.locator('.note-tag-entry summary').click();await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill(longTag);
 await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();await page.getByRole('button',{name:'Tag entfernen: '+longTag,exact:true}).waitFor();
 await page.getByRole('button',{name:'Speichern',exact:true}).click();await page.getByText('Gespeichert · Version 4',{exact:true}).waitFor();
 for(const viewport of [{width:768,height:800},{width:1280,height:600},{width:640,height:400}]) {
  await page.setViewportSize(viewport);await page.evaluate(()=>window.scrollTo(0,0));
  const toggle=page.locator('.knowledge-collections-toggle');
  if(viewport.width<=1200) {
   assert(await toggle.isVisible(),'Collections toggle '+viewport.width);await toggle.click();
   await page.getByRole('button',{name:'Ohne Sammlung',exact:true}).click();await page.getByRole('heading',{name:'Ohne Sammlung',exact:true}).waitFor();
   await page.getByRole('button',{name:'Alle Notizen',exact:true}).click();await page.getByRole('heading',{name:'Zuletzt bearbeitet',exact:true}).waitFor();await toggle.click();
  }
  await page.getByRole('button',{name:'Tag entfernen: '+longTag,exact:true}).waitFor();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Long tag does not overflow '+viewport.width);
  const add=page.locator('.note-tag-entry summary');await add.click();
  const form=page.locator('.note-tag-entry form');await form.getByRole('button',{name:'Abbrechen',exact:true}).waitFor();
  const bounds=await form.evaluate(e=>{const r=e.getBoundingClientRect(),p=e.closest('.knowledge-editor').getBoundingClientRect();return {left:r.left,right:r.right,bottom:r.bottom,editorLeft:p.left,editorRight:p.right,editorBottom:p.bottom};});
  assert(bounds.left>=bounds.editorLeft && bounds.right<=bounds.editorRight+1 && bounds.bottom<=bounds.editorBottom+1,'Tag popup bounds '+JSON.stringify(bounds));
  assert(await form.getByRole('button',{name:'Hinzufügen',exact:true}).isVisible(),'Add visible');
  await page.screenshot({animations:'disabled',path:'output/playwright/open-tag-'+viewport.width+'x'+viewport.height+'.png',fullPage:viewport.height<700});
  await form.getByRole('button',{name:'Abbrechen',exact:true}).click();assert(await add.evaluate(e=>e===document.activeElement),'Cancel restores focus');
  await page.locator('.knowledge-more summary').click();
  const remove=page.getByRole('button',{name:'Notiz entfernen …',exact:true});await remove.scrollIntoViewIfNeeded();
  assert(await remove.evaluate(e=>{const r=e.getBoundingClientRect(),panel=e.closest('.knowledge-actions').getBoundingClientRect(),editor=e.closest('.knowledge-editor').getBoundingClientRect();return r.bottom<=panel.bottom+1 && r.bottom<=editor.bottom+1 && r.top>=panel.top-1;}),'More bottom action reachable');
  await page.screenshot({animations:'disabled',path:'output/playwright/open-more-'+viewport.width+'x'+viewport.height+'.png',fullPage:viewport.height<700});
  await page.locator('.knowledge-more summary').press('Escape');
 }
 await page.setViewportSize({width:1280,height:800});await page.evaluate(()=>window.scrollTo(0,0));
 docs[0]={...docs[0],revision:docs[0].revision+1,body:docs[0].body+'\n\n'+Array.from({length:80},(_,i)=>'Absatz '+i+' · langer synthetischer Inhalt.').join('\n\n')};
 docs.push(...Array.from({length:30},(_,i)=>({...blank,id:'extra-'+i,title:'Weitere Notiz '+i,body:'Synthetischer Listeninhalt'})));
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await text.getByText('Absatz 79 · langer synthetischer Inhalt.',{exact:true}).waitFor();
 const scroll=await page.evaluate(()=>{const list=document.querySelector('.knowledge-note-list'),body=document.querySelector('.note-editor > div:has(> .note-rich-text)');body.scrollTop=body.scrollHeight;return {list:list.scrollHeight>list.clientHeight,document:body.scrollHeight>body.clientHeight,top:window.scrollY,gap:document.querySelector('.knowledge-notes').getBoundingClientRect().right-list.getBoundingClientRect().right};});
 assert(scroll.list&&scroll.document&&scroll.top===0&&scroll.gap===0,'Independent document/list scroll and no scrollbar gap: '+JSON.stringify(scroll));
 const normalBody=docs[0].body;
 docs[0]={...docs[0],revision:docs[0].revision+1,body:normalBody.replace(/^tags: \[[^\]]*\]/m,'tags: ['+Array.from({length:40},(_,i)=>'thema-'+i+'-'+ 'lang'.repeat(15)).join(', ')+']')};
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await page.waitForFunction(()=>document.querySelectorAll('.note-tag').length===40);
 assert(await page.locator('.note-editor > div:has(> .note-rich-text)').evaluate(e=>e.clientHeight>=140),'Many tags retain writing height');
 assert(await page.locator('.knowledge-editor').evaluate(e=>e.scrollHeight>e.clientHeight),'Many tags leave editor scroll path');
 await page.getByRole('button',{name:'Speichern',exact:true}).scrollIntoViewIfNeeded();
 await page.screenshot({animations:'disabled',path:'output/playwright/many-tags-1280x800.png'});
 docs[0]={...docs[0],revision:docs[0].revision+1,body:normalBody};await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await page.waitForFunction(()=>document.querySelectorAll('.note-tag').length===4);
 await text.getByText('Absatz 79 · langer synthetischer Inhalt.',{exact:true}).click();await page.keyboard.press('ControlOrMeta+End');await page.keyboard.type(' Private draft');
 const revision=docs[0].revision;revoked=true;
 await page.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('Keine Schreibrechte mehr.',{exact:false}).waitFor();
 assert((await text.innerText()).includes('Private draft') && docs[0].revision===revision,'Revoked save preserves draft and revision');
 page.removeAllListeners('dialog');page.on('dialog',d=>d.accept());
 await page.getByRole('button',{name:/Zweite Notiz/}).click();
 holdTag=true;await page.locator('.note-tag-entry summary').click();
 await page.getByRole('textbox',{name:'Tag hinzufügen',exact:true}).fill('Denied');
 await page.getByRole('button',{name:'Hinzufügen',exact:true}).click();
 for(let i=0;!pendingTag && i<100;i++)await page.waitForTimeout(10);
 assert(pendingTag,'Tag request in flight');docs[1].can_write=false;
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await page.waitForFunction(()=>document.querySelector('.note-rich-text')?.getAttribute('aria-readonly')==='true');
 await pendingTag();await page.waitForTimeout(100);
 assert(await page.locator('.note-tag-entry').count()===0,'Revoked tag action hidden');
 assert(!(await text.innerText()).includes('Denied') && await page.getByRole('button',{name:'Speichern',exact:true}).isDisabled(),'Stale tag result cannot write after revocation');
}
await page.screenshot({animations:'disabled',path:'output/playwright/notes-rich-page.png'});
assert(!errors.length,errors.join('\n'));
assert(writes.every(w=>w.path.startsWith('/api/note-drafts/tags')||w.path==='/api/documents/note-a'),'No other writes');
return {result:'PASS: complete Notes page',fonts,fontResponses,measurements};
}`.replaceAll('ORIGIN',origin).replaceAll('PHASE',phase);
const out=spawnSync('/bin/bash',[cli,'-s=lumen-notes-rich','run-code',code],{encoding:'utf8'});const result=out.stdout+out.stderr;
writeFileSync('output/playwright/notes-rich-page.log',result);if(out.status||result.includes('### Error')||!result.includes('PASS: complete Notes page'))throw Error(result);console.log(result.includes('PASS: complete Notes page') ? 'PASS: complete Notes page; captures and contract checks in output/playwright/notes-rich-page.log' : result);
