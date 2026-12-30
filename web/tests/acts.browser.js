// `screenshot(name)` is optional.
async (page, screenshot) => {
  // Heute → Lumen bleibt dran: the levels per area and the one switch of acting on its own. Turning it on asks once;
  // turning it off does not. The requests carry the revision and only the switch.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],puts=[];
  // The server says what each tool is called with the step (`label`, `tool_contract.json`).
  const toolSaid=rows=>rows.map(row=>row.step&&row.step.kind==='tool'?{...row,label:({lumen_household_save:'Eintrag in Geräte & Verträge speichern',lumen_drive_update:'Neue Fassung speichern',lumen_bookmarks_save:'Lesezeichen speichern',lumen_drive_copy:'Drive-Datei kopieren',lumen_drive_create_folder:'Drive-Ordner anlegen',lumen_inbox_draft_edit:'Mail-Entwurf ändern',lumen_drive_edit:'Datei oder Ordner ändern',lumen_drive_pdf_export:'PDF aus Drive-Dateien erstellen',lumen_house_call:'Im Haus schalten',lumen_inbox_change:'Mail im Postfach ändern',lumen_inbox_contact_archive:'Kontakt-Papierkorb ändern',lumen_inbox_contact_save:'Kontakt speichern',lumen_inbox_organize:'Mail in der Inbox sortieren',lumen_inbox_task_create:'Aufgabe speichern',lumen_media_transcribe:'Aufnahme transkribieren',lumen_notes_create:'Notiz anlegen',lumen_notification_remind:'Erinnerung anlegen',lumen_project_create:'Projekt anlegen',lumen_project_link:'In ein Projekt legen',lumen_project_task_archive:'Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen',lumen_project_task_update:'Aufgabe im Projekt ändern',lumen_project_update:'Projekt ändern',lumen_trash:'In den Papierkorb legen oder zurückholen'})[row.step.tool]}:row);
  const levels={levels:['mail','calendar','tasks','notes','files','household'].map(area=>({area,level:'confirm',highest:area==='calendar'||area==='household'?'confirm':'unasked'})),
    house_service:null,houses:[{id:'h1',title:'Home Assistant'}],autonomous:false,revision:3};
  const step=(id,area,title,body)=>({id,area,title,state:'proposed',asked:true,error:'',created:'2026-12-09T10:00:00Z',why:['Mail von 11:31'],step:body});
  // A long note: all of it is there to read, in a box that scrolls.
  const long=Array.from({length:60},(_,i)=>'Zeile '+(i+1)+' der Notiz').join('\n'),mail={m1:'Rechnung 7 (rechnung@example.test)',p1:'Haus'};
  // A step of a kind Lumen no longer makes (it only waits for its expiry) stands on the page as what it stored, and breaks nothing.
  const gone=Object.entries({a1:{kind:'note',title:'Protokoll',body:'x'},a2:{kind:'mail_change',message_id:'m1',revision:2,action:'move'},a3:{kind:'household',tool:'HassTurnOn',arguments:{name:'Flur'}}});
  const steps=[...gone.map(([id,body],i)=>({...step(id,i===2?'tasks':'mail','Alter Vorschlag '+(i+1),body),can_decide:false})),
    // Every held change: her call as it was made, and a way back where the tool says so (the server says it with can_undo).
    step('a8','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_bookmarks_save',arguments:{tiles:[{url:'https://abnahme.example',name:'Abnahme'}]}}),
    {...step('a9','files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_create_folder',arguments:{name:'Ablage'}}),state:'done',can_undo:false},
    // A long note: all of it is there to read, in a box that scrolls.
    step('a7','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_task_update',arguments:{project_id:'p1',item_id:'t1',revision:2,notes:long},back:'project_task'})].map(row=>({...row,names:mail}));
  // A rename: before her yes the file still has its old name, after it only the new one is there to read (id and name are not both "new").
  const rename={kind:'tool',tool:'lumen_drive_edit',arguments:{id:'f1',revision:2,action:'rename',name:'Angebot neu.txt'}};
  steps.push({...step('a11','files','Änderung von Lumen',rename),names:{f1:'Angebot.txt'}},
    {...step('a12','files','Änderung von Lumen',rename),state:'done',can_undo:false,names:{f1:'Angebot neu.txt'}});
  // A value without any break and a value of many lines: the card scrolls the second and wraps the first, never wider than the window.
  const longUrl='https://abnahme.example/'+'abschnitt-'.repeat(60)+'ende',longText=Array.from({length:120},(_,i)=>'Absatz '+(i+1)+' mit etwas Text, der eine Zeile füllt.').join('\n');
  steps.push({...step('a13','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_create',arguments:{title:longUrl,notes:longText}}),names:{}});
  // Ids inside a call stand as the names the server gave: the contact, and the files of an export (F4).
  steps.push({...step('a14','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_contact_archive',arguments:{contact_id:'k1',revision:2,trash:true}}),names:{k1:'Mara Beispiel'}},
    {...step('a15','files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_pdf_export',arguments:{plan:{name:'Zusammen.pdf',sources:[{id:'f2',revision:3}],pages:[{source:0,page:1}]}}}),names:{f2:'Rechnung.pdf'}},
    {...step('a16','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_contact_save',arguments:{contact:{id:'k1',revision:2,name:'Mara Neu',email:'mara@example.test'}}}),names:{k1:'Mara Beispiel'}},
    {...step('a17','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_contact_save',arguments:{contact:{id:'k2',revision:0,name:'Mara Beispiel',email:'mara@example.test'}}}),names:{k2:'Mara Beispiel'}},
    // A new contact: the id is one the run made up, so nothing names it yet and nothing of it is for her to read (G1).
    {...step('a17b','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_contact_save',arguments:{contact:{id:'7c1f0a52-3d4e-4b8a-9c21-5e6f7a8b9c0d',revision:0,name:'Neu Beispiel',email:'neu@example.test'}}}),names:{}});
  // Every tool waits the same way: her call, named by the tool as the person reads it.
  steps.push({...step('a20','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_change',arguments:{message_id:'m1',revision:2,action:'star'},back:'mail_change'}),names:mail},
    {...step('a21','notes','Änderung von Lumen',{kind:'tool',tool:'lumen_notes_create',arguments:{title:'Zähler',body:'Stand 1',collection:'Haus'},back:'note'}),names:{}},
    {...step('a22','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_update',arguments:{project_id:'p1',revision:3,title:'Haus und Hof'},back:'project_update'}),names:mail},
    {...step('a23','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_organize',arguments:{message_id:'m1',changes:{revision:2,labels:['Haus']}},back:'mail_sort'}),names:mail},
    // Things of several kinds in one call, each by its name.
    {...step('a41','files','Änderung von Lumen',{kind:'tool',tool:'lumen_trash',arguments:{action:'trash',items:[{kind:'note',id:'n1',revision:4},{kind:'file',id:'f2',revision:3},{kind:'mail_draft',id:'d1',revision:1},{kind:'automation',id:'c1',revision:2}]},back:'bin'}),names:{n1:'Einkauf',f2:'Rechnung.pdf',d1:'Angebot',c1:'Rechnungen ablegen'}},
    // A folder goes under the same tool as a file: the card says what it is, and no number.
    {...step('a42','files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_edit',arguments:{kind:'folder',id:'o1',revision:2,action:'move',folder_id:'o2'}}),names:{o1:'Steuern 2026',o2:'Finanzen'}},
    // The house: one tool of its service with its arguments, named as the person reads it, and said to have no way back.
    {...step('a40','household','Änderung von Lumen',{kind:'tool',tool:'lumen_house_call',arguments:{tool:'HassTurnOn',arguments:{name:'Flur'}},back:false}),names:{}});
  // A move without a folder, or with an empty one, goes to the top and the card says so; a rename names no folder.
  // A new task made with every field filled shows no id of its own.
  const top=(id,name,args)=>({...step(id,'files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_edit',arguments:args}),names:{[args.id]:name}});
  steps.push(top('a43','Rechnungen 2025',{kind:'folder',id:'o3',revision:2,action:'move'}),top('a44','Vertrag.pdf',{id:'f3',revision:2,action:'move',folder_id:null}),
    top('a45','Alt.txt',{id:'f4',revision:2,action:'rename',name:'Neu.txt',folder_id:null}),
    {...step('a46','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_task_create',arguments:{id:null,revision:null,title:'Reifen wechseln',done:false},back:'task'}),names:{}});
  // A held change whose tool brings its way back says so before her yes, and the one it took has the button.
  steps.push({...step('a18','files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_copy',arguments:{id:'f1',revision:2,name:'Kopie.txt'},back:'file'}),names:{f1:'Angebot.txt'}},
    {...step('a19','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_task_archive',arguments:{project_id:'p1',item_id:'t1',revision:2,archived:true},back:'project_task'}),state:'done',can_undo:true,names:{p1:'Haus'}});
  // A new version of a file: the card names the file and what is different, not the sum that binds her yes to the bytes.
  steps.push({...step('a47','files','Änderung von Lumen',{kind:'tool',tool:'lumen_drive_update',arguments:{id:'f5',path:'tabelle.csv',sha256:'0'.repeat(64),changes:'Mai steht auf 15 statt 12.',revision:2},back:'version'}),names:{f5:'tabelle.csv'}});
  // The card of a transcription names the recording as the server does for any file (`names`), not by its id.
  steps.push({...step('a27','files','Änderung von Lumen',{kind:'tool',tool:'lumen_media_transcribe',arguments:{file_id:'r1',language:'auto'},back:false}),names:{r1:'Besprechung.wav'}});
  // A step that failed, was declined or ended unclear has nothing to take back: its card says no word of a way back.
  steps.push({...step('a24','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_link',arguments:{project_id:'p1',revision:3,resource_kind:'mail',resource_id:'m1'},back:'project_link'}),state:'failed',error:'Projekt inzwischen geändert. Bitte neu laden.',names:mail},
    {...step('a25','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_task_create',arguments:{title:'Rechnung zahlen'},back:'task'}),state:'declined',names:{}},
    {...step('a26','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_notification_remind',arguments:{title:'Zähler ablesen',due:'2026-12-20T08:00:00Z'},back:'reminder'}),state:'uncertain',names:{}});
  // A change of a task: the card names the task by its title, then what the call sets; no number of anything.
  steps.push({...step('a28','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_task_create',arguments:{id:'t9',revision:3,done:true,due:null,title:'Miete zahlen'},back:'task'}),names:{t9:'Rechnung zahlen'}});
  // An entry of Geräte & Verträge: a new one says what it is, a changed one which entry and what changes.
  steps.push({...step('a60','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_household_save',arguments:{entry:{kind:'device',title:'Waschmaschine',provider:'Miele',starts:'2026-12-26',due:'2028-12-26',file_ids:['h9']}},back:'household_change'}),names:{h9:'Rechnung Waschmaschine.pdf'}},
    {...step('a61','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_household_save',arguments:{entry:{id:'e1',revision:2,due:'2027-11-30',notes:''}},back:'household_change'}),names:{e1:'Haftpflicht'}});
  // One that ran out before she said anything: the server says so, and there is nothing left to decide.
  steps.push({...step('a50','tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_project_task_create',arguments:{title:'Zu spät'},back:'project_task'}),can_decide:false,expired:true,names:{}},
    {...step('a51','tasks','Alter Vorschlag 4',{kind:'note',title:'Protokoll',body:'x'}),can_decide:false,expired:true});
  // A change of a mail draft: the card names the draft and what changes; files stand by their names, a cleared field says so.
  steps.push({...step('a29','mail','Änderung von Lumen',{kind:'tool',tool:'lumen_inbox_draft_edit',arguments:{id:'d7',revision:2,recipients:['anna@example.test'],cc:['tom@example.test'],bcc:[],subject:'Angebot',body:'Hallo Anna,\nkurz gesagt: passt.',
    attachments:[{kind:'file',id:'f7'},{kind:'mail',message_id:'m1',part:0},{kind:'chat',chat:'c1',number:4}],remove_attachments:['x1']},back:'draft_change'}),names:{d7:'Angebot Anna',f7:'Preise.pdf',m1:'Rechnung 7 (rechnung@example.test)','m1:0':'Angebot.docx',c1:'Anna','c1:4':'Foto.jpg',x1:'Alt.txt'}});
  const notices=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/acts/levels'&&method==='GET')return send(levels);
    if(path==='/api/acts/levels'&&method==='PUT'){const body=request.postDataJSON();puts.push(body);
      if('autonomous' in body)levels.autonomous=body.autonomous;levels.revision++;return send(levels);}
    if(path==='/api/notifications/feed')return send({items:notices,next:null});
    if(path==='/api/notifications/count')return send({unread:0});
    if(path==='/api/vault/assistant/requests'||path==='/api/vault/assistant/catalogue')return send([]);
    if(path==='/api/acts')return send(toolSaid(steps));
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/notifications/preferences')return send({revision:1,proactive_push:false});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/routines','/api/notifications'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  await page.getByRole('button',{name:'Lumen bleibt dran'}).click();
  const main=page.locator('#main-content');
  await main.getByRole('heading',{name:'Von sich aus handeln'}).waitFor();
  if(screenshot){
    await main.getByRole('heading',{name:'Von sich aus handeln'}).scrollIntoViewIfNeeded();await screenshot('heute-stufen-1440');
    await page.setViewportSize({width:375,height:900});await main.getByRole('heading',{name:'Von sich aus handeln'}).scrollIntoViewIfNeeded();await screenshot('heute-stufen-375');
    await main.getByRole('group',{name:'Haus',exact:true}).scrollIntoViewIfNeeded();await screenshot('heute-haus-375');
    await page.setViewportSize({width:1440,height:1000});await main.getByRole('group',{name:'Haus',exact:true}).scrollIntoViewIfNeeded();await screenshot('heute-haus-1440');
    const houseCard=main.locator('article',{has:page.getByRole('heading',{name:'Im Haus schalten',exact:true})});
    await houseCard.scrollIntoViewIfNeeded();await screenshot('heute-haus-karte-1440');
    await page.setViewportSize({width:375,height:900});await houseCard.scrollIntoViewIfNeeded();await screenshot('heute-haus-karte-375');
    await page.setViewportSize({width:1440,height:1000});
  }
  const off=main.getByRole('group',{name:'Von sich aus handeln'}).getByRole('button',{name:'Ausgeschaltet'});
  const on=main.getByRole('group',{name:'Von sich aus handeln'}).getByRole('button',{name:'Eingeschaltet'});
  assert(await off.getAttribute('aria-pressed')==='true'&&await on.getAttribute('aria-pressed')==='false','Off to begin with');
  assert(await main.getByText('Zurzeit nimmt Lumen in keinem Lauf').count()===0,'The old sentence is gone');
  // The house has its level like every area; nothing in it can be taken back, so „ohne Rückfrage“ is not offered, and says why.
  const house=main.getByRole('group',{name:'Haus',exact:true});
  assert(await house.getByRole('button').allTextContents().then(t=>t.join()==='nur lesen,mit Erlaubnis ändern,ohne Rückfrage')&&await house.getByRole('button',{name:'mit Erlaubnis ändern'}).getAttribute('aria-pressed')==='true','The house has a level of its own');
  const never=house.getByRole('button',{name:'ohne Rückfrage'});
  // The reason is a line on the page under the buttons (a `title` cannot be read with a finger) and the disabled button is described by it.
  const reason=await never.evaluate(b=>{const hint=document.getElementById(b.getAttribute('aria-describedby')||'');return hint&&hint.offsetHeight>0?hint.textContent:'';});
  assert(await never.isDisabled()&&/zurücknehmen/.test(reason),'Without asking is not offered in the house: '+reason);
  assert((await main.getByRole('combobox',{name:/^Verbindung/}).locator('option').allTextContents()).join()==='Keine gewählt,Home Assistant','The house is chosen in its own row');
  // A step says everything it stores, with the names of the project and the mail.
  const when=await page.evaluate(()=>new Date('2026-12-20T08:00:00Z').toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'}));
  const texts=[
    ['Alter Vorschlag 1','Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.'],
    ['Alter Vorschlag 2','Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.'],
    ['Alter Vorschlag 3','Diesen Vorschlag kann Lumen nicht mehr ausführen. Nichts wurde geändert. Du kannst ihn ablehnen, sonst läuft er von selbst ab.'],
    ['Mail im Postfach ändern','Das lässt sich zurücknehmen.\nMail: Rechnung 7 (rechnung@example.test)\nAktion: Mail als Favorit markieren'],
    ['Notiz anlegen','Das lässt sich zurücknehmen.\nTitel: Zähler\nText: Stand 1\nSammlung: Haus'],
    ['Mail-Entwurf ändern','Das lässt sich zurücknehmen.\nMail-Entwurf: Angebot Anna\nAn: anna@example.test\nCC: tom@example.test\nBCC: (leer)\nBetreff: Angebot\nText: Hallo Anna,\nkurz gesagt: passt.\nAnhänge dazu: Preise.pdf, Angebot.docx · Rechnung 7 (rechnung@example.test), Foto.jpg · Anna\nAnhänge weg: Alt.txt'],
    ['Projekt ändern','Das lässt sich zurücknehmen.\nProjekt: Haus\nTitel: Haus und Hof'],
    ['Mail in der Inbox sortieren','Das lässt sich zurücknehmen.\nMail: Rechnung 7 (rechnung@example.test)\nÄnderungen:\n  Labels: Haus'],
    ['Lesezeichen speichern','Das lässt sich nicht zurücknehmen.\nLesezeichen:\n  1:\n    Adresse: https://abnahme.example\n    Name: Abnahme'],
    ['Drive-Ordner anlegen','Das lässt sich nicht zurücknehmen.\nName: Ablage'],
    ['In den Papierkorb legen oder zurückholen','Das lässt sich zurücknehmen. Eine Automation kommt ausgeschaltet zurück.\nAktion: In den Papierkorb legen\nDinge:\n  1:\n    Art: Notiz\n    Name: Einkauf\n  2:\n    Art: Datei\n    Name: Rechnung.pdf\n  3:\n    Art: Mail-Entwurf\n    Name: Angebot\n  4:\n    Art: Automation\n    Name: Rechnungen ablegen'],
    ['Drive-Datei kopieren','Das lässt sich zurücknehmen.\nDatei: Angebot.txt\nName der Kopie: Kopie.txt'],
    ['Neue Fassung speichern','Das lässt sich zurücknehmen.\nDatei: tabelle.csv\nNeue Fassung aus: tabelle.csv\nÄnderungen: Mai steht auf 15 statt 12.'],
    ['Aufnahme transkribieren','Das lässt sich nicht zurücknehmen.\nDatei: Besprechung.wav\nSprache: auto'],
    ['Kontakt-Papierkorb ändern','Das lässt sich nicht zurücknehmen.\nKontakt: Mara Beispiel\nIm Papierkorb: ja'],
    ['Im Haus schalten','Das lässt sich nicht zurücknehmen.\nWerkzeug: HassTurnOn\nAngaben:\n  Name: Flur'],
    ['PDF aus Drive-Dateien erstellen','Das lässt sich nicht zurücknehmen.\nPlan:\n  Name: Zusammen.pdf\n  Quellen:\n    1:\n      Datei: Rechnung.pdf\n  Seiten:\n    1:\n      Quelle: 0\n      Seite: 1']];
  // What Lumen no longer makes can only be declined (the server says so with can_decide); a change of today can be allowed.
  for(const old of ['Alter Vorschlag 1','Alter Vorschlag 3']){
    const card=main.locator('article.watch-notice').filter({has:page.getByRole('heading',{name:old,exact:true})});
    assert(await card.getByRole('button',{name:'Ablehnen',exact:true}).count()===1&&await card.getByRole('button',{name:'Erlauben',exact:true}).count()===0,old+' offers only to decline');
  }
  assert(await main.locator('article.watch-notice').filter({has:page.getByRole('heading',{name:'Notiz anlegen',exact:true})}).getByRole('button',{name:'Erlauben',exact:true}).count()===1,'A change of today can be allowed');
  const late=main.locator('article.watch-notice').filter({has:page.getByText('Abgelaufen',{exact:true})});
  assert(await late.count()===2&&await late.getByRole('button').count()===0,'A step that ran out says so and offers no button');
  assert(!/zurücknehmen|ablehnen/i.test((await late.allInnerTexts()).join()),'Nothing was made and nothing can be decided: '+(await late.allInnerTexts()).join());
  for(const [title,text] of texts){
    const card=main.locator('article',{has:page.getByRole('heading',{name:title,exact:true})});
    await card.waitFor();
    const said=await card.locator('.watch-stepline').textContent(),expected=text.replace('WHEN',when);
    assert(said.replace(/\u202f|\u00a0/g,' ')===expected.replace(/\u202f|\u00a0/g,' '),title+': '+said);
  }
  for(const [title,line] of [['In ein Projekt legen','Projekt: Haus'],['Aufgabe speichern','Titel: Rechnung zahlen'],['Erinnerung anlegen','Titel: Zähler ablesen']]){
    const card=await main.locator('article',{has:page.getByRole('heading',{name:title,exact:true})}).filter({hasNotText:'Miete zahlen'}).filter({hasNotText:'Reifen wechseln'}).locator('.watch-stepline').textContent();
    assert(card.split('\n')[0]===line,title+': a step that did not go through says what it was and nothing of a way back: '+card);
  }
  const taskCard=main.locator('article',{hasText:'Miete zahlen'});
  assert(await taskCard.getByRole('heading',{name:'Aufgabe speichern',exact:true}).count()===1
    &&await taskCard.locator('.watch-stepline').textContent()==='Das lässt sich zurücknehmen.\nAufgabe: Rechnung zahlen\nErledigt: ja\nFällig: (leer)\nTitel: Miete zahlen',
    'A change of a task says which task and what changes: '+await taskCard.locator('.watch-stepline').textContent());
  const born=await main.locator('article',{hasText:'Reifen wechseln'}).locator('.watch-stepline').textContent();
  assert(born==='Das lässt sich zurücknehmen.\nTitel: Reifen wechseln\nErledigt: nein','A new task shows no id of its own: '+born);
  const household=await main.locator('article',{has:page.getByRole('heading',{name:'Eintrag in Geräte & Verträge speichern',exact:true})}).locator('.watch-stepline').allTextContents();
  assert(household.includes('Das lässt sich zurücknehmen.\nAngaben zum Eintrag:\n  Art: Gerät\n  Titel: Waschmaschine\n  Anbieter: Miele\n  Beginn: 26.12.2026\n  Frist / Termin: 26.12.2028\n  Belege: Rechnung Waschmaschine.pdf')
    &&household.includes('Das lässt sich zurücknehmen.\nAngaben zum Eintrag:\n  Name: Haftpflicht\n  Frist / Termin: 30.11.2027\n  Notizen: (leer)'),'An entry of Geräte & Verträge stands in words: '+JSON.stringify(household));
  if(screenshot)for(const [width,height] of [[1440,900],[390,844]]){
    await page.setViewportSize({width,height});await taskCard.scrollIntoViewIfNeeded();await screenshot('aufgabe-aendern-'+width);
    for(const [name,has] of [['eintrag-neu','Waschmaschine.pdf'],['eintrag-aendern','Haftpflicht']]){
      const card=main.locator('article',{hasText:has});await card.scrollIntoViewIfNeeded();await screenshot(name+'-'+width);
    }
    await main.locator('article',{has:page.getByRole('heading',{name:'Neue Fassung speichern',exact:true})}).scrollIntoViewIfNeeded();await screenshot('neue-fassung-'+width);
    for(const [name,has] of [['ordner-verschieben','Steuern 2026'],['ohne-ordner','Rechnungen 2025'],['ablage-karte','Rechnungen ablegen'],['mail-entwurf','Angebot Anna']]){
      await main.locator('article',{hasText:has}).scrollIntoViewIfNeeded();await screenshot(name+'-'+width);
    }
  }
  await page.setViewportSize({width:1440,height:1000});
  const renames=await main.locator('article',{has:page.getByRole('heading',{name:'Datei oder Ordner ändern',exact:true})}).locator('.watch-stepline').allTextContents();
  assert(renames.length===6&&['Ordner: Rechnungen 2025\nAktion: Verschieben\nZielordner: Ohne Ordner','Datei: Vertrag.pdf\nAktion: Verschieben\nZielordner: Ohne Ordner',
    'Datei: Alt.txt\nAktion: Umbenennen\nNeuer Name: Neu.txt'].every(said=>renames.includes('Das lässt sich nicht zurücknehmen.\n'+said)),'A move to the top says where, a rename names no folder: '+JSON.stringify(renames));
  assert(renames.includes('Das lässt sich nicht zurücknehmen.\nOrdner: Steuern 2026\nAktion: Verschieben\nZielordner: Finanzen')&&renames.includes('Das lässt sich nicht zurücknehmen.\nDatei: Angebot.txt\nAktion: Umbenennen\nNeuer Name: Angebot neu.txt')
    &&renames.includes('Das lässt sich nicht zurücknehmen.\nAktion: Umbenennen\nNeuer Name: Angebot neu.txt'),'The rename says old and new, or only the new name: '+JSON.stringify(renames));
  const saves=await main.locator('article',{has:page.getByRole('heading',{name:'Kontakt speichern',exact:true})}).locator('.watch-stepline').allTextContents();
  assert(saves.length===3&&saves.includes('Das lässt sich nicht zurücknehmen.\nKontakt:\n  Bisheriger Name: Mara Beispiel\n  Name: Mara Neu\n  E-Mail: mara@example.test')
    &&saves.includes('Das lässt sich nicht zurücknehmen.\nKontakt:\n  Name: Mara Beispiel\n  E-Mail: mara@example.test'),'A contact stands as its name, once when the name is the same, and a renamed one says its previous name, not a „Kennung“ with a name behind it (G1): '+JSON.stringify(saves));
  assert(saves.includes('Das lässt sich nicht zurücknehmen.\nKontakt:\n  Name: Neu Beispiel\n  E-Mail: neu@example.test'),'A new contact shows no id of its own, only what she can read (G1): '+JSON.stringify(saves));
  // The card of the house names a tool of the house and its arguments as the house knows them; no other card has either, and none shows a name of Lumen's.
  const others=await main.evaluate(e=>{const copy=e.cloneNode(true);copy.querySelectorAll('article').forEach(card=>{if(card.querySelector('h3')?.textContent==='Im Haus schalten')card.remove()});return copy.innerText});
  assert(others.length>0&&!(await main.innerText()).includes('lumen_')&&!others.includes('Werkzeug:')&&!others.includes('Angaben:'),'No raw tool name and no raw JSON on the cards');
  // A step done without a way back offers none; one with a way back still does.
  const taken=title=>main.locator('article',{has:page.getByRole('heading',{name:title,exact:true})}).getByRole('button',{name:'Zurücknehmen'}).count();
  assert(await taken('Drive-Ordner anlegen')===0,'No way back for a general step');
  assert(await taken('Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen')===1,'A general step whose tool handed over its way back has the button');
  const box=await main.locator('article',{hasText:'Zeile 60 der Notiz'}).locator('.watch-stepline')
    .evaluate(e=>({inner:e.clientHeight,all:e.scrollHeight,scrolls:getComputedStyle(e).overflowY,width:document.documentElement.scrollWidth<=innerWidth}));
  assert(box.all>box.inner&&box.scrolls==='auto'&&box.width,'The long note scrolls: '+JSON.stringify(box));
  // The long values, wide and narrow, in every theme: no sideways overflow, the card stays short, and its two buttons stay in reach.
  const longCard=main.locator('article',{has:page.getByRole('heading',{name:'Projekt anlegen',exact:true})});
  for(const width of [1440,375]){
    await page.setViewportSize({width,height:900});
    for(const theme of ['glass','graphite','atelier','midnight']){
      await page.evaluate(t=>{document.documentElement.dataset.theme=t},theme);
      await longCard.scrollIntoViewIfNeeded();
      const fit=await longCard.evaluate(card=>{const body=card.querySelector('.watch-stepline'),box=card.getBoundingClientRect();
        return {page:document.documentElement.scrollWidth<=innerWidth,card:card.scrollWidth<=card.clientWidth+1,height:box.height,scrolls:getComputedStyle(body).overflowY,body:body.scrollWidth<=body.clientWidth+1,
          buttons:[...card.querySelectorAll('button')].filter(b=>/^(Erlauben|Ablehnen)$/.test(b.textContent.trim())).map(b=>{const r=b.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.width>0;})};});
      assert(fit.page&&fit.card&&fit.body&&fit.scrolls==='auto'&&fit.height<900&&fit.buttons.length===2&&fit.buttons.every(Boolean),`${theme} ${width}: long values stay inside the card: `+JSON.stringify(fit));
    }
    if(screenshot)await screenshot(`schritt-lang-${width}`);
  }
  await page.setViewportSize({width:1440,height:1000});await page.evaluate(()=>{document.documentElement.dataset.theme='graphite'});
  if(screenshot){
    await main.locator('article').first().scrollIntoViewIfNeeded();await screenshot('heute-schritte-1440');
    await page.setViewportSize({width:390,height:900});await main.locator('article').first().scrollIntoViewIfNeeded();await screenshot('heute-schritte-390');
    await page.setViewportSize({width:1440,height:1000});
  }

  // Turning on asks; Abbrechen changes nothing.
  await on.click();
  const dialog=page.getByRole('dialog',{name:'Lumen darf von sich aus handeln?'});
  await dialog.waitFor();
  await dialog.getByRole('button',{name:'Abbrechen'}).click();
  await dialog.waitFor({state:'hidden'});
  assert(puts.length===0&&await off.getAttribute('aria-pressed')==='true','Cancelled: nothing sent, still off');

  // Einschalten sends the switch with the revision; the page shows it on.
  await on.click();
  await dialog.getByRole('button',{name:'Einschalten'}).click();
  await dialog.waitFor({state:'hidden'});
  await page.waitForFunction(()=>[...document.querySelectorAll('[aria-label="Von sich aus handeln"] button')].some(b=>b.textContent==='Eingeschaltet'&&b.getAttribute('aria-pressed')==='true'));
  assert(puts.length===1&&puts[0].autonomous===true&&puts[0].revision===3&&Object.keys(puts[0]).sort().join()==='autonomous,revision','The switch only: '+JSON.stringify(puts));

  // Off again without asking; a level is a level request of its own and does not touch the switch.
  await off.click();
  await page.waitForFunction(()=>[...document.querySelectorAll('[aria-label="Von sich aus handeln"] button')].some(b=>b.textContent==='Ausgeschaltet'&&b.getAttribute('aria-pressed')==='true'));
  assert(puts.length===2&&puts[1].autonomous===false&&puts[1].revision===4,'Off sent once: '+JSON.stringify(puts));
  await main.getByRole('group',{name:'Notizen'}).getByRole('button',{name:'nur lesen'}).click();
  await page.waitForFunction(()=>true);
  await page.waitForTimeout(200);
  assert(puts.length===3&&!('autonomous' in puts[2])&&puts[2].levels.notes==='read','A level changes only its area: '+JSON.stringify(puts[2]));
  await main.getByRole('combobox',{name:/^Verbindung/}).selectOption('h1');
  await page.waitForTimeout(200);
  assert(puts.length===4&&puts[3].house_service==='h1'&&!('levels' in puts[3]),'The house choice is its own request: '+JSON.stringify(puts[3]));
  // „Anfrage prüfen“ on the notice of a held step leads to that step, from the notices and from „Mein Tag“ itself.
  notices.push({id:7,kind:'decision',title:'Eine Änderung wartet auf deine Erlaubnis',body:'Kopie anlegen',task_id:null,origin:{kind:'act',id:'a18'},state_revision:1,read:false,resolved:false,archived:false,created:'2026-12-24T09:00:00Z',proactive:true,source_current:true});
  const check=main.getByRole('button',{name:'Anfrage prüfen'}).first();
  const arrived=()=>page.waitForFunction(()=>document.activeElement?.id==='act-a18'&&(box=>box.top>=0&&box.top<innerHeight)(document.activeElement.getBoundingClientRect()),null,{timeout:6000}).catch(()=>assert(false,'The notice does not lead to the step'));
  await page.goto(origin+'/?app=notifications');
  await check.click();await arrived();
  if(screenshot){await screenshot('meldung-zum-schritt-1440');}
  await main.page().getByRole('button',{name:'Mein Tag',exact:true}).last().click();
  await check.click();await arrived();
  // A run that ended with its card still open (30.12.2026): „Anfrage prüfen“ and the list lead to the card itself, on a
  // phone with one field to scroll, so every step passes before „Erlauben“; who reads already is left where she is.
  const talk='60000000-0000-4000-8000-000000000001';
  const run={id:talk,conversation_id:talk,title:'Rechnungen aus dem Ordner als Tabelle zusammenstellen und an jede offene Zahlung zwei Tage vorher erinnern',kind:'assistant',state:'completed',can_write:true,revision:1,attachments:[],
    prompt:'In meinem Ordner „Rechnungen“ liegen zwölf PDF-Rechnungen. Mach daraus eine CSV-Tabelle mit Datum, Firma, Nummer, Betrag, bezahlt oder offen und der Summe. Erinnere mich zwei Tage vor jeder Zahlung, die noch offen ist. '.repeat(3),
    result:'Die Tabelle steht im Ordner. Drei Zahlungen sind noch offen; dafür habe ich drei Erinnerungen vorbereitet.',created:'2026-12-30T10:00:00Z',updated:'2026-12-30T10:00:10Z'};
  const remind=(n,who,sum,day)=>({...step('b'+n,'tasks','Änderung von Lumen',{kind:'tool',tool:'lumen_notification_remind',arguments:{title:`${who} bezahlen, CHF ${sum}, bis ${day}. Januar 2027`,due:`2027-01-${day-2}T08:00:00Z`},back:'reminder'}),task_id:talk,can_decide:true,names:{}});
  const held=[remind(1,'Schreinerei Beispiel','1518.81',15),remind(2,'Gärtnerei Muster','248.00',18),remind(3,'Elektro Vorlage','96.50',21)];
  let gate;
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/acts'){await gate;return route.fulfill({json:toolSaid(held)});}
    if(path==='/api/tasks/'+talk||path==='/api/conversations/'+talk)return route.fulfill({json:run});
    if(path==='/api/tasks/'+talk+'/history')return route.fulfill({json:[run]});
    if(path.startsWith('/api/tasks/'+talk+'/'))return route.fulfill({json:path.endsWith('/sources')?{items:[],unavailable:0}:[]});
    if(path==='/api/conversations')return route.fulfill({json:{items:[run],next:null}});
    return route.fallback();
  });
  notices.splice(0,notices.length,{id:8,kind:'decision',title:'3 Änderungen warten auf deine Erlaubnis',body:'Lumen schlägt das vor und wartet auf deine Erlaubnis.',task_id:talk,origin:{kind:'task',id:talk},state_revision:1,read:false,resolved:false,archived:false,created:'2026-12-30T10:00:10Z',proactive:true,source_current:true,attention:true});
  const card=page.locator('.conversation-main .approval-card'),transcript=page.locator('.conversation-transcript'),composer=page.locator('.conversation-composer textarea');
  // In view is what a finger would hit at that place.
  const seen=locator=>locator.evaluate(el=>{const r=el.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+Math.min(r.height/2,12));return !!hit&&(el===hit||el.contains(hit));});
  const settled=async()=>{await card.waitFor({state:'attached'});await page.evaluate(()=>document.fonts.ready);await page.waitForTimeout(500);};
  const shown=async why=>{await settled();assert(await seen(card.getByRole('heading',{name:'Soll ich das tun?'})),why);};
  const scrollers=locator=>locator.evaluate(el=>{const found=[];for(let at=el;at;at=at.parentElement)if(/auto|scroll/.test(getComputedStyle(at).overflowY)&&at.scrollHeight>at.clientHeight+1)found.push(String(at.className||at.tagName));return found;});
  const byNotice=async()=>{await page.goto(origin+'/?app=notifications');await page.getByRole('button',{name:'Anfrage prüfen'}).first().click();await settled();};
  if(screenshot)for(const [width,height] of [[1440,900],[390,844],[360,640]]){await page.setViewportSize({width,height});await byNotice();await screenshot('karte-meldung-'+width);}
  await page.setViewportSize({width:1440,height:900});
  await byNotice();await shown('From the notice the card is in view at 1440');
  assert(await card.locator('ul.approval-steps').evaluate(list=>getComputedStyle(list).maxHeight!=='none'&&getComputedStyle(list).overflowY==='auto'),'A wide window keeps the list in its field');
  for(const [width,height] of [[390,844],[360,740],[360,640]]){
    await page.setViewportSize({width,height});
    await byNotice();await shown(`From the notice the card is in view at ${width}×${height}`);
    const inner=await card.evaluate(box=>[box,...box.querySelectorAll('*')].filter(el=>/auto|scroll/.test(getComputedStyle(el).overflowY)&&el.scrollHeight>el.clientHeight+1).map(el=>el.tagName+'.'+el.className));
    assert(inner.length===0,`No box in the card scrolls for itself at ${width}×${height}: ${inner.join()}`);
    const fields=await scrollers(card.locator('li').nth(2));
    assert(fields.length<=1,`One field to scroll at ${width}×${height}: ${fields.join(' | ')}`);
    for(const part of [card.locator('li > strong').nth(0),card.locator('li > strong').nth(1),card.locator('li > strong').nth(2),card.getByRole('button',{name:'Erlauben',exact:true}),card.getByRole('button',{name:'Nicht jetzt',exact:true})]){
      await part.scrollIntoViewIfNeeded();assert(await seen(part),`Every step and both buttons can be reached at ${width}×${height}`);
    }
  }
  // From the list on the start page.
  await page.setViewportSize({width:390,height:844});await page.goto(origin+'/?app=home');
  await page.locator('.recent-conversations').getByRole('button',{name:/^Rechnungen aus dem Ordner/}).first().click();
  await shown('From the list the card is in view');
  // Who reads or writes already is not moved: neither by the card that comes late nor when the run then asks her to
  // decide. A card that comes while she reads stands in one field to scroll all the same.
  const asked=page.locator('.conversation-current-turn .conversation-message--user');
  const topOf=locator=>locator.evaluate(el=>Math.round(el.getBoundingClientRect().top));
  const comesLate=async(width,height,busy,kept)=>{
    await page.setViewportSize({width,height});
    let release;gate=new Promise(done=>release=done);run.state='running';
    await page.goto(origin+'/?app=conversations&task='+talk);
    await asked.waitFor();await page.waitForTimeout(400);
    await busy();await page.waitForTimeout(300);
    const before=await topOf(kept);
    release();await settled();
    assert(Math.abs(await topOf(kept)-before)<2,`A card that comes late moved her at ${width}×${height}: ${before} -> ${await topOf(kept)}`);
    run.state='waiting_approval';
    await page.getByText('Lumen wartet auf deine Entscheidung.').waitFor({state:'attached',timeout:15000});await page.waitForTimeout(500);
    assert(Math.abs(await topOf(kept)-before)<2,`The run that began to wait moved her at ${width}×${height}: ${before} -> ${await topOf(kept)}`);
    run.state='completed';
  };
  for(const [width,height] of [[390,844],[360,640]]){
    await comesLate(width,height,async()=>{await transcript.hover();await page.mouse.wheel(0,120);},asked);
    const fields=await scrollers(card.locator('li').nth(2));
    assert(fields.length<=1,`One field to scroll for a card that comes while she reads at ${width}×${height}: ${fields.join(' | ')}`);
  }
  await comesLate(390,844,async()=>{await composer.dispatchEvent('touchstart');await composer.focus();},composer);
  assert(await seen(composer),'Her input stays in view when the card comes');
  // The same conversation opened again from the notice, after she had read elsewhere in it: the card is in view.
  await page.goto(origin+'/?app=conversations&task='+talk);await shown('The address leads to the card');
  await transcript.hover();await page.mouse.wheel(0,-2000);await page.waitForTimeout(300);
  assert(!(await seen(card.getByRole('heading',{name:'Soll ich das tun?'}))),'She reads the start of the conversation');
  await page.getByRole('button',{name:/^Mitteilungen/}).first().click();
  await page.getByRole('button',{name:'Anfrage prüfen'}).first().click();
  await shown('Opened again from the notice, the card is in view');
  // A tap on the push notice while the conversation is open goes the same way (`sw.js` tells the window).
  await transcript.hover();await page.mouse.wheel(0,-2000);await page.waitForTimeout(300);
  await page.evaluate(id=>window.dispatchEvent(new CustomEvent('lumen-open',{detail:{page:'conversations',jump:{kind:'conversation',id}}})),talk);
  await shown('Opened by the push notice, the card is in view');
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return 'ok';
}
