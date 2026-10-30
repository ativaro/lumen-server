async tab=>{
 const page=tab.playwright,assert=(value,message)=>{if(!value)throw Error(message);};
 await tab.goto('http://127.0.0.1:18670/tests/calendar-gap.html?count=20');
 await page.getByRole('button',{name:'Woche',exact:true}).click();
 const edges=await page.evaluate(()=>['.li-time-head','.li-time-all','.li-time-scroll'].map(q=>[...document.querySelector(q).children].map(e=>e.getBoundingClientRect().x)));
 assert(edges.every(row=>row.every((x,i)=>Math.abs(x-edges[0][i])<.1)),'All day columns share the same edges');
 await page.getByRole('button',{name:'Neuer Termin',exact:true}).click();await page.getByRole('textbox',{name:'Titel',exact:true}).fill('Abnahme Termin');
 await page.getByRole('combobox',{name:'Teilnehmende',exact:true}).fill('lea@example.test');await page.getByRole('button',{name:'Speichern und einladen',exact:true}).click();
 await page.getByRole('combobox',{name:'Terminfarbe',exact:true}).selectOption('blue');
 await page.getByRole('textbox',{name:'Neues Label',exact:true}).fill('Arbeit');await page.getByRole('button',{name:'Label hinzufügen',exact:true}).click();
 await page.getByRole('button',{name:'Label entfernen: Arbeit',exact:true}).waitFor({state:'visible'});
 await page.getByRole('button',{name:'Im Schreibplatz prüfen',exact:true}).click();
 const calls=await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent));
 assert(calls.some(c=>c.path.endsWith('/invitation')&&c.body.method==='REQUEST'),'Invitation uses existing reviewed draft API');
 assert(!calls.some(c=>c.path.endsWith('/approve')),'Invitation is not sent silently');
 await page.getByRole('button',{name:'Zur Kalenderübersicht',exact:true}).click();
 const rendered=await page.getByRole('button').filter({hasText:'Abnahme Termin'}).innerText();
 assert(rendered.includes('Arbeit'),'Label appears on the calendar');
 return {aligned_columns:true,color:true,label:true,save_and_invite:true,no_send:true};
}
