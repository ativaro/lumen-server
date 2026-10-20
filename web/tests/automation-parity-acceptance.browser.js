async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback fixture required');
  page.setDefaultTimeout(1800);
  await page.setViewportSize({width:1280,height:900});
  const cases = [], errors = [], unexpected = [], writes = [], calls = [];
  page.on('pageerror', e => errors.push(e.message));
  const id = n => '10000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const toolPrompt = 'Prüfe die synthetische Liste. Erhalte Reihenfolge und Wortlaut.';
  const clock = {kind:'weekly',time:'08:30',date:'2026-10-20',days:[0,2],month_day:1,minutes:60};
  const start = {id:'a'.repeat(32),kind:'manual',title:'Mein gespeicherter Start',config:JSON.stringify({kind:'text',text:'Synthetischer Eingang',trigger:{kind:'clock',clock,timezone:'Europe/Zurich'}})};
  const action = {id:'b'.repeat(32),kind:'ai',title:'Bestehende Anweisung',config:'  Original\n\tText bleibt erhalten  '};
  const entry = (key,title,definition) => ({id:id(key),kind:'automation',title,description:'Synthetischer QA-Bestand',definition,project_id:null,favorite:false,archived:false,revision:7,last_task:null});
  const catalogue = {version:3,kinds:{
    ai:{group:'Verarbeiten',title:'KI befragen',description:'Text bewusst verarbeiten.'},
    approval:{group:'Steuern',title:'Auf Bestätigung warten',description:'Erst nach Zustimmung weiter.'},
    delay:{group:'Steuern',title:'Warten',description:'Später fortfahren.'},
    notify:{group:'Handeln',title:'Mich informieren',description:'Ergebnis melden.'},
    save_note:{group:'Handeln',title:'Notiz speichern',description:'Neue Notiz anlegen.'},
  },triggers:{manual:null,clock:{kind:'clock'},file:{kind:'file'},project:{kind:'project'}},
  legacy_version2:{kinds:['manual','ai','approval','notify','save_note']}};
  let entries, triggers, created;
  function reset() {
    entries = {
      [id(1)]:entry(1,'QA Geplanter Ablauf',{flow:JSON.stringify({version:3,nodes:[start,action]}),prompt:'Bestandsmetadatum'}),
      [id(2)]:entry(2,'QA Legacy Version zwei',{flow:JSON.stringify({version:2,nodes:[{...start,config:''},action]}),prompt:'Legacy erhalten'}),
      [id(3)]:entry(3,'QA Legacy Zeitplan',{flow:JSON.stringify({trigger:'interval',minutes:90,watch:'',cron:'0 9 * * *',timezone:'Europe/Zurich',steps:[{title:'Originalschritt',prompt:'Originalauftrag'}],condition:'always',outputs:['notify'],source_ids:[],service_ids:[]}),prompt:'Alter Zeitplan erhalten'}),
      [id(4)]:{...entry(4,'QA Listenwerkzeug',{prompt:toolPrompt}),kind:'tool',revision:4},
    };
    triggers = {}; created = null;
  }
  const trigger = item => triggers[item.id] ||= {entry_id:item.id,owner_id:id(90),entry_revision:item.revision,revision:2,enabled:false,test_run_id:null,next_run:null,observed:null,error:null,updated:'2026-10-20T12:00:00Z',daily_budget:24,max_parallel:1};
  reset();
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) {unexpected.push('external request');await route.abort();return;}
    if (!url.pathname.startsWith('/api/')) {await route.continue();return;}
    const path = url.pathname.slice(4), method = request.method();
    calls.push(method + ' ' + path);
    const body = request.postData() ? request.postDataJSON() : undefined;
    const reply = (json,status=200) => route.fulfill({status,json:structuredClone(json)});
    if (path === '/project-collections' && method === 'GET') return reply({items:[],next_offset:null});
    if (path === '/code-library/capabilities' && method === 'GET') return reply(catalogue);
    if (path === '/code-library/clock-preview' && method === 'POST') return reply({next_runs:['2026-10-21T06:30:00Z']});
    if (['/routines','/services','/devices','/documents'].includes(path) && method === 'GET') return reply([]);
    if (path === '/code-library' && method === 'GET') {
      const kind=url.searchParams.get('kind'), query=(url.searchParams.get('query')||'').toLowerCase();
      return reply({items:Object.values(entries).filter(e=>(!kind||e.kind===kind)&&(!query||e.title.toLowerCase().includes(query))),next:null});
    }
    if (path === '/code-library' && method === 'POST') {
      const plan=JSON.parse(body.definition.flow);
      if (body.kind!=='automation'||plan.version!==3||plan.nodes.length<2) return reply({detail:'Invalid synthetic draft'},422);
      created={...entry(10,body.title,body.definition),...body,revision:1};entries[created.id]=created;
      writes.push({method,path,body:structuredClone(body)});return reply(created);
    }
    const match=path.match(/^\/code-library\/([^/]+)(.*)$/), item=match&&entries[match[1]], suffix=match?.[2];
    if (item && !suffix && method==='GET') return reply(item);
    if (item && !suffix && method==='PUT') {
      if (body.revision!==item.revision) return reply({detail:'Eintrag inzwischen geändert. Bitte neu laden.'},409);
      Object.assign(item,body,{revision:item.revision+1});
      const t=trigger(item);t.enabled=false;t.entry_revision=item.revision;t.revision++;
      writes.push({method,path,body:structuredClone(body)});return reply(item);
    }
    if (item && suffix==='/block-runs' && method==='GET') return reply([]);
    if (item && suffix==='/block-trigger' && method==='GET') return reply(trigger(item));
    if (item && suffix==='/block-trigger' && method==='PATCH' && body.enabled===false && body.pause_runs===true) {
      const t=trigger(item);
      if (body.revision!==item.revision||body.trigger_revision!==t.revision) return reply({detail:'Synthetic trigger revision conflict'},409);
      t.enabled=false;t.revision++;return reply(t);
    }
    unexpected.push(method+' '+path);return reply({detail:'Unmodelled QA request'},501);
  });
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const dialog=()=>page.getByRole('dialog').filter({visible:true});
  const confirm=()=>dialog().getByRole('button',{name:'Übernehmen',exact:true}).click();
  await page.goto(origin+'/tests/automation-parity-acceptance.html');
  async function fresh() {
    reset();await page.evaluate(()=>window.automationParityFixture.reset());
    await page.getByRole('navigation',{name:'Sammlungsbereiche'}).waitFor({timeout:10000});
    await page.getByRole('navigation',{name:'Sammlungsbereiche'}).getByRole('button',{name:'Automationen',exact:true}).click();
    await page.getByRole('button',{name:'Öffnen: QA Geplanter Ablauf',exact:true}).waitFor();
  }
  async function create() {
    await fresh();await page.getByRole('button',{name:'Automation erstellen',exact:true}).click();
    await page.getByRole('heading',{name:'Automation',exact:true}).waitFor();
  }
  async function openExisting(title) {
    await fresh();await page.getByRole('button',{name:'Öffnen: '+title,exact:true}).click();
    await page.getByRole('button',{name:'Zur Sammlung',exact:true}).waitFor();
  }
  async function openStart() {await page.getByRole('button',{name:'Auf Knopfdruck',exact:true}).click();await dialog().waitFor();}
  async function saveBlocks() {
    await page.getByRole('button',{name:'Änderungen prüfen',exact:true}).click();
    const response=page.waitForResponse(r=>r.request().method()==='PUT'&&/^\/api\/code-library\/[^/]+$/.test(new URL(r.url()).pathname));
    await dialog().getByRole('button',{name:'Speichern',exact:true}).click();
    await response;
  }
  async function run(name,fn) {
    try {await fn();cases.push({name,passed:true});}
    catch(e) {cases.push({name,passed:false,error:String(e.message).split('\n')[0]});}
    await page.screenshot({path:'output/playwright/automation-acceptance-'+cases.length+'.png'});
  }

  await run('creation exposes manual, clock, file and project starts together',async()=>{
    await create();await openStart();
    const options=await dialog().getByRole('combobox',{name:/^(Auslöser|Start)$/}).locator('option').evaluateAll(rows=>rows.filter(r=>!r.disabled).map(r=>r.value));
    check(['manual','clock','file','project'].every(v=>options.includes(v)),'All four supported starts must be discoverable before choosing a source');
  });
  await run('start editing does not require a manual-start name',async()=>{
    await create();await openStart();
    check(await dialog().locator('input[required]:visible').count()===0,'No required name before selecting a start');
    check(await dialog().getByRole('textbox',{name:'Name',exact:true}).count()===0,'Generic manual name is not the first creation task');
  });
  await run('new actions are grouped, searchable and selected explicitly',async()=>{
    await create();await page.getByRole('button',{name:'Aktion ergänzen',exact:true}).click();
    const search=dialog().getByRole('searchbox',{name:'Aktion oder Werkzeug suchen',exact:true});await search.waitFor();
    for(const group of ['Verarbeiten','Steuern','Handeln'])check(await dialog().getByRole('heading',{name:group,exact:true}).count()===1,'Action group '+group);
    await search.fill('Notiz');
    check(await dialog().getByRole('button',{name:/^KI befragen/}).count()===0,'Search excludes a known unrelated action');
    await dialog().getByRole('button',{name:/^Notiz speichern/}).click();
    await dialog().getByRole('textbox',{name:'Titel der neuen Notiz',exact:true}).waitFor();
    check(!writes.length,'Choosing an action does not save or execute');
  });
  await run('explicit tool copy preserves its instruction and saves without activation',async()=>{
    await create();await page.getByRole('button',{name:'Aktion ergänzen',exact:true}).click();
    await dialog().getByRole('searchbox',{name:'Aktion oder Werkzeug suchen',exact:true}).fill('Listenwerkzeug');
    await dialog().getByRole('button',{name:/^QA Listenwerkzeug/}).click();
    check(await dialog().getByRole('textbox',{name:'Auftrag',exact:true}).inputValue()===toolPrompt,'Copied instruction is exact');
    check(!writes.length,'Copying a tool is not execution or persistence');await confirm();
    await page.getByRole('button',{name:'Weiter zur Prüfung',exact:true}).click();
    await page.getByRole('button',{name:'Entwurf anlegen',exact:true}).click();
    await page.getByRole('heading',{name:'Lumen Automation',exact:true}).waitFor();
    const plan=JSON.parse(created.definition.flow), copied=plan.nodes.find(n=>n.kind==='ai');
    check(copied.config===toolPrompt&&copied.title.includes('Version 4'),'Stored copy retains instruction and provenance label');
    check(entries[id(4)].definition.prompt===toolPrompt&&trigger(created).enabled===false,'Original tool unchanged; draft stays paused');
    check(writes.filter(w=>w.method==='POST').length===1,'Exactly one draft creation');
  });
  await run('existing v3 saves and reopens with revision, trigger and node IDs intact',async()=>{
    await openExisting('QA Geplanter Ablauf');const original=entries[id(1)].definition.flow;
    await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();
    await page.getByRole('textbox',{name:'Name des Ablaufs',exact:true}).fill('QA Geplanter Ablauf geändert');await saveBlocks();
    await page.getByRole('button',{name:'Bearbeiten',exact:true}).waitFor();
    check(entries[id(1)].revision===8&&entries[id(1)].definition.flow===original,'Revision advances once; unchanged nodes and trigger stay byte-exact');
    check(entries[id(1)].definition.prompt==='Bestandsmetadatum'&&trigger(entries[id(1)]).enabled===false,'Other metadata retained; mock stays paused');
    await page.getByRole('button',{name:'Zur Sammlung',exact:true}).click();
    await page.getByRole('button',{name:'Öffnen: QA Geplanter Ablauf geändert',exact:true}).click();
    await page.getByText('QA Geplanter Ablauf geändert',{exact:true}).waitFor();
    check(writes.at(-1).body.revision===7,'Save uses the read revision');
  });
  await run('revision conflict retains the unsaved draft and does not overwrite',async()=>{
    await openExisting('QA Geplanter Ablauf');await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();
    const name=page.getByRole('textbox',{name:'Name des Ablaufs',exact:true});await name.fill('QA Nicht überschreiben');entries[id(1)].revision=9;
    await saveBlocks();await page.getByRole('alert').filter({hasText:'Eintrag inzwischen geändert.'}).first().waitFor();
    check(await name.inputValue()==='QA Nicht überschreiben'&&entries[id(1)].title==='QA Geplanter Ablauf','Conflict preserves draft and server title');
  });
  await run('legacy v2 normal entry save preserves version, IDs and exact config',async()=>{
    await openExisting('QA Legacy Version zwei');const original=entries[id(2)].definition.flow;
    await page.getByRole('textbox',{name:'Name des Ablaufs',exact:true}).fill('QA Legacy zwei geändert');await saveBlocks();
    await page.getByRole('textbox',{name:'Name des Ablaufs',exact:true}).waitFor();
    check(entries[id(2)].revision===8&&entries[id(2)].definition.flow===original,'No implicit v2 upgrade or config rewrite');
  });
  await run('legacy interval entry saves without replacing its schedule',async()=>{
    await openExisting('QA Legacy Zeitplan');const original=entries[id(3)].definition.flow;
    await page.getByRole('textbox',{name:'Name',exact:true}).fill('QA Alter Zeitplan geändert');
    const response=page.waitForResponse(r=>r.request().method()==='PUT'&&new URL(r.url()).pathname==='/api/code-library/'+id(3));
    await page.getByRole('button',{name:'Speichern',exact:true}).click();await response;
    await page.getByRole('status').filter({hasText:'Gespeichert.'}).waitFor();
    check(entries[id(3)].revision===8&&entries[id(3)].definition.flow===original,'Legacy interval/steps/outputs remain exact');
  });
  return {passed:cases.every(c=>c.passed)&&unexpected.length===0&&errors.length===0,cases,unexpected,errors,calls,
    syntheticApi:true,mockPausedOnly:true,actualBackend:false,actualScheduler:false,realAccounts:false};
}
