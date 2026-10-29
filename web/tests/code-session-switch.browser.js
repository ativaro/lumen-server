async page=>{
 page.removeAllListeners('dialog');page.on('dialog',dialog=>dialog.accept());
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback only');
 await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/tests/code-chat.html?session-switch');
 await page.getByText('OLD_SESSION_FAILURE',{exact:true}).waitFor();
 await page.getByRole('button',{name:'Gespräche',exact:true}).click();
 await page.getByRole('button',{name:/Zweites Gespräch/}).click();
 await page.getByRole('heading',{name:'Was möchtest du bauen?',exact:true}).waitFor();
 await page.waitForTimeout(300);
 if(await page.getByText('OLD_SESSION_FAILURE',{exact:true}).count())throw Error('Previous session status survived switch');
 return {passed:true,previousTaskCleared:true};
}
