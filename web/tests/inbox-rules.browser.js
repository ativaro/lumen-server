async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m);};
 const button=name=>page.getByRole('button',{name,exact:true});
 await button('Neue Regel').click();
 await button('Wenn eine neue Mail eintrifft').click();
 await page.getByRole('combobox',{name:'Beispielmail für den Test',exact:true}).selectOption('12');
 await button('Übernehmen').click();await button('Aktion ergänzen').click();
 await button('Mail bearbeiten Verschieben, markieren, ablegen oder eine Antwort vorbereiten.').click();
 await page.getByRole('combobox',{name:'Mailaktion',exact:true}).selectOption('label');
 await page.getByRole('textbox',{name:'Label',exact:true}).fill('Prüfen');await button('Übernehmen').click();
 await page.getByRole('textbox',{name:'Name',exact:true}).fill('Neue Offerten prüfen');await button('Weiter zur Prüfung').click();
 assert((await page.getByRole('list').innerText()).includes('Label hinzufügen · Prüfen'),'Review shows actual parameters');
 await button('Pausiert speichern').click();assert(!(await button('Aktivieren').isEnabled()),'No activation before test');
 const link=await page.getByRole('link',{name:'In Code & Automation öffnen',exact:true}).getAttribute('href');
 await button('Testlauf').click();await button('Test starten').click();await button('Aktivieren').waitFor({state:'visible'});
 await page.getByText('Erfolgreich',{exact:true}).waitFor({state:'visible'});await button('Aktivieren').click();await button('Pausieren').waitFor({state:'visible'});
 await button('In den Papierkorb: Neue Offerten prüfen').click();await button('In den Papierkorb').click();await button('Papierkorb').click();
 await button('Neue Offerten prüfen Im Papierkorb Öffnen').click();await button('Wiederherstellen: Neue Offerten prüfen').click();await button('Wiederherstellen').click();await button('Aktive Regeln').click();
 await page.getByRole('button').filter({hasText:'Neue Offerten prüfen'}).click();
 assert(await page.getByRole('link',{name:'In Code & Automation öffnen',exact:true}).getAttribute('href')===link,'Same Code identity after restore');
 assert(!(await button('Aktivieren').isEnabled()),'Restored rule remains paused and needs a new test');
 await page.getByRole('tab',{name:'Ablauf',exact:true}).click();
 return {creation:true,review:true,activation_gate:true,archive_restore_same_id:true,link};
}
