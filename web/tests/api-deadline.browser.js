async page => {
 const origin=new URL(page.url()).origin;
 await page.goto('about:blank');await page.unrouteAll({behavior:'wait'});
 await page.goto(origin+'/tests/api-deadline.html');await page.waitForFunction(()=>!!window.__api);
 return page.evaluate(async()=>{
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const busy='Der Dienst ist vorübergehend nicht verfügbar.', soon={'retry-after':'1'};
  let busyCalls=0;
  window.fetch=async()=>++busyCalls===1?Response.json({detail:busy},{status:503,headers:soon}):Response.json({ok:true});
  assert((await window.__api('/busy-once')).ok===true&&busyCalls===2,'Transient read fence was treated as failure');
  for(const [path,method,detail,status,expected,headers] of [['/busy-write','POST',busy,503,1,soon],['/busy-denied','GET','Revoked',403,1,soon],['/busy-provider','GET','Provider unavailable',503,1],['/busy-persistent','GET',busy,503,4,soon],['/busy-maintenance','GET',busy,503,1,{'retry-after':'30'}]]){
   busyCalls=0;window.fetch=async()=>{busyCalls++;return Response.json({detail},{status,headers});};
   await window.__api(path,method==='POST'?{idempotency_key:'no-replay'}:undefined,method).then(()=>{throw Error('Expected rejection');},error=>assert(error.status===status,'Read guard status changed'));
   assert(busyCalls===expected,'Incorrect retry boundary: '+path);
  }
  busyCalls=0;const busyAbort=new AbortController();
  window.fetch=async()=>{busyCalls++;queueMicrotask(()=>busyAbort.abort());return Response.json({detail:busy},{status:503,headers:soon});};
  await window.__api('/busy-abort',undefined,undefined,busyAbort.signal).then(()=>{throw Error('Abort lost');},()=>{});
  assert(busyCalls===1,'Aborted guard was retried');
  const timers=new Map();let serial=0;const calls=[];
  window.setTimeout=(fn,delay)=>{timers.set(++serial,{fn,delay});return serial;};window.clearTimeout=id=>timers.delete(id);
  window.fetch=(url,options)=>{
   calls.push({url,method:options.method,signal:options.signal,headers:options.headers});
   if(url.endsWith('/success'))return Promise.resolve(Response.json({ok:true}));
   if(url.endsWith('/denied'))return Promise.resolve(Response.json({detail:'Denied'},{status:403}));
   if(url.endsWith('/body'))return Promise.resolve({ok:true,status:200,json:()=>new Promise(()=>{})});
   return new Promise(()=>{}); // Deliberately ignores abort; the public promise must still settle.
  };
  const expire=async expected=>{await Promise.resolve();await Promise.resolve();assert([...timers.values()].some(t=>t.delay===expected),'Missing finite deadline');for(const t of [...timers.values()])if(t.delay===expected)t.fn();};
  for(const path of ['/hang','/body']){
   const result=window.__api(path).then(()=>null,error=>error);
   await expire(30000);const error=await result;
   assert(error?.name==='TimeoutError','Unbounded '+path);assert(timers.size===0,'Deadline timer leaked');
  }
  const write=window.__api('/write',{idempotency_key:'same-key'}).then(()=>null,error=>error);
  await expire(30000);assert((await write)?.name==='TimeoutError','Write stayed pending');
  assert(calls.filter(c=>c.url.endsWith('/write')).length===1,'Timed-out write was replayed');
  const controller=new AbortController(), cancelled=window.__api('/cancel',undefined,undefined,controller.signal).then(()=>null,error=>error);
  await Promise.resolve();controller.abort();assert((await cancelled)?.name==='AbortError','Caller cancellation lost');
  const already=new AbortController();already.abort();const before=calls.length;
  await window.__api('/pre-aborted',undefined,undefined,already.signal).then(()=>{throw Error('Pre-abort succeeded');},()=>{});
  await window.__api('/pre-aborted-write',{idempotency_key:'not-sent'},undefined,already.signal).then(()=>{throw Error('Pre-aborted write succeeded');},()=>{});
  assert(calls.length===before,'Pre-aborted request reached fetch');
  assert((await window.__api('/success')).ok===true&&timers.size===0,'Successful request failed or leaked its deadline');
  await window.__api('/denied').then(()=>{throw Error('Authority error lost');},error=>assert(error.status===403,'403 was changed'));
  // The one explicit option: no clock of its own (the server and the caller's signal end it), and nothing else changes.
 const stop=new AbortController(),untimed=window.__api('/untimed',{idempotency_key:'once'},'POST',stop.signal,{untimed:true}).then(()=>null,error=>error);
 const untimedRead=window.__api('/untimed-read',undefined,undefined,stop.signal,{untimed:true}).then(()=>null,error=>error);
 await Promise.resolve();await Promise.resolve();
 assert(timers.size===0,'An untimed request set a clock');
 stop.abort();assert((await untimed)?.name==='AbortError'&&(await untimedRead)?.name==='AbortError','The caller could not end an untimed request');
 assert((await window.__api('/success',{x:1},'POST',undefined,{untimed:true})).ok===true&&timers.size===0,'An untimed request lost its answer or leaked a clock');
 await window.__api('/denied',{x:1},'POST',undefined,{untimed:true}).then(()=>{throw Error('Untimed refusal lost');},error=>assert(error.status===403,'Untimed 403 was changed'));
 const timed=window.__api('/still-timed',{x:1}).then(()=>null,error=>error);await expire(30000);assert((await timed)?.name==='TimeoutError','Default requests lost their clock');
 const form=new FormData();form.append('file',new Blob(['x']),'synthetic.txt');
  const transfer=window.__api('/upload',form).then(()=>null,error=>error);await expire(180000);
  assert((await transfer)?.name==='TimeoutError','Transfer lacks finite timeout');
  assert(calls.every(c=>c.headers['X-Lumen-CSRF']==='synthetic-csrf'),'CSRF binding changed');
  assert(timers.size===0,'Request cleanup leaked timers');
  return {passed:true,untimedOption:true,fetchDeadline:true,bodyDeadline:true,noMutationReplay:true,callerAbort:true,preAbort:true,finiteTransferDeadline:true,csrfRetained:true};
 });
}
