async page=>{
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 await page.goto(origin+'/tests/code-chat.html?model-failure');
 const alert=page.getByRole('alert').filter({hasText:'Eine Verbindung wird gerade geprüft.'});await alert.waitFor();
 await alert.getByRole('button',{name:'Aktualisieren',exact:true}).click();
 const model=page.getByRole('combobox',{name:'Modell für diesen Auftrag',exact:true});
 await model.locator('option').filter({hasText:'Testmodell'}).waitFor({state:'attached'});
 await alert.waitFor({state:'hidden'});return {passed:true,retryRestoresModelSelection:true,staleErrorCleared:true};
}
