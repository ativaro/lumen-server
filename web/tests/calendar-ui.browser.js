async (page,screenshot)=>{
 const assert=(value,message)=>{if(!value)throw Error(message);};
 await page.goto('http://127.0.0.1:18670/tests/calendar-gap.html?design=1&style-error=1');
 await page.getByRole('button',{name:'Neuer Termin',exact:true}).click();
 await page.getByRole('textbox',{name:'Titel',exact:true}).fill('Gemeinsam planen');
 await page.getByRole('combobox',{name:'Teilnehmende',exact:true}).fill('lea@example.test');
 await page.getByRole('button',{name:'Terminfarbe: Blau',exact:true}).click();
 await page.getByRole('textbox',{name:'Neues Label',exact:true}).fill('Arbeit');
 await page.getByRole('button',{name:'Label hinzufügen',exact:true}).click();
 let calls=await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent));
 assert(!calls.some(c=>c.path==='/api/inbox/preferences/calendar'&&c.body?.event_styles),'New colour stays with the unsaved form');
 await page.getByRole('button',{name:'Speichern und einladen',exact:true}).click();
 await page.getByRole('alert').filter({hasText:'Kennzeichnung vorübergehend nicht erreichbar'}).waitFor({state:'visible'});
 assert(await page.getByRole('button',{name:'Label entfernen: Arbeit',exact:true}).isVisible() && await page.evaluate(()=>document.querySelector('.li-event-title input').value==='Gemeinsam planen'),'Saved event and label remain available after preference failure');
 await page.getByRole('button',{name:'Speichern und einladen',exact:true}).click();
 await page.getByRole('button',{name:'Im Schreibplatz prüfen',exact:true}).waitFor({state:'visible'});
 await page.getByRole('button',{name:'Im Schreibplatz prüfen',exact:true}).click();
 calls=await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent));
 assert(calls.filter(c=>c.method==='POST'&&/\/events$/.test(c.path)).length===1,'Retry does not create a duplicate event');
 assert(calls.some(c=>c.body?.event_styles&&Object.values(c.body.event_styles).some(s=>s.color==='blue'&&s.labels.includes('Arbeit'))),'Appearance is saved with the event');
 assert(calls.some(c=>c.path.endsWith('/invitation'))&&!calls.some(c=>c.path.endsWith('/approve')),'Invitation stays a reviewed draft');
 await page.getByRole('button',{name:'Zur Kalenderübersicht',exact:true}).click();
 for(const name of ['Monat','Agenda','Tag','Woche'])await page.getByRole('button',{name,exact:true}).click();
 const edges=await page.evaluate(()=>['.li-time-head','.li-time-all','.li-time-scroll'].map(q=>[...document.querySelector(q).children].map(e=>e.getBoundingClientRect().x)));
 assert(edges.every(row=>row.every((x,i)=>Math.abs(x-edges[0][i])<.1)),'Calendar columns remain aligned');
 assert(await page.evaluate(()=>[...document.querySelectorAll('.li-time-event')].every(e=>getComputedStyle(e).overflowY==='hidden')),'Short events have no inner scrollbar');
 // A cancellation whose times cannot be shown is still named as one.
 await page.locator('.li-calendar-options > summary').click();
 await page.getByText('Einladung / ICS öffnen',{exact:true}).click();
 await page.locator('input[aria-label="ICS-Datei"]').setInputFiles({name:'absage.ics',mimeType:'text/calendar',buffer:Buffer.from('BEGIN:VCALENDAR')});
 await page.getByRole('heading',{name:'Abgesagter Termin',exact:true}).waitFor({state:'visible'});
 assert(!(await page.locator('.li-calendar-options').innerText()).includes('undefined'),'A cancellation without times shows no placeholder');
 for(const title of ['Import A','Import B']){
  if(title==='Import B')await page.getByText('Einladung / ICS öffnen',{exact:true}).click();
  await page.locator('input[aria-label="ICS-Datei"]').setInputFiles({name:title+'.ics',mimeType:'text/calendar',buffer:Buffer.from(title)});
  await page.getByRole('heading',{name:title,exact:true}).waitFor();
  const save=page.getByRole('button',{name:'In Kalender übernehmen',exact:true});
  await save.dblclick();
  const saves=await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent).filter(c=>c.path.endsWith('/invitations')));
  assert(saves.filter(c=>c.body.ics===title).length===1,'Import should save the file once');
  assert(new Set(saves.map(c=>c.body.id)).size===saves.length,'Second file reused the first event ID');
  await page.locator('.li-time-event').filter({hasText:title}).waitFor();
 }
 assert(await page.locator('.li-time-event').filter({hasText:/Import [AB]/}).count()===2,'Both imported events must remain in the calendar');
 if(screenshot){await page.locator(".li-calendar-options > summary").click();await screenshot("imports");}
 return {cancellation_preview:true,new_event_style:true,failed_style_retained:true,no_duplicate_on_retry:true,invitation_review:true,views:true,columns_aligned:true,no_inner_scrollbars:true};
}
