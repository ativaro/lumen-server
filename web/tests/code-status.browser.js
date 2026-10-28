async page=>{
 page.setDefaultTimeout(10000);
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 page.on('dialog',d=>d.accept());await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1280,height:900});
 const status=page.locator('.cs-run-status'),prompt=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 await status.getByText('Bereit',{exact:true}).waitFor();await prompt.fill('UI Status prüfen');await page.getByRole('button',{name:'Senden',exact:true}).click();
 await status.getByText('OpenCode arbeitet …',{exact:true}).waitFor();
 await page.getByRole('button',{name:'Rückfrage zeigen',exact:true}).click();await status.getByText('Wartet auf deine Antwort',{exact:true}).waitFor();
 await page.getByRole('radio',{name:'Kompakt',exact:false}).check();await page.getByRole('button',{name:'Antwort senden',exact:true}).click();
 await status.getByText('OpenCode arbeitet …',{exact:true}).waitFor();await page.getByRole('button',{name:'Stoppen',exact:true}).click();await status.getByText('Abgebrochen',{exact:true}).waitFor();
 if(await status.textContent().then(x=>x.includes('Erledigt')))throw Error('Cancellation displayed as success');
 return {passed:true,ready:true,running:true,question:true,cancelled:true};
}
