async page => {
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');page.removeAllListeners('dialog');page.setDefaultTimeout(8000);
 const projectId='10000000-0000-4000-8000-000000000001',noteId='20000000-0000-4000-8000-000000000001',lockedId='20000000-0000-4000-8000-000000000002';
 let project={id:projectId,title:'Projektwissen gemeinsam verstehen',notes:'Entscheidungsgrundlagen, Gespräche und nächste Schritte.',revision:1,archived:false,role:'manager',updated:'2026-11-17T10:00:00Z'};
 const sources=[{id:noteId,kind:'note',title:'Anforderungen und offene Fragen',revision:1,eligible:true,reason:'',link:{kind:'note',resource_id:noteId}},{id:lockedId,kind:'note',title:'Private gesperrte Notiz',revision:1,eligible:false,reason:'Diese Notiz ist für Lumen gesperrt.',link:{kind:'note',resource_id:lockedId}}];
 const writes=[],errors=[],reads=[];let tasks=[],links=[],items=[],status={changed:0,unavailable:0,added:0,outdated:false,sources:[]};let failNote=false,revoked=false;
 page.on('pageerror',error=>errors.push(error.message));
 await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-theme','graphite');window.confirm=()=>true;});
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname,method=req.method();let data=[];
  if(method!=='GET')writes.push({path,method,body:req.postDataJSON()});else reads.push(path);
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'notebook@example.test',csrf:'fixture',admin:true},can_create:true};
  if(path==='/api/health')data={worker:true};
  if(path==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(path==='/api/provider')data={configured:true};
  if(path==='/api/conversations')data={items:tasks,next:null};
  if(path==='/api/notifications')data={items:[],unread:0,next:null};
  if(path==='/api/project-collections')data={items:[project],next_offset:null};
  if(path===`/api/project-collections/${projectId}`)data={project,links,next_offset:null};
  if(path.endsWith('/question-sources')&&revoked)return route.fulfill({status:403,json:{detail:'Projekt nicht mehr freigegeben.'}});
  if(path.endsWith('/question-sources'))data={project,items:sources,next_offset:null};
  if(path===`/api/project-collections/${projectId}/conversations`)data={items:links.filter(l=>l.kind==='conversation').map(l=>({...l,source:true})),next_offset:null};
  if(path.endsWith('/source-preview')){assert(req.postDataJSON().id===noteId,'Preview read a locked source');data={title:sources[0].title,text:'Eine geprüfte Quelle mit konkretem Inhalt.',provenance:{id:noteId,kind:'note',revision:1}};}
  if(path==='/api/project-collections/resources/search')data={items:url.searchParams.get('kind')==='note'?[{id:'20000000-0000-4000-8000-000000000003',kind:'note',title:'Zusätzliche Projektquelle',revision:1}]:[],next_offset:null};
  if(path===`/api/project-collections/${projectId}/links`){const body=req.postDataJSON();sources.push({id:body.resource_id,kind:body.kind,title:'Zusätzliche Projektquelle',revision:1,eligible:true,reason:'',link:{kind:body.kind,resource_id:body.resource_id}});links.push({kind:body.kind,resource_id:body.resource_id,available:true,resource:{id:body.resource_id,title:'Zusätzliche Projektquelle',revision:1}});project={...project,revision:project.revision+1};data={};}
  if(path.endsWith('/questions')){
   const body=req.postDataJSON();const id=crypto.randomUUID();const task={id,conversation_id:id,kind:'assistant',state:'completed',title:body.format?'Ausarbeitung: '+body.format:body.question,prompt:body.question,result:'## Belegtes Ergebnis\n\nDie Anforderungen sind festgehalten. [1](/?app=note&document='+noteId+')',revision:1,context_revision:1,generation:1,can_write:true,attachments:[],created:new Date().toISOString(),project_context:{id:projectId,title:project.title,revision:project.revision,purpose:body.purpose||'conversation',format:body.format||null,length:body.length||'standard'}};
   status={...status,sources:body.sources};tasks.push(task);links.push({kind:'conversation',resource_id:id,available:true,resource:{id,conversation_id:id,title:task.title,kind:body.purpose||'assistant',format:body.format,state:'completed',revision:1}});project={...project,revision:project.revision+1};data={task,linked:true};
  }
  if(path.startsWith('/api/tasks/')||path.startsWith('/api/conversations/')){
   const id=path.split('/')[3];const task=tasks.find(t=>t.id===id);if(path.endsWith('/history'))data=task?[task]:[];else if(path.endsWith('/sources'))data={items:[],unavailable:0};else if(task)data=task;
  }
  if(path.includes('/outputs/')){
   const id=path.split('/')[5],t=tasks.find(t=>t.id===id),format=t.project_context.format;
   const section={heading:'Erkenntnis',text:'Die Planung braucht bestätigte Anforderungen.',sources:[1]};
   const node={id:'root',parent:null,title:'Projektwissen',text:'Die wichtigsten Zusammenhänge.',sources:[1]},child={id:'a',parent:'root',title:'Anforderungen',text:'Erst Anforderungen klären.',sources:[1]};
   const slide={title:'Die nächsten Schritte',bullets:['Anforderungen klären','Entscheidung begründen'],narration:'Wir klären zuerst die Anforderungen.',sources:[1]};
   const contents={summary:{sections:[section]},report:{sections:[section],facts:[{label:'Erfasster Befund',quote:'Eine geprüfte Stelle',source:1}]},research:{sections:[section]},comparison:{columns:['Quelle','Befund'],rows:[{cells:['Anforderungen','Festgehalten'],sources:[1]}]},table:{columns:['Quelle','Befund'],rows:[{cells:['Anforderungen','Festgehalten'],sources:[1]}]},mindmap:{nodes:[node,child]},infographic:{blocks:[section]},flashcards:{cards:[{question:'Was braucht die Planung?',answer:'Bestätigte Anforderungen.',sources:[1]},{question:'Was folgt danach?',answer:'Eine begründete Entscheidung.',sources:[1]}]},quiz:{questions:[{question:'Was kommt zuerst?',options:['Anforderungen klären','Alles bestellen'],sources:[1]},{question:'Was folgt?',options:['Begründet entscheiden','Raten'],sources:[1]}]},slides:{slides:[slide,{...slide,title:'Die Entscheidung'}]},audio:{sections:[section]},podcast:{language:'de',sections:[{...section,heading:'Mira'},{...section,heading:'Kim'}]},video:{scenes:[slide]}};
   const finding={kind:'task',title:'Messung prüfen',evidence:'Eine Messung liegt vor.',next:'Wie genau war die Messung?',sources:[1]};
   const option={title:'Alpha',eligibility:'met',benefit:'Geringer Aufwand',drawback:'Später fertig',scores:[8,2],reasons:['Belegt','Geschätzt'],sources:[1]};
   Object.assign(contents,{
    living:{findings:[{...finding,kind:'review'}]},gaps:{findings:[{...finding,kind:'question'}]},action_plan:{findings:[finding]},
    explainer:{diagram:{nodes:[node,child]},details:[node,child].map(n=>({node:n.id,term:'Messreihe',example:'Messung wiederholen',quote:'Eine geprüfte Quelle',source:1}))},
    decision:{criteria:[{title:'Aufwand',weight:70},{title:'Zeit',weight:30}],options:[option,{...option,title:'Beta',scores:[2,8]}]},
    scenario:{parameters:[{title:'Tage',unit:'Tage',min:1,max:12,base:4,assumption:'Planwert',sources:[1]}],explanation:'Tage mal Tagessatz',terms:[{coefficient:45,factors:[1]}],unit:'CHF'},
    debate:{sections:[section,{...section,heading:'Gegenposition'}]}
   });
   const coords=[{...node,x:32,y:60,width:260,height:100,lines:['Projektwissen'],hidden:0},{...child,x:352,y:60,width:260,height:100,lines:['Anforderungen'],hidden:0}];
   if(url.searchParams.get('collapsed')){coords.splice(1);coords[0].hidden=1;}
   data={document:{format,title:'Belegtes Ergebnis',summary:'Die Anforderungen sind festgehalten.',citations:[{kind:'note',id:noteId,revision:1,title:'Anforderungen und offene Fragen'}],content:contents[format]},calculation:format==='decision'?{scores:[6.2,3.8]}:format==='scenario'?{value:180}:null,layout:['mindmap','explainer'].includes(format)?{width:644,height:220,nodes:coords}:null,artifact_id:id,content_url:'/api/fixture-content/'+format};
   if(path.endsWith('/adopt'))data={id:'step-1'};
   if(path.endsWith('/check')&&format==='decision')data={scores:[2,8]};
   if(path.endsWith('/check')&&format==='scenario')data={value:req.postDataJSON().values[0]*45};
   if(path.endsWith('/check')&&format==='quiz'){const answers=req.postDataJSON().answers;data={score:answers.filter(a=>a===0).length,total:2,results:answers.map(a=>({correct:0,passed:a===0,explanation:'Anforderungen sind die Grundlage.',sources:[1]}))};}
  }
  if(path==='/api/fixture-content/video')return route.fulfill({contentType:'video/mp4',body:Buffer.from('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eGVkX3JlZj0wIG1lX3JhbmdlPTE2IGNocm9tYV9tZT0xIHRyZWxsaXM9MCA4eDhkY3Q9MCBjcW09MCBkZWFkem9uZT0yMSwxMSBmYXN0X3Bza2lwPTEgY2hyb21hX3FwX29mZnNldD0wIHRocmVhZHM9MiBsb29rYWhlYWRfdGhyZWFkcz0xIHNsaWNlZF90aHJlYWRzPTAgbnI9MCBkZWNpbWF0ZT0xIGludGVybGFjZWQ9MCBibHVyYXlfY29tcGF0PTAgY29uc3RyYWluZWRfaW50cmE9MCBiZnJhbWVzPTAgd2VpZ2h0cD0wIGtleWludD0yNTAga2V5aW50X21pbj0yIHNjZW5lY3V0PTAgaW50cmFfcmVmcmVzaD0wIHJjPWNyZiBtYnRyZWU9MCBjcmY9MjMuMCBxY29tcD0wLjYwIHFwbWluPTAgcXBtYXg9NjkgcXBzdGVwPTQgaXBfcmF0aW89MS40MCBhcT0wAIAAAALHZYiEOhGKAAItujgycnJycnJycnJycnJycnJycnJycnJycnJycnJycnJycnJycnJycnJ11111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111111114ARggBwEYIAcBGCAHARggBwEYIAcBGCAHARggBwEYIAcBGCAHARggBwEYIAcBGCAHAAAAB0GaIBKgBzMBGCAHARggBwEYIAcBGCAHARggBwEYIAcBGCAHARggBwEYIAcBGCAHARggBw==','base64')});
  if(['/api/fixture-content/audio','/api/fixture-content/podcast'].includes(path))return route.fulfill({contentType:'audio/wav',body:Buffer.from('UklGRmQGAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YUAGAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA','base64')});
  if(path.startsWith('/api/fixture-content/') )return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"><rect width="640" height="320" fill="#f6f7f5"/><text x="40" y="80">Geprüfte Erkenntnisse</text></svg>'});
  if(path.endsWith('/file-updates'))data={files:[]};
  if(path.endsWith('/source-status'))data=status;
  if(path==='/api/documents'){
   if(failNote){failNote=false;return route.fulfill({status:503,json:{detail:'Vorübergehend nicht verfügbar.'}});}
   data={id:'30000000-0000-4000-8000-000000000001',...req.postDataJSON(),revision:1};
  }
  if(path===`/api/project-collections/${projectId}/tasks`){
   if(method==='POST'){const body=req.postDataJSON();const row={...body,project_id:projectId,revision:1,done:false,archived:false,due:null,action:null,code_entry_id:null,code_revision:null,last_action:null,reminder:null};items.push(row);data=row;}else data={items};
  }
  return route.fulfill({json:data});
 });

 await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=projects&project='+projectId);
 const article=page.getByRole('article',{name:'Projektinhalt'});await article.getByRole('heading',{name:project.title,exact:true}).waitFor();
 const formats=[['mindmap','Mindmap'],['flashcards','Lernkarten'],['quiz','Quiz'],['slides','Präsentation'],['infographic','Infografik'],['podcast','Audio-Überblick'],['audio','Audio-Überblick'],['report','Bericht'],['video','Video-Überblick']];
 formats.push(['living','Lebende Ausarbeitung'],['decision','Entscheidungshilfe'],['scenario','Was wäre, wenn?'],['gaps','Wissenslücken-Radar'],['explainer','Interaktive Erklärseite'],['debate','Quellendebatte'],['action_plan','Vom Ergebnis zum Vorhaben']);
 const checked=[];
 for(const [format,label]of formats){
  await article.getByRole('button',{name:'Ausarbeitungen',exact:true}).click();if(await article.locator('.lpn-formats button').filter({hasText:label}).count()===0)await article.getByRole('button',{name:'Weitere Formate',exact:true}).click();await article.locator('.lpn-formats button').filter({hasText:label}).click();
  if(format==='podcast')assert(await article.getByRole('combobox',{name:'Ausgabe'}).inputValue()==='podcast','Podcast must be the default audio overview');
  if(format==='audio')await article.getByRole('combobox',{name:'Ausgabe'}).selectOption('audio');
  await article.getByRole('textbox',{name:'Worauf soll Lumen achten?'}).fill('Zeige die belegten Zusammenhänge.');
  await article.getByRole('button',{name:label+' erstellen',exact:true}).click();
  const output=article.getByRole('article',{name:'Ausarbeitung',exact:true});await output.getByRole('heading',{name:'Belegtes Ergebnis',exact:true}).waitFor();
  assert(await output.getByRole('link',{name:'Herunterladen',exact:true}).count()===1,'Export missing: '+format);
  if(format==='decision'){
   await output.getByText(/^Höchste Bewertung.*Alpha/).waitFor();
   await output.getByRole('slider',{name:'Aufwand'}).press('Home');
   await output.getByText(/^Höchste Bewertung.*Beta/).waitFor();
   await output.getByRole('button',{name:'Variante speichern'}).click();
   await output.getByLabel('Gespeicherte Varianten').selectOption('base');
   await output.getByText(/^Höchste Bewertung.*Alpha/).waitFor();
  }
  if(format==='scenario'){
   await output.getByRole('spinbutton',{name:/Tage/}).fill('6');await output.getByText('270 CHF',{exact:true}).waitFor();
  }
  if(format==='explainer'){
   await output.getByRole('button',{name:'Anforderungen',exact:true}).click();
   await output.getByText('Messung wiederholen',{exact:true}).waitFor();
   await output.getByRole('button',{name:'Zu diesem Zusammenhang fragen'}).click();
   assert((await article.locator('#project-followup').inputValue()).includes('Anforderungen'),'Missing topic');
   await article.locator('#project-followup').fill('');
   await output.locator('blockquote button').click();await page.getByRole('dialog').locator('mark').waitFor();
   await page.getByRole('button',{name:'Fertig',exact:true}).click();
  }
  if(format==='gaps'){await output.getByRole('button',{name:'Im Gespräch klären'}).click();assert((await article.locator('#project-followup').inputValue()).includes('Messung'),'Missing question');await article.locator('#project-followup').fill('');}
  if(format==='action_plan'){await output.getByRole('button',{name:'Aufgabe übernehmen'}).click();await output.getByRole('button',{name:'Projektaufgabe öffnen'}).waitFor();}
  if(format==='debate')await output.getByRole('heading',{name:'Gegenposition'}).waitFor();
  if(format==='living')await output.getByRole('button',{name:'Neue Fassung mit aktueller Auswahl'}).waitFor();
  if(format==='mindmap'){
   await output.getByRole('button',{name:'Anforderungen',exact:true}).click();await output.getByText('Erst Anforderungen klären.',{exact:true}).first().waitFor();
   await output.getByRole('button',{name:'Projektwissen',exact:true}).click();await output.getByRole('button',{name:'Zweig zuklappen',exact:true}).click();await page.waitForFunction(()=>document.querySelectorAll('.lpo-map-node').length===1);
   await output.getByRole('button',{name:'Zweig aufklappen',exact:true}).click();await page.waitForFunction(()=>document.querySelectorAll('.lpo-map-node').length===2);
   await output.getByRole('button',{name:'Vergrößern',exact:true}).click();await output.getByText('125%',{exact:true}).waitFor();
  }
  if(format==='flashcards'){
   await output.getByRole('button',{name:/Frage.*Was braucht die Planung/}).click();await output.getByRole('button',{name:'Gewusst',exact:true}).click();await output.getByText('Was folgt danach?',{exact:true}).waitFor();
   await output.getByRole('button',{name:/Frage.*Was folgt danach/}).click();await output.getByRole('button',{name:'Wiederholen',exact:true}).click();await output.getByRole('button',{name:'Nur wiederholen',exact:true}).click();
   assert(await output.getByText('Was folgt danach?',{exact:true}).isVisible(),'Repeat queue lost unlearned card');
  }
  if(format==='quiz'){
   await output.getByRole('radio').nth(1).check();await output.getByRole('button',{name:'Antwort prüfen',exact:true}).click();await output.getByText('Noch nicht richtig',{exact:true}).waitFor();
   await output.getByRole('button',{name:'Weiter',exact:true}).click();await output.getByRole('radio').nth(0).check();await output.getByRole('button',{name:'Antwort prüfen',exact:true}).click();await output.getByText('1/2 richtig',{exact:true}).waitFor();
   await output.getByRole('button',{name:'Quiz neu starten',exact:true}).click();assert(await output.getByRole('radio').nth(0).isChecked()===false,'Quiz did not reset');
  }
  if(format==='slides'){await output.getByRole('button',{name:'Weiter',exact:true}).click();await output.getByRole('heading',{name:'Die Entscheidung',exact:true}).waitFor();await output.getByText('Sprechernotizen',{exact:true}).click();await output.getByText('Wir klären zuerst die Anforderungen.',{exact:true}).first().waitFor();}
  if(format==='infographic')assert(await output.getByRole('img').evaluate(img=>img.complete&&img.naturalWidth>0),'Infographic did not render');
  if(format==='report')await output.getByRole('rowheader',{name:'Erfasster Befund'}).waitFor();
  if(format==='podcast'){await output.getByText('Transkript und Quellen',{exact:true}).click();await output.getByRole('heading',{name:'Mira'}).waitFor();await output.getByRole('heading',{name:'Kim'}).waitFor();}
  if(['audio','podcast'].includes(format))assert(await output.locator('audio[controls]').count()===1,'Audio player missing');
  if(format==='video')assert(await output.locator('video[controls]').count()===1,'Video player missing');
  if(!['audio','podcast','video'].includes(format))for(const theme of ['graphite','atelier','glass','midnight']){
   await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
   for(const width of [1440,390,320]){await page.setViewportSize({width,height:1000});assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),'Overflow '+format+' '+width);if(theme==='graphite'&&width===390){await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:'output/playwright/project-notebook/output-'+format+'-mobile.png',fullPage:true,animations:'disabled'});}}
   await page.setViewportSize({width:1440,height:1000});await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});await page.screenshot({path:'output/playwright/project-notebook/output-'+format+'-'+theme+'.png',fullPage:true,animations:'disabled'});
  }
  checked.push(format);await article.getByRole('button',{name:'Alle Ausarbeitungen',exact:true}).click();
 }
 assert(errors.length===0,'Runtime errors: '+errors.join('; '));return {passed:true,checked,backend:'mocked; independent native worker/export proof required',themes:4,widths:[1440,390,320]};
}
