async tab=>{
 const p=tab.playwright,assert=(v,m)=>{if(!v)throw Error(m);};
 const samples=[];
 for(const baseline of [true,false]){
  await tab.goto('http://127.0.0.1:18670/tests/inbox-tasks.html?delay=200'+(baseline?'&baseline=1':''));
  await p.getByRole('button',{name:'Angebot prüfen Offen · 2026-11-06',exact:true}).waitFor({state:'visible'});
  const times=[];
  for(let i=0;i<6;i++){
   const title=i%2?'Unterlagen vorbereiten':'Angebot prüfen',body=i%2?'Nutze den neuen Plan.':'Die Rückmeldung ist bis Freitag nötig.';
   const start=Date.now();await p.getByRole('button',{name:title+' Offen · 2026-11-06',exact:true}).click();
   await p.getByText(body,{exact:true}).waitFor({state:'visible'});times.push(Date.now()-start);
  }
  const log=await p.evaluate(()=>JSON.parse(document.getElementById('fixture-log').textContent));
  const paints=await p.evaluate(()=>JSON.parse(document.getElementById('fixture-timing').textContent));
  samples.push({baseline,times,paints,content_requests:log.filter(r=>r.path.endsWith('/content')).length});
 }
 assert(samples[0].content_requests===6,'Baseline does not represent uncached content');
 assert(samples[1].content_requests===2,'Cached revisits must not fetch content');
 const median=v=>[...v].sort((a,b)=>a-b)[Math.floor(v.length/2)];
 assert(median(samples[1].paints.slice(2))<100,'Cached DOM update exceeds100ms: '+JSON.stringify(samples));
 const checkbox=p.getByRole('checkbox',{name:'Erledigt: Angebot prüfen',exact:true});
 await checkbox.click();
 assert(await p.getByRole('button',{name:'Unterlagen vorbereiten Offen · 2026-11-06',exact:true}).isEnabled(),'One pending save blocks unrelated task');
 await p.getByRole('button',{name:'Meinen Tag planen Lumen ordnet offene Aufgaben und schlägt nächste Schritte vor.',exact:true}).click();
 await p.getByRole('heading',{name:'Aufgaben automatisch begleiten',exact:true}).waitFor({state:'visible'});
 await p.locator('input[value="Meinen Tag planen"]').waitFor({state:'visible'});
 assert((await p.getByRole('textbox',{name:'Name der Automation',exact:true}).getAttribute('value'))==='Meinen Tag planen','Requested template lost');
 await p.getByRole('button',{name:'Weiter zur Prüfung',exact:true}).click();
 await p.getByRole('button',{name:'Pausiert speichern',exact:true}).click();
 await p.getByRole('link',{name:'In Code & Automation öffnen',exact:true}).waitFor({state:'visible'});
 const log=await p.evaluate(()=>JSON.parse(document.getElementById('fixture-log').textContent));
 const saved=log.find(r=>r.path==='/api/inbox/task-automations');assert(saved&&saved.body.policy==='read','Template permissions missing');
 assert(JSON.parse(saved.body.plan.nodes[0].config).blocks[0].kind==='inbox_tasks','Source is not live');
 assert(!log.some(r=>r.method==='POST'&&r.path.endsWith('/block-runs')),'Saving ran automation');
 await tab.goto('http://127.0.0.1:18670/tests/inbox-tasks.html?delay=200&fail=1');
 await p.getByRole('button',{name:'Angebot prüfen Offen · 2026-11-06',exact:true}).waitFor({state:'visible'});
 await p.getByRole('checkbox',{name:'Erledigt: Angebot prüfen',exact:true}).click();
 await p.getByRole('alert').waitFor({state:'visible'});
 assert(!(await p.getByRole('checkbox',{name:'Erledigt: Angebot prüfen',exact:true}).evaluate(e=>e.checked)),'Conflict did not restore checkbox');
 return {samples,cached_revisit_median_ms:median(samples[1].paints.slice(2)),baseline_revisit_median_ms:median(samples[0].paints.slice(2)),independent_checkbox:true,conflict_rollback:true,live_template:true};
}
