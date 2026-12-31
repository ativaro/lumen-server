// UI contract with two opaque parts. The real ZIP/sidecar cases run against the worker in pytest.
async (page, capture) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(9000);
  const errors = [], names = [], chosen = [];
  page.on('pageerror', e => errors.push(e.message));
  let admin=false, early=false, starts=0;
  const job = {id:'delivery', parts:2, received:0, missing:2, unreadable:0, created:new Date().toISOString(),
    can_write:true, folder_id:'lib', summary:[], items:[], next_cursor:null, previews_pending:0, storage_name:'local-data',
    counts:{total:0, imported:0, duplicate:0, not_imported:0, open:0, incomplete:0, other:0, other_unused:0}};
  let release; const held=new Promise(done=>release=done);
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => {
    if(location.protocol!=="http:")return;
    localStorage.clear(); localStorage.setItem('lumen-language',sessionStorage.getItem('lang')||'de');
    window.EventSource = class extends EventTarget { static OPEN=1; readyState=0; constructor(){super(); setTimeout(()=>{this.readyState=1;this.onopen?.(new Event("open"));},0);} close(){this.readyState=2;} };
  });
  await page.route('**/api/**', route => {
    const req=route.request(), path=new URL(req.url()).pathname, send=json=>route.fulfill({json});
    if (path==='/api/me') return send({user:{id:'synthetic', name:'Photos', csrf:'fixture',admin},can_create:true});
    if (path==='/api/photos/settings') return send({enabled:true,available:true,libraries:[{personal:true,enabled:true,available:true,can_write:true,folder_id:'lib'}]});
    if (path==='/api/file-folders') return send([{id:'lib',name:'Fotos',can_write:true}]);
    if (path==='/api/photos/formats') return send({formats:[],accept:'.jpg'});
    if (path==='/api/photos') return send({items:[],months:[],processor_ready:true});
    if (path==='/api/server-backup') {
      if(!admin) errors.push('admin request');
      return send({available:true,storage_locations:true,targets:[{confirmed:true,last:1000,last_probe:950,gaps:true,locations:false,missing:['missing']}]});
    }
    if (path==='/api/photos/imports' && req.method()==='GET') return send(job.received?[{...job,open:job.missing>0||job.task?.state!=='completed'}]:[]);
    if (path==='/api/photos/imports' && req.method()==='POST') {
      if (early) errors.push('late part started another import');
      if(req.postDataJSON().parts!==2) errors.push('wrong total');
      return send(job);
    }
    if (path==='/api/photos/imports/delivery/files') {
      chosen.push(...req.postDataJSON().map(file=>file[0]));
      return send({id:job.id});
    }
    if (path==='/api/photos/imports/delivery/start') {
      starts++;
      if(req.postDataJSON().finish_partial) early=true;
      job.task={id:'task',state:'completed'}; job.complete=!job.missing;job.media_count=2;
      if(!job.missing) {
        job.counts={total:2,imported:1,duplicate:0,not_imported:1,open:0,incomplete:1,other:4,other_unused:1};
        job.items=[{part_name:'b.zip',position:1,state:'failed',error:'Defekt',path:'Fehler.png',size:1}];
      }
      return send(job.task);
    }
    if(path==='/api/photos/imports/delivery') return send(job);
    if(path.startsWith('/api/drive/uploads/')) {
      if(path.endsWith('/finish')) {job.received++;job.missing--;return send({id:'part',import_id:job.id});}
      if(req.method()==='PUT') return names.length===2 ? held.then(()=>send({id:'part',offset:1})) : send({id:'part',offset:1});
      const body=req.postDataJSON();
      if(body.name==='y'.repeat(201)+'.jpg') return route.fulfill({status:422,json:{detail:'Ungültige Übertragungsdaten.'}});
      if(body.import_id!==job.id) errors.push('public upload');
      names.push(body.name);
      return send({id:'part',offset:0,size:1,chunk_size:1024,completed:false,space_checked:true});
    }
    if (['/api/photos/albums','/api/notifications','/api/conversations'].includes(path)) return send({items:[],unread:0});
    if(path==='/api/chats/linked') return send({places:[],chats:[],names:[]});
    return send([]);
  });
  await page.goto(origin+'/?app=photos');
  await page.locator('.photos-nav').getByText('Importieren').click({timeout:45000});
  const pane=page.locator('.photo-import');
  await pane.getByText(/Wähle alle ZIP-Dateien/).waitFor();
  await pane.locator('input[type=file]:not([webkitdirectory])').setInputFiles(['a.zip','b.zip'].map((name,i)=>({name,mimeType:'application/zip',buffer:Buffer.from([i])})));
  await pane.getByRole('button',{name:'Jetzt importieren'}).click();
  // While it is still being sent nothing is called missing.
  for (let i=0;i<90&&names.length<2;i++) await page.waitForTimeout(100);
  await page.waitForTimeout(300);
  if(/fehlen/i.test(await pane.innerText())) errors.push('missing while sending');
  if(await pane.getByRole('button',{name:'Mit angekommenen Teilen abschließen'}).count()) errors.push('finish while sending');
  if(errors.length) throw Error(JSON.stringify(errors));
  await pane.getByText('Der Import läuft.').waitFor();
  release();
  await pane.getByText('Fehler.png',{exact:true}).waitFor();
  await pane.getByText('Noch nicht alles ist in Lumen.').waitFor();
  await pane.getByText(/Lumen kennt nur die Dateien, die du gewählt hast/).waitFor();
  await pane.getByText(/Andere Dateien: 4/).waitFor();
  // Nothing left to do: no button that does nothing.
  for (const name of ['Import fortsetzen','Vormerkungen verwerfen','Mit angekommenen Teilen abschließen'])
    if(await pane.getByRole('button',{name}).count()) errors.push('idle button '+name);
  await pane.getByText(/Serversicherung/).first().waitFor();
  for (const theme of ['graphite','atelier']) for (const width of [1280,375]) {
    await page.setViewportSize({width,height:800});
    await page.evaluate(value=>{document.documentElement.dataset.theme=value;return document.fonts.ready;},theme);
    await pane.getByText('Fehler.png',{exact:true}).scrollIntoViewIfNeeded();
    if(await pane.evaluate(node=>node.scrollWidth>node.clientWidth+1)) errors.push('overflow '+theme+' '+width);
    await capture?.('receipt-'+theme+'-'+width);
  }
  admin=true;
  job.received=1;job.missing=1;job.complete=false;job.finishable=true;job.discardable=true;job.unsent=['b.zip'];job.unsent_count=1;job.gaps=['takeout-002.zip'];job.damaged=1;job.damaged_names=['a.zip'];
  await page.setViewportSize({width:1280,height:800});
  await page.reload();
  await page.locator('.photos-nav').getByText('Importieren').click();
  // The delivery that is still open comes back by itself after a reload.
  await pane.getByText(/Letzte Rückspielprobe/).waitFor();
  await pane.getByText(/In der Sicherung fehlt etwas/).waitFor();
  await pane.getByText('Fehlende Teile: 1 · b.zip').waitFor();
  await pane.getByText('Nach den Dateinamen fehlt: takeout-002.zip').waitFor();
  await pane.getByText(/Beschädigt: a\.zip\. Lade/).waitFor();
  const finish=pane.getByRole('button',{name:'Mit angekommenen Teilen abschließen'});
  if(!await finish.evaluate(node=>node.classList.contains('primary')||node.classList.contains('secondary'))) errors.push('plain text button');
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/photos/imports/delivery/start') && r.ok()),finish.click()]);
  if(!early) errors.push('missing consent');
  job.finishable=false;job.discardable=false;job.gaps=[];job.unsent=[];job.unsent_count=0;job.damaged=0;job.damaged_names=[];
  await pane.locator('input[type=file]:not([webkitdirectory])').setInputFiles({
    name:'b.zip',mimeType:'application/zip',buffer:Buffer.from([1])
  });
  await pane.getByRole('button',{name:'Teile nachreichen'}).click();
  await pane.getByText(/2 von 2 gewählten Teilen angekommen/).waitFor();
  await pane.getByText(/Fehlende Teile/).waitFor({state:'hidden'});
  // A file that is only half there stands in the way of the all-clear even when no part is counted as missing.
  job.unsent=['c.zip'];job.unsent_count=30;job.counts={total:2,imported:2,duplicate:0,not_imported:0,open:0,incomplete:0,other:0,other_unused:0};
  await page.reload();
  await page.locator('.photos-nav').getByText('Importieren').click();
  await pane.getByLabel('Importverlauf').selectOption('delivery');
  await pane.getByText('Noch nicht alles ist in Lumen.').waitFor();
  await pane.getByText('Fehlende Teile: 30 · c.zip und 29 weitere').waitFor();
  job.unsent=[];job.unsent_count=0;
  // A forgotten file goes into the same delivery, also when it looked complete; loose files are started once,
  // and a refused name does not end the others.
  starts=0;
  await pane.locator('input[type=file]:not([webkitdirectory])').setInputFiles(['x.jpg','y'.repeat(201)+'.jpg','z.jpg'].map(name=>({name,mimeType:'image/jpeg',buffer:Buffer.from([1])})));
  await pane.getByRole('button',{name:'Teile nachreichen'}).click();
  await pane.getByRole('alert').getByText(/yyy/).waitFor();
  if(starts!==1) errors.push('starts '+starts);
  if(chosen.join()!=='a.zip,b.zip,b.zip,x.jpg,'+'y'.repeat(201)+'.jpg,z.jpg') errors.push('chosen '+chosen.length);
  // Every part of a note reaches the English page.
  job.items=[{part_name:'b.zip',position:1,state:'failed',error:'Die Datei hat sich seit der Vorschau geändert. Bitte neu scannen.',notice:'Keine eindeutige Zuordnung. Vorhandene Beschreibung behalten.',path:'Fehler.png',size:1}];
  admin=false;
  await page.evaluate(()=>sessionStorage.setItem('lang','en'));
  await page.reload();
  await page.locator('.photos-nav').getByText('Import',{exact:true}).click();
  await pane.getByLabel('Import history').selectOption('delivery');
  await pane.getByText('The file has changed since the preview. Please scan again. No unambiguous match. Existing description kept.').waitFor();
  await pane.getByText(/Ask your server administrator/).waitFor();
  await pane.getByText('Destination',{exact:true}).waitFor();
  await page.evaluate(()=>sessionStorage.removeItem('lang'));
  await page.goto('about:blank');
  if (names.join()!=='a.zip,b.zip,b.zip,x.jpg,z.jpg'||errors.length) throw Error(JSON.stringify({names,errors}));
}
