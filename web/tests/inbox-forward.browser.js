async tab=>{
 const page=tab.playwright,assert=(value,message)=>{if(!value)throw Error(message);};
 await tab.goto('http://127.0.0.1:18670/tests/inbox-chat.html?scenario=forward&direct=1&newsletter=1');
 await page.locator('.li-split summary').click();
 await page.getByRole('button',{name:'Weiterleiten',exact:true}).click();
 await page.getByRole('button',{name:'Original entfernen',exact:true}).waitFor({state:'visible'});
 assert(!(await page.getByRole('textbox',{name:'Nachricht',exact:true}).innerText()).trim(),'Comment is separate, with no empty quote markers');
 const state=await tab.getAXState({emit:false,disableDiffing:true});
 assert(state.includes('heading Dein Angebot'),'Formatted heading remains visible in the isolated original');
 await page.getByRole('textbox',{name:'Nachricht',exact:true}).fill('Bitte prüfe dieses Angebot.');
 await page.getByRole('combobox',{name:'Empfänger',exact:true}).fill('reader@example.test');
 await page.getByRole('button',{name:'Schließen und als Entwurf behalten',exact:true}).click();
 const requests=await page.evaluate(()=>JSON.parse(document.querySelector('#fixture-log').textContent));
 const saved=requests.filter(r=>r.path.startsWith('/api/inbox/drafts')&&['PUT','POST'].includes(r.method));
 assert(saved.some(r=>r.body.forward&&r.body.body.includes('Bitte prüfe')),'Forward flag and own comment are persisted');
 assert(!requests.some(r=>r.path.endsWith('/approve')),'No mail sent in test');
 return {formatted_original:true,separate_comment:true,draft_preserved:true,no_send:true};
}
