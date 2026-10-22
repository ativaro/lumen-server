async (page) => {
  const checks=[],base='http://127.0.0.1:18684/tests/vault-use.html',remote='http://127.0.0.1:18689/tests/remote-mcp.html';
  const assert=(ok,message)=>{if(!ok)throw Error(message);};
  const status=()=>page.evaluate(()=>window.useFixture.status());
  const fresh=async(mode='assistant')=>{await page.goto(base+'?mode='+mode+'&ready=1&mcp=1');await page.getByRole('heading',{name:'Lumen Synthetic MCP',exact:true}).waitFor();};
  await fresh();
  assert((await status()).secretReads===0,'review read credentials without approval');
  for(const width of [1120,390,320]) {
    await page.setViewportSize({width,height:980});
    for(const theme of ['glass','graphite','atelier','midnight']) {
      await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.evaluate(()=>document.fonts.ready);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'consent horizontal overflow');
      assert(await page.getByText('Die Freigabe gilt für diese Anmeldesitzung, höchstens eine Stunde. Sie bleibt beim Sperren des Tresors aktiv.',{exact:true}).isVisible(),'session/relock terms absent');
      assert(await page.getByText('Du erlaubst Lumen alle MCP-Werkzeuge dieses Dienstes für deine persönlichen Aufträge, einschließlich Änderungen.',{exact:true}).isVisible(),'write authority absent');
      await page.screenshot({path:'ARTIFACT_ROOT/mcp-consent-'+theme+'-'+width+'.png',fullPage:true,animations:'disabled'});
    }
  }
  checks.push('Panorama consent in four themes at1120/390/320: honest all-tools/write/session/relock boundaries, no overflow');
  await page.getByRole('button',{name:'Für diese Sitzung freigeben',exact:true}).click();
  await page.waitForFunction(()=>window.useFixture.status().approve===1);
  let state=await status();assert(state.secretReads===1&&state.cleared&&state.envelopeValid,'MCP envelope or clearing failed');
  assert(state.workerArgs.length===3&&state.workerArgs[1]==='https://synthetic-mcp.invalid'&&state.workerArgs[2]==='/mcp','worker target arguments changed');
  assert(!await page.locator('body').textContent().then(t=>t.includes('synthetic-mcp-secret')||t.includes('token_secret')),'credential exposed in DOM');
  checks.push('one explicit button releases exact MCP endpoint/token envelope once; temporary fields cleared');
  await page.evaluate(()=>window.useFixture.patch({state:'completed',grant_expires:new Date(Date.now()+60000).toISOString()}));
  await page.getByText(/^Für diese Sitzung freigegeben ·/).waitFor({timeout:7000});
  await page.evaluate(()=>window.useFixture.failMetadata(true));
  await page.getByText('Status nicht verfügbar',{exact:true}).waitFor({timeout:7000});
  assert(await page.getByText(/^Für diese Sitzung freigegeben ·/).count()===0,'failed request polling retained active grant claim');
  await page.evaluate(()=>{window.useFixture.failMetadata(false);window.useFixture.patch({grant_expires:null});});
  await page.getByText('Freigabe beendet – Verbindung bleibt gespeichert',{exact:true}).waitFor({timeout:7000});
  checks.push('completed MCP receipt uses fresh grant metadata; failed polling says unknown, later revocation says ended');
  for(const change of [{revision:1},{connection_id:'f10a2026-1022-4000-8000-000000000040'},{path:'/other'}]) {
    await fresh();await page.evaluate(change=>window.useFixture.fresh({action:{kind:'mcp',title:'Lumen Synthetic MCP',path:'/mcp',connection_id:'f10a2026-1022-4000-8000-000000000029',revision:0,...change}}),change);
    await page.getByRole('button',{name:'Für diese Sitzung freigeben',exact:true}).click();await page.getByRole('alert').waitFor();
    state=await status();assert(state.secretReads===0&&state.approve===0,'renewal revision/connection/path change released credentials');
  }
  checks.push('fresh request pins connection ID, revision and path before crypto release');
  await fresh();await page.evaluate(()=>{window.useFixture.patch({origin:'http://synthetic-mcp.invalid'});window.useFixture.render();});
  await page.getByRole('alert').waitFor();assert(await page.getByRole('button',{name:'Für diese Sitzung freigeben',exact:true}).isDisabled(),'HTTP MCP approval enabled');
  assert((await status()).secretReads===0,'HTTP MCP extracted token');
  await page.goto(base+'?mode=native&ready=1&mcp=1&shared=1');
  await page.getByText('MCP-Freigaben sind derzeit nur aus deinem persönlichen Tresor möglich.',{exact:true}).waitFor();
  state=await status();assert(state.loads===0&&state.versions===0&&state.approve===0,'shared MCP opened native Vault');
  checks.push('HTTP and shared MCP are rejected before credential/native-unlock access');
  await page.goto(base+'?mode=assistant&ready=1&mcp=1&fail=1');
  await page.getByRole('button',{name:'Für diese Sitzung freigeben',exact:true}).click();await page.getByText('Synthetic approval declined.',{exact:true}).waitFor();
  state=await status();assert(state.approve===1&&state.cleared,'failed approval retained temporary credentials');
  checks.push('server rejection clears temporary credential fields too');
  await fresh('native');await page.getByRole('button',{name:'Mit Face ID oder Touch ID entsperren',exact:true}).click();
  await page.getByText('Im Browser entsperrt',{exact:true}).waitFor();assert((await status()).approve===0,'FaceID implicitly approved MCP');
  await page.getByRole('button',{name:'Für diese Sitzung freigeben',exact:true}).click();await page.waitForFunction(()=>window.useFixture.status().approve===1);
  assert((await status()).envelopeValid,'real crypto worker did not construct approved endpoint');
  await page.evaluate(()=>{window.useFixture.patch({state:'completed',grant_expires:new Date(Date.now()+60000).toISOString()});window.useFixture.render();});
  await page.getByText(/^Für diese Sitzung freigegeben ·/).waitFor();
  await page.evaluate(()=>{window.useFixture.patch({grant_expires:null});window.useFixture.render();});
  await page.getByText('Freigabe beendet – Verbindung bleibt gespeichert',{exact:true}).waitFor();
  checks.push('actual native bridge unlock and real crypto worker followed by separate explicit MCP consent');
  await page.goto(remote+'?vault=1');await page.getByText('Lumen Vault MCP',{exact:true}).waitFor();
  assert(await page.getByRole('button',{name:'Bearbeiten',exact:true}).count()===0,'Vault reference allowed stored secret edit');
  assert(await page.locator('input[type=password]').count()===0,'Vault source showed credential inputs');
  for(const width of [1120,390,320]) {
    await page.setViewportSize({width,height:980});
    for(const theme of ['glass','graphite','atelier','midnight']) {
      await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);await page.evaluate(()=>document.fonts.ready);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'connection list horizontal overflow');
      await page.screenshot({path:'ARTIFACT_ROOT/mcp-vault-source-'+theme+'-'+width+'.png',fullPage:true,animations:'disabled'});
    }
  }
  await page.getByRole('button',{name:'Freigabe beenden',exact:true}).click();
  await page.getByRole('button',{name:'Erneut freigeben',exact:true}).waitFor();
  let remoteState=await page.evaluate(()=>window.remoteFixture.status());assert(remoteState.grants===1&&remoteState.rows.length===1,'revoke removed durable Vault reference');
  await page.getByRole('button',{name:'Erneut freigeben',exact:true}).click();await page.getByRole('link',{name:'Lumen Vault öffnen',exact:true}).waitFor();
  remoteState=await page.evaluate(()=>window.remoteFixture.status());assert(remoteState.renewals===1&&remoteState.storedWrites===0,'renew attempted stored credentials save');
  for(const theme of ['glass','graphite','atelier','midnight']) {
    await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'renewal horizontal overflow');
    await page.screenshot({path:'ARTIFACT_ROOT/mcp-renew-'+theme+'-320.png',fullPage:true,animations:'disabled'});
  }
  checks.push('Vault source redacted/read-only; session revoke retains reference; renew creates approval request without credential save');
  await page.goto(remote+'?vault=1&short=1');await page.getByRole('button',{name:'Freigabe beenden',exact:true}).waitFor();
  await page.getByRole('button',{name:'Erneut freigeben',exact:true}).waitFor({timeout:6000});
  assert(await page.getByRole('button',{name:'Freigabe beenden',exact:true}).count()===0,'expired grant remained active');
  checks.push('elapsed grant expires locally without manual refresh or false connected state');
  await page.goto(remote+'?vault=1');await page.getByRole('button',{name:'Freigabe beenden',exact:true}).waitFor();
  await page.evaluate(()=>window.remoteFixture.failMetadata(true));
  await page.getByText('Status nicht verfügbar',{exact:true}).waitFor({timeout:7000});
  assert(await page.getByText(/^Für diese Sitzung freigegeben/).count()===0,'failed connection polling retained active grant claim');
  await page.evaluate(()=>{window.remoteFixture.failMetadata(false);window.remoteFixture.externalRevoke();});
  await page.getByRole('button',{name:'Erneut freigeben',exact:true}).waitFor({timeout:7000});
  checks.push('connection metadata polling sees external revoke and displays unknown on failure, never stale active');
  return checks;
}
