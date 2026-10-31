async page=>{
 await page.setViewportSize({width:390,height:844});
 await page.goto('http://127.0.0.1:18670/tests/inbox-tasks.html?delay=100');
 const first=page.getByRole('button',{name:'Angebot prüfen Offen · 2026-11-06',exact:true});
 await first.click();
 const content=page.locator('.inbox-body');await content.waitFor();
 const box=await content.boundingBox();
 if(!box||box.y<0||box.y>=844)throw Error('Selected task is outside the visible viewport');
 if(await page.locator('.inbox-list').isVisible())throw Error('Task list still hides the selected task');
 if(!await page.getByRole('region',{name:'Aufgabendetails',exact:true}).evaluate(e=>e===document.activeElement))throw Error('Detail view did not receive keyboard focus');
 await page.getByRole('button',{name:'Zur Aufgabenliste',exact:true}).click();
 if(!await first.isVisible()||!await first.evaluate(e=>e===document.activeElement))throw Error('Back did not restore task selection/focus');
 await page.setViewportSize({width:1440,height:1000});
 await first.click();
 if(!await page.locator('.inbox-list').isVisible()||!await content.isVisible())throw Error('Desktop no longer shows both panes');
 return {selected_content_in_view:true,back_and_focus:true,desktop_two_panes:true};
}
