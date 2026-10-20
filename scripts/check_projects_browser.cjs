// Synthetic project fixtures; persistence/permissions/queue atomicity are covered by test_projects.py.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI,
  origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || ""))
  throw Error("CLI and loopback fixture required");
const code = String.raw`async page => {
const assert=(ok,message)=>{if(!ok)throw Error(message)};
page.setDefaultTimeout(10000);
await page.unroute('**/api/**');
page.on('dialog',async dialog=>dialog.accept());
const space='project-a', now=new Date().toISOString();
const blank={notes:'',goal:'',attachments:[],depends:[],done:false,archived:false,revision:1,state:'open'};
const project={...blank,id:space,kind:'project',parent_id:null,title:'Lumen Zuhause',notes:'Ein ruhiger Arbeitsplatz. Alles, was wir brauchen, an einem Ort.'};
let items=[],runs=[],failSave=false,reader=false;
await page.route('**/api/**',async route=>{
 const req=route.request(),url=new URL(req.url()),p=url.pathname,method=req.method();let data=[];
 if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@example.test',csrf:'fixture',admin:true},can_create:true};
 if(p==='/api/project-collections')data={items:[{...project,role:reader?'reader':'manager'}],next_offset:null};
 if(p==='/api/project-collections/'+space)data={project:{...project,role:reader?'reader':'manager'},links:[],next_offset:null};
 if(p==='/api/conversations')data={items:[],next:null};
 if(p==='/api/provider')data={configured:false};
 if(p==='/api/security')data={totp:false};
 if(p==='/api/health')data={worker:true};
 if(p==='/api/tasks')data=runs;
 if(p==='/api/projects/'+space)data={project,items:items.map(i=>({...i,state:i.done?'completed':runs.find(r=>r.item_id===i.id)?.state||'open'})),notes:[],files:[],tasks:runs};
 if(p==='/api/projects/'+space+'/items'&&method==='POST'){data={...blank,...req.postDataJSON()};items.push(data);}
 const match=p.match(/\/projects\/[^/]+\/items\/([^/]+)(.*)$/);
 if(match){const id=match[1],suffix=match[2],target=id===space?project:items.find(i=>i.id===id);
  if(method==='PUT'&&suffix===''){
   const b=req.postDataJSON();if(failSave){failSave=false;return route.fulfill({status:503,json:{detail:'Synthetic save failure'}})}
   if(b.revision!==target.revision)return route.fulfill({status:409,json:{detail:'Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.'}});
   const automation=target.automation;Object.assign(target,b,{revision:target.revision+1,automation});if(target.automation?.enabled)target.automation={...target.automation,enabled:false,revision:target.automation.revision+1};data=target;
  }
  if(suffix==='/archive'){Object.assign(target,req.postDataJSON(),{revision:target.revision+1});data=target;}
  if(suffix==='/automation'&&method==='PUT'){const b=req.postDataJSON();if(b.revision!==target.revision||b.routine_revision!==(target.automation?.revision||0))return route.fulfill({status:409,json:{detail:'Zeitplan inzwischen geändert. Bitte neu laden.'}});target.automation={enabled:b.enabled,revision:(target.automation?.revision||0)+1,next_run:new Date(Date.now()+3600000).toISOString(),user_id:'fixture',project_error:''};data=target.automation;}
  if(suffix==='/runs'&&method==='POST'){const b=req.postDataJSON();data={id:b.request_id,item_id:id,title:target.title,prompt:target.goal,revision:1,state:'queued',created:now,result:null,error:null,snapshot:[{id:project.id,title:project.title,revision:project.revision},{id:target.parent_id,title:'Arbeitsplatz gestalten',revision:1},{id,title:target.title,revision:target.revision}]};runs.unshift(data);}
  if(suffix==='/runs'&&method==='GET')data=runs.filter(r=>r.item_id===id);
 }
 if(p.match(/\/tasks\/[^/]+\/cancel/)){data=runs.find(r=>p.includes(r.id));data.state='cancelled';}
 if(p==='/api/documents')data=[{id:'source-note',title:'Anforderungen',revision:1}];
 if(p==='/api/context/sources')data={items:[{id:'source-note',kind:'note',title:'Anforderungen',revision:1,supported:true,reason:''}],next_offset:null};
 if(p==='/api/files')data=[];
 if(p==='/api/context/preview')data={id:'source-note',kind:'note',title:'Anforderungen',revision:1,mode:'reference',text:'Ruhig, einfach und konsistent.'};
 return route.fulfill({json:data});
});
await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
await page.goto('ORIGIN');
await page.getByRole('button',{name:/Projekte/}).first().click();
await page.getByRole('heading',{name:'Lumen Projekte',exact:true,level:1}).waitFor();
await page.getByRole('navigation',{name:'Projekt auswählen',exact:true}).getByRole('button',{name:project.title,exact:true}).click();
await page.getByRole('button',{name:'Planung und Projektmaterial',exact:true}).click();
const detail=page.getByRole('region',{name:'Projektdetails'});
const closeDetails=async()=>{await page.getByRole('button',{name:'Schließen',exact:true}).click();await page.locator('dialog.lp-editor[open]').waitFor({state:'hidden'});};
await page.getByRole('heading',{name:project.title,exact:true,level:1}).waitFor();
await page.getByRole('button',{name:'Neues Vorhaben',exact:true}).click();
let dialog=page.getByRole('dialog');
await dialog.getByRole('textbox',{name:'Titel',exact:true}).fill('Arbeitsplatz gestalten');
await dialog.getByRole('button',{name:'Anlegen',exact:true}).click();
await detail.getByRole('heading',{name:'Arbeitsplatz gestalten',exact:true}).waitFor();
await detail.getByRole('textbox',{name:'Gedanken & Notizen'}).fill('Weniger Ablenkung. Klare Typografie und gemeinsame Materialien.');
failSave=true;
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByRole('alert').filter({hasText:'Synthetic save failure'}).waitFor();
assert((await detail.getByRole('textbox',{name:'Gedanken & Notizen'}).inputValue()).includes('Weniger'),'Failed save lost draft');
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByText('Gespeichert',{exact:true}).waitFor();
await closeDetails();
await page.getByRole('button',{name:'Material ansehen und bearbeiten',exact:true}).click();
await detail.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
dialog=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:'Kontext für Lumen',exact:true})});
await dialog.getByLabel('Notiz, Dokument oder Gesprächsbeitrag').selectOption('note:source-note');
await dialog.getByRole('button',{name:'Diesen Kontext hinzufügen',exact:true}).click();
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByText('Gespeichert',{exact:true}).waitFor();
await closeDetails();
await page.getByRole('button',{name:'Neue Aufgabe',exact:true}).last().click();
dialog=page.getByRole('dialog').filter({has:page.getByRole('heading',{name:'Neue Aufgabe',exact:true})});
await dialog.getByRole('textbox',{name:'Titel',exact:true}).fill('Anforderungen sammeln');
await dialog.getByRole('button',{name:'Anlegen',exact:true}).click();
await detail.getByRole('button',{name:'Als erledigt markieren',exact:true}).click();
await detail.getByRole('button',{name:'Wieder öffnen',exact:true}).waitFor();
await closeDetails();
await page.getByRole('button',{name:'Neue Aufgabe',exact:true}).last().click();
await dialog.getByRole('textbox',{name:'Titel',exact:true}).fill('Einrichtung vergleichen');
await dialog.getByLabel('Aufgabentyp').selectOption('analysis');
await dialog.getByRole('button',{name:'Anlegen',exact:true}).click();
await detail.getByRole('textbox',{name:'Gewünschtes Ergebnis',exact:true}).fill('Vergleiche die Anforderungen und schlage drei konkrete Verbesserungen vor.');
await detail.getByRole('checkbox',{name:/Anforderungen sammeln/}).check();
assert(await page.locator('dialog.lp-editor[open]').evaluate(el=>el.matches(':modal')),'Editor must keep background navigation inert');
await page.getByRole('button',{name:'Schließen',exact:true}).click();
await page.getByRole('alert').filter({hasText:'Ungespeicherte Änderungen verwerfen?'}).getByRole('button',{name:'Weiter bearbeiten',exact:true}).click();
await detail.getByRole('heading',{name:'Einrichtung vergleichen',exact:true}).waitFor();
assert((await detail.getByRole('textbox',{name:'Gewünschtes Ergebnis',exact:true}).inputValue()).includes('Vergleiche die Anforderungen'),'Declining close lost draft');
assert(await detail.getByRole('button',{name:'Jetzt ausführen',exact:true}).isDisabled(),'Unsaved goal could run');
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByRole('button',{name:'Jetzt ausführen',exact:true}).click();
await detail.getByRole('status').filter({hasText:/^Wartet$/}).waitFor();
assert(runs.length===1,'Start duplicated task');
runs[0].state='completed';runs[0].result='## Vorschlag\n\n1. Einheitliche Abstände\n2. Weniger Ablenkung\n3. Material direkt beim Vorhaben';
await detail.getByRole('heading',{name:'Vorschlag',exact:true}).waitFor();
await detail.getByRole('button',{name:'Material bearbeiten',exact:true}).click();
await detail.getByRole('heading',{name:'Aus Projekt und Vorhaben',exact:true}).waitFor();
await detail.getByText('Anforderungen',{exact:true}).waitFor();
await detail.getByRole('button',{name:'Aufgabe bearbeiten',exact:true}).click();
for(const width of [320,768,1024,1440]){
 await page.setViewportSize({width,height:1100});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Horizontal overflow '+width);
 await page.screenshot({path:'output/playwright/projects-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('heading',{name:project.title,level:1,exact:true}).waitFor();
await page.getByRole('region',{name:'Project details',exact:true}).getByRole('button',{name:'Edit task',exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
// A newer server revision cannot overwrite the open editor.
await detail.getByRole('textbox',{name:'Gewünschtes Ergebnis',exact:true}).fill('Mein lokaler Entwurf');
items[items.length-1].revision++;
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByRole('alert').filter({hasText:'Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.'}).waitFor();
assert(await detail.getByRole('textbox',{name:'Gewünschtes Ergebnis',exact:true}).inputValue()==='Mein lokaler Entwurf','Conflict discarded draft');
await page.getByRole('button',{name:'Schließen',exact:true}).click();
await page.getByRole('button',{name:'Änderungen verwerfen',exact:true}).click();
await page.locator('.lp-task-row').filter({hasText:'Einrichtung vergleichen'}).click();
await detail.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
await page.getByRole('dialog',{name:'Lumen Projekte · Papierkorb',exact:true}).getByRole('button',{name:'In den Papierkorb',exact:true}).click();
await detail.getByRole('button',{name:'Wiederherstellen',exact:true}).waitFor();
assert(await detail.getByRole('button',{name:'Jetzt ausführen',exact:true}).isDisabled(),'Archived task could run');
await detail.getByRole('button',{name:'Wiederherstellen',exact:true}).click();
await page.getByRole('dialog',{name:'Lumen Projekte · Wiederherstellen',exact:true}).getByRole('button',{name:'Wiederherstellen',exact:true}).click();
await detail.getByRole('button',{name:'In den Papierkorb',exact:true}).waitFor();
await closeDetails();
await page.getByRole('searchbox',{name:'Projekte und Aufgaben suchen',exact:true}).fill('kein-treffer');
await page.getByText('Noch keine passenden Aufgaben.',{exact:true}).waitFor();
await page.getByRole('searchbox',{name:'Projekte und Aufgaben suchen',exact:true}).fill('');
// Automation has its own real controls, not a handoff to the Routines page.
await page.getByRole('button',{name:'Neue Aufgabe',exact:true}).last().click();
await dialog.getByRole('textbox',{name:'Titel',exact:true}).fill('Wöchentliche Übersicht');
await dialog.getByLabel('Aufgabentyp').selectOption('automation');
await dialog.getByRole('button',{name:'Anlegen',exact:true}).click();
await detail.getByRole('textbox',{name:'Gewünschtes Ergebnis',exact:true}).fill('Fasse den Projektstand zusammen.');
await detail.getByRole('combobox',{name:'Ausführen als',exact:true}).selectOption('research');
await detail.getByRole('combobox',{name:'Wiederholung',exact:true}).selectOption('10080');
const automatic=detail.getByRole('checkbox',{name:'Automatisch ausführen',exact:true});
assert(await automatic.isDisabled(),'Unsaved automation could activate');
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await automatic.click();
await detail.getByText(/^Nächster Lauf:/).waitFor();
assert(items.at(-1).operation==='research'&&items.at(-1).interval_minutes===10080,'Automation configuration lost');
await automatic.click();
await detail.getByRole('region',{name:'Automation',exact:true}).getByText('Pausiert',{exact:true}).waitFor();
await automatic.click();
await detail.getByText(/^Nächster Lauf:/).waitFor();
await detail.getByRole('combobox',{name:'Wiederholung',exact:true}).selectOption('60');
await detail.getByRole('button',{name:'Speichern',exact:true}).click();
await detail.getByRole('region',{name:'Automation',exact:true}).getByText('Pausiert',{exact:true}).waitFor();
assert(!await automatic.isChecked(),'Edit did not pause the automation');
for(const width of [320,768,1440]){
 await page.setViewportSize({width,height:1100});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Automation overflow '+width);
 await page.screenshot({path:'output/playwright/project-automation-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('checkbox',{name:'Run automatically',exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
// Reload preserves server data; readers receive disabled editing controls.
reader=true;
await page.evaluate(id=>history.replaceState(null,'','/?app=projects&project='+encodeURIComponent(id)),space);
await page.reload();
await page.getByRole('heading',{name:'Lumen Projekte',exact:true,level:1}).waitFor();
await page.getByRole('button',{name:'Planung und Projektmaterial',exact:true}).click();
await page.getByRole('button',{name:'Projekt bearbeiten',exact:true}).click();
await detail.getByRole('heading',{name:project.title,exact:true}).waitFor();
assert(await detail.getByRole('textbox',{name:'Gedanken & Notizen',exact:true}).isDisabled(),'Reader could edit');
await closeDetails();
assert(await page.getByRole('button',{name:'Neues Vorhaben',exact:true}).isDisabled(),'Reader could create');
await page.getByRole('combobox',{name:'Vorhaben',exact:true}).selectOption(items.find(i=>i.title==='Arbeitsplatz gestalten').id);
await page.locator('.lp-task-row').filter({hasText:'Einrichtung vergleichen'}).click();
await detail.getByRole('button',{name:'Ergebnisse',exact:true}).click();
await detail.getByRole('heading',{name:'Vorschlag',exact:true}).waitFor();
return 'PASS: automation creation/type/interval/enable/pause/edit/DE-EN/responsive, create initiative/manual/analysis, save failure preservation, inherited material, completion, dependency, dirty navigation, run/history, revision conflict, archive/restore, search, read-only reload, DE/EN, 320/768/1024/1440.';
}`.replaceAll("ORIGIN", origin);
const result = execFileSync("/bin/bash", [cli, "--session", "lumen-projects-impl", "run-code", code], {
  encoding: "utf8",
});
require("node:fs").writeFileSync(".runtime/projects-browser.log", result);
if (result.includes("### Error") || !/### Result\s+"PASS:/.test(result)) throw Error(result);
console.log(result.split("\n").find((line) => line.startsWith('"PASS:')));
