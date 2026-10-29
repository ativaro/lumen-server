async page=>{
 page.removeAllListeners("dialog");page.on("dialog",dialog=>dialog.accept());
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback only');
 await page.goto(origin+'/tests/code-chat.html?foreign-history');
 await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).waitFor();
 await page.waitForTimeout(500);
 if(await page.evaluate(()=>window.foreignTaskReads||0))throw Error('Another session task was fetched into this conversation');
 if(await page.getByText('FOREIGN_SESSION_RESULT',{exact:true}).count())throw Error('Another session result was shown');
 return {passed:true,otherSessionIgnored:true};
}
