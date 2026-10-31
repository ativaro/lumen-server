import assert from 'node:assert/strict';
import { PhotoThumbnailCache } from '../src/photo-thumbnail-cache.ts';

const original=globalThis.fetch;
const id=(n:number)=>'00000000-0000-4000-8000-'+String(n).padStart(12,'0');
const url=(n:number)=>'/api/photos/'+id(n)+'/thumbnail?v=one';
const signal=()=>new AbortController().signal;
const wire=(ids:string[])=>ids.flatMap(id=>[
 JSON.stringify({id,mime:'image/jpeg',data:btoa('first'),done:false}),
 JSON.stringify({id,mime:'image/jpeg',data:btoa('last'),done:true})
]).join('\n')+'\n';
let calls=0;
try {
 globalThis.fetch=async input=>{
  calls++;
  const ids=new URL(String(input),'https://test.invalid').searchParams.getAll('ids');
  assert(ids.length<=32);
  return new Response(wire(ids),{headers:{'Content-Type':'application/x-ndjson'}});
 };
 const cache=new PhotoThumbnailCache();
 const images=await Promise.all(Array.from({length:112},(_,i)=>cache.load(url(i),signal())));
 assert.equal(calls,4,'112 simultaneous thumbnails use four bounded batches');
 assert(images.every(x=>x.type==='image/jpeg'));
 assert.equal(await images[0].text(),'firstlast');
 await cache.load(url(0),signal());assert.equal(calls,4,'Return scrolling reuses the assembled image');

 globalThis.fetch=async input=>{
  const ids=new URL(String(input),'https://test.invalid').searchParams.getAll('ids');
  const all=wire(ids);
  return new Response(new ReadableStream({start(c){const bytes=new TextEncoder().encode(all);for(let i=0;i<bytes.length;i+=13)c.enqueue(bytes.slice(i,i+13));c.close();}}));
 };
 const split=new PhotoThumbnailCache();
 assert.equal(await (await split.load(url(200),signal())).text(),'firstlast','JSON lines may cross network chunks');

 globalThis.fetch=async ()=>new Response(JSON.stringify({id:id(201),mime:'image/jpeg',data:btoa('unfinished'),done:false})+'\n');
 await assert.rejects(new PhotoThumbnailCache().load(url(201),signal()),/Incomplete/);
 globalThis.fetch=async ()=>new Response(JSON.stringify({id:id(999),mime:'image/jpeg',data:btoa('wrong'),done:true})+'\n');
 await assert.rejects(new PhotoThumbnailCache().load(url(202),signal()),/Unexpected/);
 globalThis.fetch=async ()=>new Response(JSON.stringify({id:id(203),status:403})+'\n');
 await assert.rejects(new PhotoThumbnailCache().load(url(203),signal()),{status:403});


 for (const status of [404,413,429]) {
  globalThis.fetch=async input=>String(input).includes('/thumbnails?')
   ?new Response('{}',{status})
   :new Response(new Blob(['fallback'],{type:'image/jpeg'}));
  assert.equal(await (await new PhotoThumbnailCache().load(url(210+status),signal())).text(),'fallback');
 }
 const binary=new Uint8Array(100000);for(let i=0;i<binary.length;i++)binary[i]=i%256;
 globalThis.fetch=async()=>new Response([binary.slice(0,95000),binary.slice(95000)].map((bytes,index)=>JSON.stringify({
  id:id(207),mime:'image/jpeg',data:Buffer.from(bytes).toString('base64'),done:index===1
 })).join('\n')+'\n');
 assert.deepEqual(new Uint8Array(await (await new PhotoThumbnailCache().load(url(207),signal())).arrayBuffer()),binary);
 let batchSignal:AbortSignal|undefined,finish!:(response:Response)=>void;
 globalThis.fetch=async (_input,options)=>{
  batchSignal=options?.signal??undefined;
  return new Promise((resolve,reject)=>{finish=resolve;batchSignal?.addEventListener('abort',()=>reject(batchSignal?.reason),{once:true});});
 };
 const cancelling=new PhotoThumbnailCache(), a=new AbortController(),b=new AbortController();
 const first=cancelling.load(url(204),a.signal),second=cancelling.load(url(205),b.signal);
 await new Promise(resolve=>setTimeout(resolve,0));
 a.abort();await assert.rejects(first,{name:'AbortError'});
 assert(!batchSignal?.aborted,'One recycled tile must not cancel the other visible tile');
 finish(new Response(wire([id(204),id(205)])));
 await second;assert.equal(cancelling.read(url(204)),undefined);
 assert(cancelling.read(url(205)));

 const clear=new PhotoThumbnailCache();
 const stale=clear.load(url(206),signal());
 await new Promise(resolve=>setTimeout(resolve,0));clear.clear();
 await assert.rejects(stale,{name:'AbortError'});
 assert(batchSignal?.aborted);assert.equal(clear.read(url(206)),undefined);
 console.log('PASS: batching, framing, partial/error responses, scrolling and cancellation');
} finally {globalThis.fetch=original;}
