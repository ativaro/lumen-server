async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 await page.goto(origin+'/tests/setup-navigation.html?app=conversations');
 const input=page.getByRole('textbox',{name:'Nachricht an Lumen'}),link=page.getByRole('link',{name:'Dienstzugänge einrichten'});
 await input.fill('Noch nicht senden.\n\nQuelle vergleichen.');
 const instance=await page.locator('main').getAttribute('data-instance');
 await link.click();
 await page.getByRole('heading',{name:'Dienstzugänge',exact:true}).waitFor();
 if(!page.url().includes('section=connections'))throw Error('Wrong settings section');
 if(await page.locator('main').getAttribute('data-instance')!==instance)throw Error('Setup reloaded the app');
 await page.goBack();await input.waitFor();
 if(await input.inputValue()!=='Noch nicht senden.\n\nQuelle vergleichen.')throw Error('Draft lost');
 if(!await page.getByTestId('context').isVisible())throw Error('Conversation context lost');
 await page.getByRole('checkbox').check();
 await page.evaluate(()=>window.confirm=()=>false);await link.click();
 if(!await input.isVisible())throw Error('Discard refusal ignored');
 return {passed:true,draftPreserved:true,contextPreserved:true,setupSection:true,noReload:true,discardRefusal:true};
}
