async page=>{
 const assert=(v,m)=>{if(!v)throw Error(m);},origin='http://127.0.0.1:45949';
 assert(new URL(page.url()).origin===origin,'Private loopback fixture required');
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');page.removeAllListeners('dialog');
 const calls=[],blocked=[],errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',()=>{throw Error('Apply must not open another dialog');});
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));page.setDefaultTimeout(10000);
 const id='10000000-0000-4000-8000-000000000091',runId='20000000-0000-4000-8000-000000000091',taskId='30000000-0000-4000-8000-000000000091';
 let entry={id,kind:'code',title:'Lumen Code · Wetterstation',description:'Ein privates Code-Projekt.',definition:{prompt:'Verbessere die Messwerte.'},project_id:null,revision:1,favorite:false,archived:false,last_task:null},head=null,run=null,done=false,applied=false;
 const prepared={'main.py':'value=2\n','README.md':'Eine echte Prüffassung.\n'},sha='a'.repeat(64),diff='--- a/main.py\n+++ b/main.py\n@@ -1 +1 @@\n-value=1\n+value=2\n';
 const task=()=>({id:taskId,prompt:'Setze den Wert auf 2.',kind:'assistant',state:done?'completed':'running',result:done?'Prüffassung bereit. Tests nicht ausgeführt.':'Dateien werden bearbeitet.',artifact_id:done?'40000000-0000-4000-8000-000000000091':null,error:null,can_write:true});
 await page.route('**/api/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname,method=req.method(),body=req.postDataJSON();calls.push({path,method,body});const send=json=>route.fulfill({json});
  if(path==='/api/code-library'&&method==='GET')return send({items:[entry],next:null});
  if(path==='/api/code-library/'+id&&method==='GET')return send(entry);
  if(path==='/api/code-library/'+id&&method==='PUT'){assert(body.revision===entry.revision,'Entry CAS lost');entry={...entry,...body,revision:entry.revision+1};return send(entry);}
  if(path.endsWith('/sources')){if(method==='POST'){assert(body.entry_revision===entry.revision&&body.files['main.py']==='value=1\n','Uploaded text lost');head={entry_revision:entry.revision,repo_revision:1,sha256:'b'.repeat(64),files:body.files};return send(head);}return head?send(head):route.fulfill({status:409,json:{detail:'Bitte zuerst Code-Projektdateien bereitstellen.'}});}
  if(path.endsWith('/coding-runs')){if(method==='POST'){assert(body.prompt==='Setze den Wert auf 2.'&&body.entry_revision===entry.revision&&body.repo_revision===head.repo_revision&&body.idempotency_key,'Coding start contract lost');run={run_id:runId,task_id:taskId,state:'queued',entry_revision:entry.revision,repo_revision:1};entry={...entry,last_task:taskId};return send(run);}return send({items:run?[{...run,state:done?'completed':'running',has_result:done,applied_revision:applied?2:null}]:[]});}
  if(path==='/api/tasks/'+taskId)return send(task());
  if(path==='/api/tasks/'+taskId+'/tools')return send([{id:'step-1',name:'lumen_code_file_read',state:'completed',error:null},{id:'step-2',name:'lumen_code_file_write',state:'completed',error:null}]);
  if(path.endsWith('/coding-runs/'+runId))return send({run_id:runId,publication:applied?'applied':'prepared_unverified',applied_revision:applied?2:null,files:prepared,manifest:{source_sha256:sha,base_repo_revision:1,profile:'text-v1',state:'completed',diff:{output:diff},test:{operation:'not_run',reason:'isolation_unavailable'}}});
  if(path.endsWith('/apply')){assert(body.entry_revision===entry.revision&&body.repo_revision===1&&body.sha256===sha&&body.confirm_unverified===true,'Exact review acknowledgement missing');applied=true;head={...head,repo_revision:2,files:prepared,sha256:sha};return send({run_id:runId,publication:'applied',applied_revision:2,sha256:sha});}
  blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unqualified API'}});
 });
 await page.goto(origin+'/tests/code-wiring.html?app=code&presentation=desktop');await page.evaluate(e=>window.wiringFixture.library(e),entry);
 await page.getByRole('heading',{name:'Hier beginnt dein Code-Projekt',exact:true}).waitFor();
 await page.locator('.lc-file-import input').setInputFiles({name:'main.py',mimeType:'text/plain',buffer:Buffer.from('value=1\n')});
 const composer=page.getByRole('textbox',{name:'Dein Auftrag',exact:true});await composer.waitFor();
 await composer.fill('Neue Zeile');await composer.press('Shift+Enter');assert((await composer.inputValue()).includes('\n'),'Shift Enter must make a newline');
 await composer.fill('Setze den Wert auf 2.');await composer.press('Enter');await page.getByText('Dateien werden bearbeitet.',{exact:true}).waitFor();
 assert(calls.filter(c=>c.path.endsWith('/coding-runs')&&c.method==='POST').length===1,'Enter must start exactly one task');
 await page.getByRole('tab',{name:'Arbeitsschritte',exact:true}).click();await page.locator('.tool-activity summary').click();await page.getByText('Code lesen',{exact:false}).first().waitFor();
 done=true;await page.getByRole('heading',{name:'Deine Prüffassung',exact:true}).waitFor();await page.getByRole('status').filter({hasText:'Tests nicht ausgeführt'}).waitFor();
 const apply=page.getByRole('button',{name:'Änderungen übernehmen',exact:true});assert(await apply.isDisabled(),'Unexecuted tests need explicit acknowledgement');
 assert((await page.getByLabel('Tatsächlicher Diff').textContent()).includes('+value=2'),'Actual diff missing');
 for(const theme of ['graphite','atelier','glass','midnight'])for(const width of [390,1440]){await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Coding overflow '+theme+' '+width);await page.screenshot({path:'output/playwright/coding/review-'+theme+'-'+width+'.png',fullPage:true,animations:'disabled'});}
 await page.setViewportSize({width:1440,height:1000});await page.getByRole('checkbox',{name:'Ich habe den Diff geprüft und möchte diese Dateien ohne ausgeführte Tests übernehmen.',exact:true}).check();await page.evaluate(()=>document.documentElement.dataset.theme='graphite');await page.screenshot({path:'output/playwright/coding/review-active-graphite.png',fullPage:true,animations:'disabled'});await apply.click();await page.getByRole('heading',{name:'Änderungen übernommen',exact:true}).waitFor();
 assert(calls.filter(c=>c.path.endsWith('/apply')).length===1,'Apply must be one action');
 await page.getByRole('tab',{name:'Dateien',exact:true}).click();await page.getByRole('combobox',{name:'Datei',exact:true}).selectOption('README.md');assert((await page.getByLabel('Dateiinhalt').textContent())==='Eine echte Prüffassung.\n','Candidate file not inspectable');
 await page.evaluate(()=>window.wiringFixture.unmount());await page.locator('.lc-coding').waitFor({state:'detached'});await page.evaluate(e=>window.wiringFixture.library(e),entry);await page.getByRole('heading',{name:'Änderungen übernommen',exact:true}).waitFor();
 assert(calls.filter(c=>c.path.endsWith('/apply')).length===1&&calls.filter(c=>c.path.endsWith('/coding-runs')&&c.method==='POST').length===1,'Reopen must only read');
 assert(!blocked.length,'Coding escaped own APIs: '+JSON.stringify(blocked));assert(!errors.length,errors.join(';'));
 return {passed:true,realReact:true,syntheticAPI:true,upload:true,enterStart:true,shiftEnter:true,toolProgress:true,realDiff:true,explicitUnverifiedApply:true,reopenReadOnly:true,themes:4,widths:[390,1440],calls,blocked,errors};
}
