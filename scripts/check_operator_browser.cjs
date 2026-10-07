// Uses a locally started host console; mutation is intercepted with synthetic data.
const {readFileSync} = require('node:fs');
const {execFileSync} = require('node:child_process');
const url = readFileSync('.runtime/operator.url','utf8').trim();
if (!/^http:\/\/127\.0\.0\.1:\d+\/#[-\w]+$/.test(url)) throw Error('Loopback console required');
const code = `async page => {
 await page.unrouteAll();
 await page.goto('about:blank');
 await page.addInitScript(()=>localStorage.setItem('lumen-operator-language','de'));
 await page.goto(${JSON.stringify(url)});
 await page.getByRole('heading',{name:'Dein Server. Gut versorgt.'}).waitFor();
 await page.getByLabel('Was möchtest du tun?').selectOption('update');
 await page.getByLabel('Archiv auf dem Host oder private HTTPS-Adresse').fill('/synthetic/release.tar');
 for(const width of [320,768,1440]) { await page.setViewportSize({width,height:1000}); if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)) throw Error('Overflow '+width); }
 await page.getByLabel('Sprache / Language').selectOption('en');
 await page.getByRole('heading',{name:'Your server. Well cared for.'}).waitFor();
 await page.getByLabel('What would you like to do?').selectOption('backup');
 await page.getByLabel('Restic repository',{exact:true}).fill('/synthetic/repository');
 await page.getByLabel('Backup password',{exact:true}).fill('SYNTHETIC CHECK PASSWORD');
 await page.getByLabel(/I have checked these details/).check();
 let submitted = null;
 await page.route('**/run', route => { submitted = route.request().postDataJSON(); return route.fulfill({status:202,json:{state:'running'}}); });
 await page.getByRole('button',{name:'Start operation'}).click();
 await page.waitForFunction(()=>document.querySelector('input[name=password]').value==='');
 if(!submitted || submitted.action!=='backup' || submitted.password!=='SYNTHETIC CHECK PASSWORD') throw Error('Operation values missing');
 if(page.url().includes('#'))throw Error('Token remained in visible URL');
 await page.screenshot({path:'output/playwright/operator-console-en.png',fullPage:true});
 return 'PASS: host console DE/EN, operation fields, synthetic submit, secret clearing, token removal and 320/768/1440 widths.';
}`;
let output;
try { output = execFileSync('/bin/bash',[process.env.LUMEN_PLAYWRIGHT_CLI,'--session',process.env.LUMEN_PLAYWRIGHT_SESSION || 'lumen-platform','run-code',code],{encoding:'utf8'}); }
catch(error) { console.error(String(error.stdout || 'Browser check failed').split('### Ran Playwright code')[0]); process.exit(1); }
if(output.includes('### Error')) throw Error(output.split('### Ran Playwright code')[0]);
console.log(output.split('### Ran Playwright code')[0]);
