// Playwright callable after the isolated Q09 synthetic B-entry fixture is open.
// Observe API invocation only; never access the operator clipboard.
export default async function entryClipboardLifecycle(page) {
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 // Observe the actual clipboard API invocation, not the personal OS clipboard.
 await page.evaluate(()=>{__q09.copies=0;__q09.copyValueCorrect=false;
  Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async value=>{
   __q09.copies++;__q09.copyValueCorrect=value==='SYNTHETIC-Q09-B-PERSONAL';
  }}});
 });
 await page.getByRole('button',{name:'Q09-B-PERSONAL-EDITED Anmeldung',exact:true}).click();
 await page.getByRole('button',{name:'Kopieren: Passwort / Token',exact:true}).click();
 await page.waitForFunction(()=>__q09.copies===1);
 assert(await page.evaluate(()=>__q09.copyValueCorrect),'visible copy control did not receive fixture secret');
 await page.evaluate(()=>{__q09.hold=true;__q09.holdMethod='field'});
 await page.getByRole('button',{name:'Kopieren: Passwort / Token',exact:true}).click();
 await page.waitForFunction(()=>__q09.held.length===1);
 await page.getByRole('button',{name:'Neuer Eintrag',exact:true}).click();
 await page.getByRole('textbox',{name:'Titel',exact:true}).waitFor();
 const copies=await page.evaluate(async()=>{__q09.release();await Promise.resolve();await Promise.resolve();return __q09.copies});
 assert(copies===1,'STALE_ENTRY_COPY_AFTER_UNMOUNT '+copies);
}
