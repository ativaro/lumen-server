async page=>{
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 const select=page.getByRole('combobox',{name:'Modell für diesen Auftrag',exact:true});
 // Each call is her coming back to the project: `usual` is the model her settings name by now.
 const open=async usual=>{await page.goto(origin+'/tests/code-chat.html?usual='+usual);await select.locator('option').filter({hasText:'Zweitmodell'}).waitFor({state:'attached'});};
 const shows=async(model,when)=>{const value=await select.inputValue();if(value!==model)throw Error(when+': the field shows '+value+', not '+model);};
 const send=async()=>{await page.evaluate(()=>{delete window.turnModel;});await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).fill('Weiter.');await page.getByRole('button',{name:'Senden',exact:true}).click();await page.waitForFunction(()=>window.turnModel!==undefined);return page.evaluate(()=>window.turnModel);};

 await open('synthetic/model');await shows('synthetic/model','first visit');
 await open('synthetic/second');await shows('synthetic/second','another model in the settings, none chosen here');
 await open('other/model');await shows('other/model','another provider in the settings');
 // Without a choice of her own the turn names no model: the server takes the one of her settings.
 let sent=await send();if(sent!==null)throw Error('Without her choice the turn carries '+sent);
 // The field is closed while that turn runs; the next visit starts idle.
 await open('other/model');await select.selectOption('other/second');
 await open('other/model');await shows('other/second','her choice for this project');
 sent=await send();if(sent!=='other/second')throw Error('Her choice is not sent: '+sent);
 await open('synthetic/model');await shows('synthetic/model','her choice is of a provider she left');
 return {passed:true,settingsFollowed:true,ownChoiceKept:true};
}
