async (page) => {
  const checks=[];
  const assert=(value,message)=>{if(!value)throw Error(message)};
  const sender=page.getByTestId('sender');
  async function fresh(){await page.goto('http://127.0.0.1:18683/tests/vault-remote.html');await page.getByRole('button',{name:'Mit Lumen Mobile entsperren',exact:true}).waitFor();}
  async function request(){await page.getByRole('button',{name:'Mit Lumen Mobile entsperren',exact:true}).click();await page.getByRole('button',{name:'Mit Face ID freigeben',exact:true}).waitFor();}
  for(const theme of ['glass','graphite','atelier','midnight']){
    await fresh();await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await request();
    const codes=await page.locator('.vault-verification').allTextContents();assert(codes.length===2&&codes[0]===codes[1],'verification mismatch');
    await page.screenshot({path:'ARTIFACT_ROOT/ui-'+theme+'.png',fullPage:true});
    await page.getByRole('button',{name:'Anfrage abbrechen',exact:true}).click();
    assert(await page.getByRole('button',{name:'Mit Lumen Mobile entsperren',exact:true}).isEnabled(),'cancel not retryable');
    checks.push(theme+':matching numbers and cancel');
  }
  await fresh();await request();await page.getByRole('button',{name:'Mit Face ID freigeben',exact:true}).click();
  await sender.getByRole('button',{name:'Synthetic entry Anmeldung',exact:true}).click();
  await sender.getByRole('heading',{name:'Synthetic entry',exact:true}).waitFor();
  const result=await page.evaluate(()=>window.remoteTest());assert(result.loads===1&&result.consumes===1&&result.state==='consumed','single authorization/consume failed');
  await page.screenshot({path:'ARTIFACT_ROOT/ui-unlocked-entry.png',fullPage:true});checks.push('one biometric load and consume; decrypted entry usable');
  await fresh();await sender.getByRole('textbox',{name:'Masterpassphrase',exact:true}).fill('synthetic remote vault password');
  await sender.getByRole('button',{name:'Entsperren',exact:true}).click();await sender.getByRole('button',{name:'Synthetic entry Anmeldung',exact:true}).waitFor();
  assert((await page.evaluate(()=>window.remoteTest())).loads===0,'master depends on phone');checks.push('master unlock independent of phone');
  for(const hidden of [false,true]){
    await fresh();await page.evaluate(()=>window.holdRemoteContent=true);await request();
    await page.getByRole('button',{name:'Mit Face ID freigeben',exact:true}).click();
    await page.waitForFunction(()=>window.remoteContentWaiting===true);
    if(hidden)await page.evaluate(()=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'));});
    else await page.getByRole('button',{name:'Anfrage abbrechen',exact:true}).click();
    await page.evaluate(()=>window.releaseRemoteContent());
    await page.getByRole('button',{name:'Mit Lumen Mobile entsperren',exact:true}).waitFor();
    assert(await sender.getByText('Im Browser entsperrt',{exact:true}).count()===0,'opened after abort');
    checks.push(hidden?'hidden during encrypted load stayed locked':'cancel during encrypted load stayed locked');
  }
  await fresh();await page.setViewportSize({width:390,height:844});await request();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'horizontal overflow');
  await page.screenshot({path:'ARTIFACT_ROOT/ui-narrow.png',fullPage:true});checks.push('390px no overflow');
  await page.evaluate(checks=>window.remoteChecks=checks,checks);
}
