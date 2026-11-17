// Browser fixtures stay on loopback; native pytest scenarios cover actual persistence and RLS.
const {spawnSync}=require('node:child_process');
const {writeFileSync}=require('node:fs');
const {resolve}=require('node:path');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI,origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli||!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
const session=process.env.LUMEN_PROJECT_BROWSER_SESSION||'lumen-collections-impl';
const files=['project-notebook.browser.js','project-management.browser.js','project-navigation.browser.js'];
const logs=[];
const navigation=spawnSync('/bin/bash',[cli,'--session',session,'goto',origin],{encoding:'utf8'});
if(navigation.status!==0)throw Error(navigation.stdout+navigation.stderr);
for(const file of files){
 const run=spawnSync('/bin/bash',[cli,'--session',session,'run-code','--filename',resolve(__dirname,'../web/tests',file)],{encoding:'utf8'});
 const output=run.stdout+run.stderr;logs.push(file+'\n'+output);
 writeFileSync(process.env.LUMEN_PROJECT_BROWSER_LOG||'/tmp/lumen-project-collections-browser.log',logs.join('\n'));
 if(run.status!==0||output.includes('### Error'))throw Error(file+' failed: '+output.slice(-3000));
 console.log(file+': passed');
}
