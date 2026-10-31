async page=>{
 await page.setViewportSize({width:1440,height:1000});
 await page.goto('http://127.0.0.1:18670/tests/inbox-tasks.html?delay=100&count=125');
 await page.getByRole('button',{name:'Zusatzaufgabe 124 Offen · 2026-11-06',exact:true}).click();
 await page.locator('.inbox-body').filter({hasText:'Langer Prüftext 124'}).waitFor();
 const rect=await page.locator('.inbox-reading').boundingBox();
 if(!rect||rect.y<0||rect.y+rect.height>1001)throw Error('Reader disappears when selecting from a long list');
 await page.locator('.inbox-reading').evaluate(e=>e.scrollTop=1000);
 await page.getByRole('button',{name:'Angebot prüfen Offen · 2026-11-06',exact:true}).click();
 await page.getByText('Die Rückmeldung ist bis Freitag nötig.',{exact:true}).waitFor();
 if(await page.locator('.inbox-reading').evaluate(e=>e.scrollTop)!==0)throw Error('New task does not start at its beginning');
 return {long_list_reader_visible:true,independent_reader_scroll:true,new_task_starts_at_top:true};
}
