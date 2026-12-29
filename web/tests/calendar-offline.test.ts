import assert from 'node:assert/strict';
import {reopened,syncOfflineCalendar} from '../src/calendar-offline-sync.ts';
import type {OfflineCalendarDraft} from '../src/calendar-offline-sync.ts';
const event={id:'event',calendar_id:'calendar',title:'Synthetic',description:'Private original\n\nkept',location:'',start:'2026-11-01T10:00:00+01:00',end:'2026-11-01T11:00:00+01:00',revision:3,repeat:'none' as const,timezone:'Europe/Zurich'};
const calendar={id:'calendar',title:'Own',owner_name:'Synthetic',role:'owner' as const,revision:1,source:'native' as const};
const draft:OfflineCalendarDraft={id:'stable-proposal',calendar,event:{...event,title:'Local edit'},original:event,updated:1,submitted:false};
const manifest={user:'owner',accounts:[],created:1};let owner='owner',role='owner',revision=3;const calls:{path:string;body?:any;method?:string}[]=[];
let lose=false;
const request=async<T>(path:string,body?:any,method?:string):Promise<T>=>{calls.push({path,body,method});if(body&&lose){lose=false;throw Error('lost answer');}return (path==='/me'?{user:{id:owner,csrf:'synthetic'}}:path==='/calendar/overview'?[{...calendar,role}]:body?{id:method==='PUT'?event.id:body.id,revision:4}:{...event,revision}) as T;};
// Lumen's own calendar is saved directly and revision-checked; the same draft sent again is the same request.
lose=true;await assert.rejects(syncOfflineCalendar(manifest,draft,request,()=>{}),/lost answer/);const first=calls.at(-1);revision=4;
assert.equal((await syncOfflineCalendar(manifest,draft,request,()=>{})).id,draft.id);assert.deepEqual(calls.at(-1),first);
assert.equal(first?.path,'/calendar/local/calendar/events/event');assert.equal(first?.method,'PUT');assert.equal(first?.body.revision,3);
await syncOfflineCalendar(manifest,{...draft,original:null},request,()=>{});assert.equal(calls.at(-1)?.path,'/calendar/local/calendar/events');assert.equal(calls.at(-1)?.method,'POST');assert.equal(calls.at(-1)?.body.id,draft.id);
assert.equal(calls.some(value=>/approve|send|proposals/.test(value.path)),false);
for(const failure of ['owner','role']){owner=failure==='owner'?'other':'owner';role=failure==='role'?'reader':'owner';calls.length=0;await assert.rejects(syncOfflineCalendar(manifest,draft,request,()=>{}));assert.equal(calls.filter(value=>value.body).length,0);}
owner='owner';role='owner';revision=3;const series={...draft,original:{...event,repeat:'weekly' as const}};await assert.rejects(syncOfflineCalendar(manifest,series,request,()=>{}));
console.log('Offline calendar identity, current role and direct, repeatable saving passed.');
// An older page sent a draft of Lumen's own calendar to a review that is gone: it is open again, with the same id.
const older={...draft,submitted:true,proposal:draft.id};
assert.deepEqual(reopened(older),{...draft,submitted:false,proposal:undefined});
for(const kept of [{...draft,submitted:true,saved:true},{...draft,submitted:true},{...older,calendar:{...calendar,source:'google' as const,account_id:'connected'}}])assert.equal(reopened(kept),kept);
const external={...calendar,source:'google' as const,account_id:'connected'},original={...event,external:{account_id:'connected',collection:'actual-calendar',path:'actual-event',etag:'"old"'}};
const remote={...draft,calendar:external,original,event:{...original,title:'Local provider edit'}};
let etag='"new"';calls.length=0;
const provider=async<T>(path:string,body?:any,method?:string):Promise<T>=>{calls.push({path,body,method});return (path==='/me'?{user:{id:'owner',csrf:'synthetic'}}:path==='/calendar/overview'?[external]:path.includes('/proposals')?{id:draft.id,state:'pending'}:{...original,external:{...original.external,etag}}) as T;};
await assert.rejects(syncOfflineCalendar(manifest,remote,provider,()=>{}));assert.equal(calls.filter(row=>row.body).length,0);
etag='"old"';await syncOfflineCalendar(manifest,remote,provider,()=>{});assert.equal(calls.at(-1)?.body.etag,'"old"');assert.equal(calls.at(-1)?.body.path,'actual-event');
console.log('Provider source/ETag conflicts retain local contents and never approve.');
