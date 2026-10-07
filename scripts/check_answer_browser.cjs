// Run against Vite using the same CLI browser as other UI checks.
const {execFileSync}=require('node:child_process');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI,origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
const code=String.raw`async page => {
  await page.goto('ORIGIN/checks/answer.html');
  await page.getByRole('checkbox',{name:'Prüfen',exact:true}).check();
  await page.evaluate(()=>window.appendAnswer());
  if(!await page.getByRole('checkbox',{name:'Prüfen',exact:true}).isChecked()) throw Error('Check lost during streaming');
  await page.setViewportSize({width:390,height:900});
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)) throw Error('Mobile overflow');
  await page.evaluate(()=>window.renderAnswer('other'));
  await page.waitForFunction(()=>!document.querySelector('input[type=checkbox]').checked);
  await page.setViewportSize({width:1280,height:1000});
  await page.screenshot({path:'/tmp/lumen-answer-wide.png'});
  return {checks:'passed', rows:await page.locator('tbody tr').count()};
}
`;
process.stdout.write(execFileSync('bash',[cli,'-s=lumen-followthrough','run-code',code.replaceAll('ORIGIN',origin)],{encoding:'utf8'}));
