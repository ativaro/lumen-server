async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const rows=Array.from({length:14},(_,i)=>({id:'50000000-0000-4000-8000-'+String(i+1).padStart(12,'0'),can_write:true,title:i?'Besprechung '+i:'test',body:'test\n\nEigene Notiz',tags:[],revision:1,confirmed:true,kind:'note',collection:'',ai_allowed:false,ai_override:false,updated:'2026-10-21T10:00:00Z'}));
  await page.unroute('**/api/**');
  await page.route('**/api/**',route=>{const path=new URL(route.request().url()).pathname;
    if(path==='/api/me')return route.fulfill({json:{user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen Prüfung',admin:false,csrf:'synthetic',desktop_app:'notes',capabilities:['notes']},can_create:true}});
    if(path==='/api/documents')return route.fulfill({json:rows});
    if(path==='/api/note-collections'||path==='/api/knowledge-permissions'||path.endsWith('/connections'))return route.fulfill({json:[]});
    return route.fulfill({status:403,json:{detail:'Unexpected route in Notes fixture'}});
  });
  await page.goto(origin+'/?app=note&presentation=desktop');
  await page.locator('.knowledge-note-list .doc-row.active').waitFor();
  const checks=[];
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [390,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    const gap=await page.locator('.knowledge-note-list .doc-row.active').evaluate(node=>{const parent=node.closest('.knowledge-notes').getBoundingClientRect(),row=node.getBoundingClientRect();return{left:row.left-parent.left,right:parent.right-row.right};});
    if(gap.right<8||Math.abs(gap.left-gap.right)>2)throw Error('Unequal Notes inset '+JSON.stringify({theme,width,gap}));
    const path='output/playwright/notes-inset/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});checks.push({theme,width,gap,path});
  }
  return {passed:true,apiMocked:true,checks};
}
