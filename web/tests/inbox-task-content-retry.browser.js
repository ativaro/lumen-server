async tab=>{
 const p=tab.playwright,assert=(v,m)=>{if(!v)throw Error(m);};
 await tab.goto('http://127.0.0.1:18670/tests/inbox-tasks.html?delay=100&content-failure=1');
 await p.getByRole('button',{name:'Angebot prüfen Offen · 2026-11-06',exact:true}).click();
 await p.getByRole('alert').filter({hasText:'Inhalt vorübergehend nicht verfügbar.'}).waitFor({state:'visible',timeout:2000});
 assert(!await p.getByText('Aufgabeninhalt wird geladen …',{exact:true}).isVisible(),'Failed request stays in loading state');
 await p.getByRole('button',{name:'Erneut laden',exact:true}).click();
 await p.getByText('Die Rückmeldung ist bis Freitag nötig.',{exact:true}).waitFor({state:'visible',timeout:2000});
 assert(!await p.getByRole('alert').isVisible(),'Successful retry did not clear error');
 return {failed_request_visible:true,retry_without_reload:true};
}
