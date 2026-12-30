async tab=>{
 const page=tab.playwright,assert=(value,message)=>{if(!value)throw Error(message);};
 await tab.goto('http://127.0.0.1:18670/tests/calendar-gap.html?design=1');
 await page.locator('.li-time-event').first().waitFor(); await page.waitForTimeout(500); await page.getByRole('button',{name:'Neuer Termin',exact:true}).press('Enter');
 await page.getByRole('textbox',{name:'Titel',exact:true}).fill('Tastaturprüfung');
 await page.getByRole('button',{name:'Terminfarbe: Rose',exact:true}).press('Enter');
 await page.getByRole('textbox',{name:'Neues Label',exact:true}).fill('Planung');
 await page.getByRole('textbox',{name:'Neues Label',exact:true}).press('Enter');
 await page.getByRole('button',{name:'Label entfernen: Planung',exact:true}).waitFor({state:'visible'});
 await page.locator('summary').filter({hasText:'Wiederholung & Erinnerung'}).click();
 await page.getByRole('combobox',{name:'Wiederholung',exact:true}).selectOption('weekly');
 await page.getByRole('spinbutton',{name:'Alle Wochen',exact:true}).fill('0');
 await page.locator('summary').filter({hasText:'Wiederholung & Erinnerung'}).click();
 await page.getByRole('button',{name:'Termin speichern',exact:true}).click();
 assert(await page.getByRole('spinbutton',{name:'Alle Wochen',exact:true}).isVisible(),'Invalid collapsed field is opened for correction');
 assert(!await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent).some(c=>c.method==='POST'&&/\/events$/.test(c.path))),'Invalid form does not save');
 await page.getByRole('spinbutton',{name:'Alle Wochen',exact:true}).fill('1');
 await page.getByRole('button',{name:'Termin speichern',exact:true}).press('Enter');
 await page.getByRole('button',{name:'Neuer Termin',exact:true}).waitFor({state:'visible'});
 return {keyboard_color:true,keyboard_label:true,hidden_invalid_field_revealed:true,no_invalid_save:true,keyboard_save:true};
}
