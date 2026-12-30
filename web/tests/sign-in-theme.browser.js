async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 // The real start page with a replaced server: what a person sees before anything else must be readable in every theme.
 let ready=true;
 await page.route(url=>url.pathname.startsWith('/api/'),route=>new URL(route.request().url()).pathname==='/api/status'
  ?route.fulfill({json:{ready}}):route.fulfill({status:401,json:{detail:'Anmeldung erforderlich.'}}));
 await page.emulateMedia({reducedMotion:'reduce'});
 // Contrast of each text against what lies behind it (WCAG AA: 4.5). A picture behind the text cannot be measured,
 // so text on it has to be light, and the form may not have one behind it at all.
 const measure=(selectors,picture)=>page.evaluate(([selectors,picture])=>{
  const channels=value=>value.match(/[\d.]+/g).map(Number);
  const light=([r,g,b])=>[r,g,b].map(v=>{v/=255;return v<=.03928?v/12.92:((v+.055)/1.055)**2.4;})
   .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
  return selectors.flatMap(selector=>{
   const element=document.querySelector(selector);
   if(!element)return [`${selector}: missing`];
   const text=light(channels(getComputedStyle(element).color));
   if(picture)return text>.5?[]:[`${selector}: dark text on the picture`];
   // The first background that is not see-through is what the eye compares with.
   let fill;
   for(let behind=element;behind&&fill===undefined;behind=behind.parentElement){
    const style=getComputedStyle(behind);
    // A select field's own arrow sits in the room beside its words, not behind them.
    const arrow=behind.matches('select')&&parseFloat(style.paddingRight)>=24&&style.backgroundSize.startsWith('5px 5px')&&style.backgroundRepeat.startsWith('no-repeat');
    if(style.backgroundImage!=='none'&&!arrow)return [`${selector}: a picture or gradient lies behind it`];
    const colour=channels(style.backgroundColor);
    if(colour.length<4||colour[3]>0)fill=light(colour);
   }
   const ratio=(Math.max(text,fill)+.05)/(Math.min(text,fill)+.05);
   return ratio>=4.5?[]:[`${selector}: contrast ${ratio.toFixed(2)}`];
  });
 },[selectors,picture]);
 const form=['.auth-form .eyebrow','.auth-form h2','.auth-form > p','.auth-form label','.auth-form input[name=email]',
  '.auth-form button.primary','.language-switch','.auth-form footer'];
 const problems=[];
 for(const theme of ['glass','graphite','atelier','midnight']){
  await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
  ready=true;await page.goto(origin+'/?sign-in-'+theme);
  await page.getByRole('button',{name:'Anmelden'}).and(page.locator(':enabled')).waitFor();
  problems.push(...(await measure([...form,'.auth-form .text-button'],false)).map(p=>`${theme} sign-in ${p}`));
  problems.push(...(await measure(['.auth-story .eyebrow','.auth-story h1','.auth-story p'],true)).map(p=>`${theme} sign-in ${p}`));
  // "Konto erstellen" of an invitation stands on the same page.
  await page.getByRole('button',{name:'Ich habe eine Einladung'}).click();
  await page.getByRole('button',{name:'Konto erstellen'}).waitFor();
  problems.push(...(await measure(['.auth-form button.primary','.auth-form small'],false)).map(p=>`${theme} invitation ${p}`));
  ready=false;await page.goto(origin+'/?setup-'+theme);
  await page.getByRole('heading',{name:'Dein Administratorkonto'}).waitFor();
  problems.push(...(await measure([...form,'.auth-story .eyebrow','.auth-story h1','.auth-story p'],false)).map(p=>`${theme} setup ${p}`));
 }
 if(problems.length)throw Error(problems.join('\n'));
 return 'sign-in, invitation and setup readable in four themes';
}
