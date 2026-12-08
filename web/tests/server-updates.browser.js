// The updates page around a switch: the way back names its target, the running step is marked and a server that
// does not answer meanwhile is not shown as an error.
async page => {
 const origin=new URL(page.url()).origin;
 await page.goto('about:blank');await page.unrouteAll({behavior:'wait'});
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.goto(origin+'/tests/server-updates.html');await page.waitForFunction(()=>!!window.__mount);
 await page.evaluate(()=>{
  const release=(sequence,version)=>({sequence,version,revision:'a'.repeat(40),schema:1,notes:''});
  window.server={available:true,manager:'docker',phase:'downloaded',message:'Version ist heruntergeladen und bereit zur Installation.',
   current:release(1,'eins'),previous:release(0,'null-null'),candidate:release(2,'zwei'),downloaded:2,rollback:true,busy:false};
  window.away=false;
  window.fetch=async(url,options)=>{
   if(window.away)throw new TypeError('Failed to fetch');
   if(options.method==='POST'){window.server={...window.server,busy:true};return Response.json({accepted:true});}
   return Response.json(window.server);
  };
  window.__mount();
 });
 const check=(value,message)=>{if(!value)throw Error(message);};
 const box=page.locator('.server-updates');
 await box.getByRole('button',{name:'Zurück zu null-null',exact:true}).waitFor();
 await box.getByRole('button',{name:'Jetzt installieren',exact:true}).click();
 await box.getByRole('button',{name:'Sichern und installieren',exact:true}).click();
 await box.locator('[aria-current="step"]',{hasText:'Sichern'}).waitFor();
 await page.evaluate(()=>{window.away=true;});
 await box.getByText('Der Server wird gerade umgestellt').waitFor({timeout:10000});
 check(!(await box.innerText()).includes('Failed to fetch'),'Raw fetch error shown during the switch');
 check(await box.getByRole('alert').count()===0,'Expected silence raised an alert');
 check(await box.locator('[aria-current="step"]').count()===1,'Running step no longer marked');
 await page.evaluate(()=>{window.server={...window.server,busy:false,phase:'complete',message:'Lumen wurde aktualisiert und ist bereit.',
  current:window.server.candidate,previous:window.server.current};window.away=false;});
 await box.getByRole('button',{name:'Zurück zu eins',exact:true}).waitFor({timeout:10000});
 check(await box.locator('.update-progress').count()===0,'Progress stayed after the switch');
 await page.evaluate(()=>{window.away=true;});
 await box.getByRole('alert').waitFor({timeout:10000}); // without a switch, a lost server is still an error
 return 'ok';
}
