// Synthetic API fixtures: no user conversations or real task mutations.
const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^(http:\/\/127\.0\.0\.1:\d+|https:\/\/localhost:18443)$/.test(origin || '')) throw Error('CLI and loopback fixture required');
const code = String.raw`async page => {
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 await page.unrouteAll();
 const errors=[]; page.on('pageerror',e=>errors.push(e.message));
 page.on('console',message=>{if(message.type()==='error' && message.text().includes('same key'))errors.push(message.text())});
 await page.addInitScript(()=>{ window.confirm=()=>true; localStorage.setItem('lumen-language','de'); });
 const space='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
 let reader=false, empty=false, listError=false, submitError=false, submitted=null;
 let rows=Array.from({length:7},(_,i)=>({id:'00000000-0000-0000-0000-'+String(i+1).padStart(12,'0'),workspace_id:space,actor_id:'fixture',kind:'assistant',title:['Arbeitszimmer planen','Sommerreise vorbereiten','Notizen ordnen','Wochenmenü','Projektideen','Älteres Gespräch','Noch ein Gespräch'][i],prompt:'Frage '+(i+1),result:'Antwort '+(i+1),state:'completed',revision:1,created:'2026-10-10T12:0'+i+':00Z',error:null}));
 rows.forEach(row=>{row.conversation_id=row.id;row.conversation_title=row.title;});
 const parent={...rows[0],id:'parent',prompt:'Meine erste Frage',result:'Die erste Antwort'};
 rows[0].parent_id=parent.id;
 rows[0].result += "\n\n" + "Ein langer Absatz im bisherigen Gespräch.\n\n".repeat(80);
 let cancelled=false,rerun=false,delaySubmit=false,releaseSubmit;
 await page.route('**/api/**',async route=>{
   const req=route.request(),url=new URL(req.url()),p=url.pathname; let data=[];
   if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
   if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@example.test',csrf:'fixture',admin:true},workspaces:[{id:space,title:'Zuhause',private:true,role:reader?'reader':'manager'},{id:'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',title:'Anderer Raum',private:true,role:'manager'}]};
   if(p==='/api/health')data={worker:true};
   if(p==='/api/system')data={unavailable:true};
   if(p==='/api/notifications')data={items:[],unread:0,next:null};
   if(p==='/api/sync-preferences')data={enabled:false};
   if(p==='/api/persona')data={presets:[],profile:{}};
   if(p==='/api/conversations'){
     if(listError)return route.fulfill({status:503,json:{detail:'Synthetic list failure'}});
     const index=url.searchParams.has('before')?5:0;
     const latest=rows.filter((row,i)=>rows.findIndex(t=>t.conversation_id===row.conversation_id)===i).map(row=>({...row,title:row.conversation_title}));
     data={items:empty?[]:latest.slice(index,index+5),next:!empty&&index+5<latest.length?latest[index+4].id:null};
   }
   if(p==='/api/tasks'){
     if(req.method()==='POST'){
       const body=req.postDataJSON(); submitted=body;
       if(delaySubmit)await new Promise(resolve=>releaseSubmit=resolve);
       if(submitError)return route.fulfill({status:503,json:{detail:'Synthetic send failure'}});
       const previous=rows.find(t=>t.id===body.parent_id);
       const task={...rows[0],id:'00000000-0000-0000-0000-'+String(900+rows.length).padStart(12,'0'),title:'Fortsetzung',prompt:body.prompt,result:null,state:'running',parent_id:body.parent_id};
       task.conversation_id=previous?.conversation_id || task.id;task.conversation_title=previous?.conversation_title || body.prompt;
       rows.unshift(task);data=task;
     } else data=rows;
   }
   if(p.startsWith('/api/conversations/'))data=rows.find(t=>t.conversation_id===p.split('/').pop());
   const match=p.match(/^\/api\/tasks\/([^/]+)(?:\/(.*))?$/);
   if(match){
     const task=rows.find(t=>t.id===match[1]);
     if(!match[2]) data=task;
     else if(match[2]==='history')data=[parent,task];
     else if(match[2]==='tools')data=Array.from({length:7},(_,i)=>({id:'tool-'+i,name:i<4?'lumen_notes_search':'lumen_notes_read',state:i===6?'failed':task.state==='running'&&i===5?'started':'completed',error:i===6?'Synthetic tool failure':null}));
     else if(match[2]==='sources')data={items:[],unavailable:0};
     else if(match[2]==='cancel'){cancelled=true;task.state='cancelled';data=task;}
     else if(match[2]==='rerun'){rerun=true;data={...task,id:'00000000-0000-0000-0000-888888888888',state:'running',rerun_of:task.id};rows.unshift(data);}
   }
   return route.fulfill({json:data});
 });
 await page.goto('ORIGIN');
 const recent=page.getByRole('region',{name:'Letzte Gespräche'});
 await recent.getByRole('button',{name:/Arbeitszimmer planen/}).waitFor();
 assert(await recent.locator('.list-row').count()===5,'Expected five initial conversations');
 assert(await page.getByRole('navigation',{name:'Hauptnavigation'}).getByRole('button',{name:'Aufträge',exact:true}).count()===0,'Tasks still in main navigation');
 assert(!await page.getByRole('button',{name:'Alle Aufträge anzeigen',exact:true}).isVisible(),'Diagnostics should start collapsed');
 await recent.getByRole('button',{name:'Mehr laden',exact:true}).click();
 await recent.getByRole('button',{name:/Noch ein Gespräch/}).waitFor();
 assert(await recent.locator('.list-row').count()===7,'Older conversations not loaded');
 await page.setViewportSize({width:1440,height:1000});
 await page.screenshot({path:'output/playwright/conversations-home.png',fullPage:true});
 await recent.getByRole('button',{name:/Arbeitszimmer planen/}).click();
 await page.getByRole('heading',{name:'Gespräche',exact:true}).waitFor();
 await page.getByText('Meine erste Frage',{exact:true}).waitFor();
 await page.getByText('Die erste Antwort',{exact:true}).waitFor();
 assert(await page.getByText('Frage 1',{exact:true}).isVisible(),'Current user message hidden');
 assert(await page.getByText('Antwort 1',{exact:true}).isVisible(),'Current response hidden');
 const input=page.getByRole('textbox',{name:'Nachricht an Lumen'});
 const tools=page.locator('.tool-activity').filter({has:page.locator('summary').filter({hasText:'Werkzeuge'})});
 await tools.locator('summary').waitFor();
 assert(!await tools.getAttribute('open'),'Tools should start collapsed');
 await tools.locator('summary').click();
 assert(await tools.locator('li').count()===2,'Repeated tool calls should be grouped by action');
 assert((await tools.textContent()).includes('×4'),'Search call count missing');
 assert((await tools.textContent()).includes('×3'),'Read call count missing');
 assert(await tools.getByText('Synthetic tool failure',{exact:true}).count()===1,'Tool failure missing or duplicated');
 await tools.screenshot({path:'output/playwright/conversations-tools-grouped.png'});
 await tools.locator('summary').click();

 assert(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'Long conversation expands the whole page');
 const box=await input.boundingBox();
 assert(box && box.y>=0 && box.y+box.height<=1000,'Composer outside viewport');
 await page.locator('.conversation-transcript').evaluate(el=>el.scrollTop=0);
 await page.waitForFunction(()=>document.querySelector('.conversation-transcript').scrollTop===0);
 rows[0].result += '\n\nZusätzlicher Testabsatz';
 await page.waitForFunction(()=>document.querySelector('.conversation-transcript').textContent.includes('Zusätzlicher Testabsatz'));
 assert(await page.locator('.conversation-transcript').evaluate(el=>el.scrollTop)<10,'Polling stole reading position');
 await page.screenshot({path:'output/playwright/conversations-long.png'});
 await page.setViewportSize({width:320,height:640});
 const mobileInput=await input.boundingBox();
 assert(mobileInput && mobileInput.y>=0 && mobileInput.y+mobileInput.height<=640,'Small viewport hides composer');
 assert(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'Small viewport grows document');
 await page.screenshot({path:'output/playwright/conversations-long-mobile.png'});
 await page.setViewportSize({width:1440,height:1000});
 await page.getByRole('button',{name:'Neues Gespräch',exact:true}).click();
 await page.getByRole('heading',{name:'Neues Gespräch',exact:true}).waitFor();
 assert(await input.inputValue()==='', 'New conversation keeps old draft');
 await page.waitForFunction(()=>document.querySelector('.conversation-composer textarea')===document.activeElement);
 assert(await page.getByText('Meine erste Frage',{exact:true}).count()===0,'New conversation keeps history');
 await page.getByRole('button',{name:'Neues Gespräch',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('.conversation-composer textarea')===document.activeElement);
 await page.getByRole('region',{name:'Letzte Gespräche'}).getByRole('button',{name:/Arbeitszimmer planen/}).click();
 await page.getByRole('heading',{name:'Arbeitszimmer planen',exact:true}).waitFor();
 // Switching a completed conversation must remove the previous answer and its history.
 for(const title of ['Sommerreise vorbereiten','Arbeitszimmer planen','Notizen ordnen','Arbeitszimmer planen']){
   await recent.getByRole('button',{name:new RegExp(title)}).click();
   await page.getByRole('heading',{name:title,exact:true}).waitFor();
   if(title==='Arbeitszimmer planen')await page.getByText('Meine erste Frage',{exact:true}).waitFor();
   const expected=title==='Arbeitszimmer planen'?2:1;
   assert(await page.locator('.conversation-main .answer').count()===expected,'Previous answers survived conversation switch to '+title);
 }
 await input.fill('Bitte weiter erläutern');
 submitError=true;
 await page.getByRole('button',{name:'Nachricht senden',exact:true}).click();
 await page.getByRole('alert').filter({hasText:'Synthetic send failure'}).waitFor();
 assert(await input.inputValue()==='Bitte weiter erläutern','Failed submit lost draft');
 submitError=false;
 await page.getByRole('button',{name:'Nachricht senden',exact:true}).click();
 await page.getByRole('button',{name:'Antwort stoppen',exact:true}).waitFor();
 assert(submitted.parent_id==='00000000-0000-0000-0000-000000000001','Continuation lost its parent');
 await page.waitForFunction(()=>document.querySelector('.tool-activity summary')?.textContent.includes('Notiz lesen'));
 assert(await tools.locator('summary').count()===1,'Tool activity summary duplicated');
 assert(await page.getByRole('heading',{name:'Gespräche',exact:true}).isVisible(),'Sending opened diagnostics');
 await page.getByRole('heading',{name:'Arbeitszimmer planen',exact:true}).waitFor();
 await page.waitForFunction(()=>document.querySelector('.recent-conversations [aria-current="true"]')?.textContent.includes('Arbeitszimmer planen'));
 const replyId=rows[0].id;
 await recent.getByRole('button',{name:/Sommerreise vorbereiten/}).click();
 await page.getByRole('heading',{name:'Sommerreise vorbereiten',exact:true}).waitFor();
 await recent.getByRole('button',{name:/Arbeitszimmer planen/}).click();
 await page.getByRole('button',{name:'Antwort stoppen',exact:true}).waitFor();
 assert(rows[0].id===replyId,'Fixture changed unexpectedly');
 assert(await page.getByText('Bitte weiter erläutern',{exact:true}).isVisible(),'Reopened stale conversation turn');
 assert(await recent.getByRole('button',{name:/Arbeitszimmer planen/}).count()===1,'Duplicate conversation');

 await page.getByRole('button',{name:'Antwort stoppen',exact:true}).click();
 await page.getByRole('button',{name:'Ausführung prüfen',exact:true}).click();
 await page.getByRole('heading',{name:'Aufträge prüfen',exact:true}).waitFor();
 assert(cancelled,'Stop not sent');
 await page.getByRole('button',{name:'Neu ausführen',exact:true}).click();
 await page.getByRole('button',{name:'Durchlauf stoppen',exact:true}).waitFor();
 assert(rerun,'Rerun not sent');
 await page.getByRole('button',{name:'Zum Gespräch',exact:true}).click();
 await page.getByRole('heading',{name:'Gespräche',exact:true}).waitFor();
 for(const width of [320,768,1024,1440]){
   await page.setViewportSize({width,height:1000});
   assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),'Conversation overflow '+width);
   assert(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'Conversation grows outside viewport '+width);
   if(width===320)await page.screenshot({path:'output/playwright/conversations-mobile.png',fullPage:true});
 }
 await page.screenshot({path:'output/playwright/conversations-chat.png',fullPage:true});
 await page.getByRole('button',{name:'Übersicht',exact:true}).click();
 for(const width of [320,768,1024,1440]){
   await page.setViewportSize({width,height:1000});
   assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),'Home overflow '+width);
 }
 await page.locator('.dashboard-diagnostics summary').click();
 await page.getByRole('button',{name:'Alle Aufträge anzeigen',exact:true}).click();
 await page.getByRole('heading',{name:'Aufträge prüfen',exact:true}).waitFor();
 await page.getByLabel('Sprache / Language').selectOption('en');
 await page.getByRole('heading',{name:'Check tasks',exact:true}).waitFor();
 await page.getByRole('button',{name:'Conversations',exact:true}).click();
 await page.getByRole('heading',{name:'Conversations',exact:true}).waitFor();
 await page.getByRole('button',{name:'New conversation',exact:true}).click();
 assert(await page.getByRole('button',{name:'Send message',exact:true}).isVisible(),'New conversation composer missing');
 await page.locator('.conversation-composer textarea').fill('A fresh topic');
 await page.getByRole('button',{name:'Send message',exact:true}).click();
 await page.getByRole('button',{name:'Stop response',exact:true}).waitFor();
 assert(!submitted.parent_id,'New conversation continues previous parent');
 await page.getByRole('button',{name:'New conversation',exact:true}).click();
 await page.locator('.conversation-composer textarea').fill('Delayed first prompt');
 delaySubmit=true;
 await page.getByRole('button',{name:'Send message',exact:true}).click();
 await page.getByRole('button',{name:'New conversation',exact:true}).click();
 await page.getByRole('heading',{name:'New conversation',exact:true}).waitFor();
 await page.locator('.conversation-composer textarea').fill('Unsent new topic');
 assert(releaseSubmit,'Delayed submit was not started');
 const lateResponse=page.waitForResponse(r=>r.url().endsWith('/api/tasks')&&r.request().method()==='POST');
 releaseSubmit();delaySubmit=false;await lateResponse;await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 await page.waitForFunction(()=>!document.querySelector('.conversation-composer .send').disabled);
 assert(await page.locator('.conversation-composer textarea').inputValue()==='Unsent new topic','Late submission overwrote new draft');
 assert(await page.getByRole('heading',{name:'New conversation',exact:true}).isVisible(),'Late submission reopened old conversation');

 // A submission finishing after a switch to another existing conversation must stay in A.
 await page.getByLabel('Sprache / Language').selectOption('de');
 for(const fail of [false,true]){
   await recent.getByRole('button',{name:/Sommerreise vorbereiten/}).click();
   await page.getByRole('heading',{name:'Sommerreise vorbereiten',exact:true}).waitFor();
   await input.fill('Delayed continuation A');
   delaySubmit=true;releaseSubmit=null;submitError=fail;
   await page.getByRole('button',{name:'Nachricht senden',exact:true}).click();
   await recent.getByRole('button',{name:/Notizen ordnen/}).click();
   await page.getByRole('heading',{name:'Notizen ordnen',exact:true}).waitFor();
   await input.fill('Draft for B');
   assert(releaseSubmit,'Delayed continuation not started');
   const lateResponse=page.waitForResponse(r=>r.url().endsWith('/api/tasks')&&r.request().method()==='POST');
 releaseSubmit();delaySubmit=false;await lateResponse;await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
   await page.waitForFunction(()=>!document.querySelector('.conversation-composer .send').disabled);
   assert(await input.inputValue()==='Draft for B','Late A response erased draft B');
   assert(await page.getByRole('heading',{name:'Notizen ordnen',exact:true}).isVisible(),'Late A response changed selected conversation');
   assert(await page.getByRole('alert').filter({hasText:'Synthetic send failure'}).count()===0,'Late A failure appeared in B');
   if(!fail){rows[0].state='completed';rows[0].result='Only A result';}
 }
 submitError=false;
 await page.getByLabel('Konto und Arbeitsraum').click();
 const workspaceSelect=page.getByRole('combobox',{name:'Arbeitsraum',exact:true});
 await page.evaluate(()=>window.confirm=()=>false);
 await workspaceSelect.selectOption('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb');
 assert(await workspaceSelect.inputValue()===space,'Cancelled workspace switch changed scope');
 assert(await input.inputValue()==='Draft for B','Cancelled workspace switch lost draft');
 await page.evaluate(()=>window.confirm=()=>true);
 await workspaceSelect.selectOption('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb');
 await page.getByRole('heading',{name:'Neues Gespräch',exact:true}).waitFor();
 assert(await input.inputValue()==='','Accepted workspace switch kept old draft');
 reader=true;
 await page.reload();
 await page.getByLabel('Sprache / Language').selectOption('en');
 await page.getByRole('button',{name:'Conversations',exact:true}).click();
 await page.getByText('You have read access here.',{exact:true}).waitFor();
 assert(await page.getByRole('textbox',{name:'Message to Lumen',exact:true}).count()===0,'Reader gets composer');
 reader=false;empty=true;
 await page.goto('ORIGIN/?app=conversations');
 await page.getByLabel('Sprache / Language').selectOption('en');
 await page.getByText('Your conversations will appear here.',{exact:true}).waitFor();
 listError=true;
 await page.reload();
 await page.getByRole('alert').filter({hasText:'Synthetic list failure'}).waitFor();
 assert(errors.length===0,'Browser errors: '+errors.join('; '));
 return 'PASS: exactly one answer per turn after repeated switches, grouped tool counts/errors, stable conversation identity/title, latest turn reopening, delayed A success/failure preserving B, bounded long history, visible composer at 320x640, repeated new-conversation focus and new root, five + more, continuation parent, failed draft, stop/rerun, diagnostics navigation, DE/EN, reader/empty/error states and 320/768/1024/1440 layouts.';
}`;
let output;
try { output=execFileSync('bash',[cli,'-s=lumen-server-conversations','run-code',code.replaceAll('ORIGIN',origin)],{encoding:'utf8'}); }
catch(e) { console.error(e.stdout || e.message); process.exit(1); }
require('node:fs').writeFileSync('/tmp/lumen-conversations-browser-result.txt', output);
console.log(output.split('### Ran Playwright code')[0]);
if(output.includes('### Error') || !output.includes('### Result'))process.exit(1);
