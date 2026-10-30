import assert from 'node:assert/strict';
import {offlineKey,offlineOwner,sealOffline,openOffline,OFFLINE_LIMIT} from '../src/inbox-offline-crypto.ts';
import {syncOfflineDraft} from '../src/inbox-offline-sync.ts';
import type {OfflineDraft} from '../src/inbox-offline-store.ts';
const salt=crypto.getRandomValues(new Uint8Array(16)),owner=await offlineOwner('user','https://example.test');
const key=await offlineKey('Only synthetic passphrase',salt);assert.equal(key.extractable,false);
const source={body:'Private synthetic mail',tokenNeverStored:true},sealed=await sealOffline(key,owner,'draft:one',source);
assert.deepEqual(await openOffline(key,owner,'draft:one',sealed),source);
const second=await sealOffline(key,owner,'draft:one',source);assert.notDeepEqual(sealed.iv,second.iv);
for(const [user,id] of [['other','draft:one'],[owner,'draft:two']])await assert.rejects(openOffline(key,user,id,sealed));
const bad={...sealed,ciphertext:sealed.ciphertext.slice(0)};new Uint8Array(bad.ciphertext)[0]^=1;await assert.rejects(openOffline(key,owner,'draft:one',bad));
await assert.rejects(openOffline(await offlineKey('A wrong synthetic phrase',salt),owner,'draft:one',sealed));
await assert.rejects(offlineKey('short',salt));await assert.rejects(offlineKey('x'.repeat(1025),salt));await assert.rejects(offlineKey('Only synthetic passphrase',new Uint8Array(15)));await assert.rejects(sealOffline(key,owner,'large','x'.repeat(OFFLINE_LIMIT)));
const forwarded={reference_id:'source',subject:'Offer',sender:'sender@example.test',to:'own@example.test',sent:'2026-10-30',body:'Original',body_html:'<table><tr><td>Original</td></tr></table>',external_images:[],truncated:false};
const forwardedDraft={payload:{id:'forward',account_id:'account',source_id:'source',forward:true,recipients:[],cc:[],bcc:[],subject:'Offer',body:'Comment'},forwarded,base:1,pending:true,attachments:0,updated:1};
assert.deepEqual(await openOffline(key,owner,'draft:forward',await sealOffline(key,owner,'draft:forward',forwardedDraft)),forwardedDraft);
const manifest={user:'user',accounts:[{id:'account',title:'Synthetic',address:'own@example.test'}],created:1};
const draft:OfflineDraft={payload:{id:'draft',account_id:'account',recipients:[],cc:[],bcc:[],subject:'Test',body:'Unsent'},base:0,pending:true,attachments:0,updated:1};
let calls:{path:string;method?:string;body?:any}[]=[],user='user',accounts=['account'],revision=3,state='pending';
const request=async<T>(path:string,body?:any,method?:string):Promise<T>=>{calls.push({path,body,method});return (path==='/me'?{user:{id:user,csrf:'synthetic-csrf'}}:path==='/inbox/accounts'?accounts.map(id=>({id})):method?{...draft.payload,revision:revision+1,state}: {...draft.payload,revision,state}) as T;};
const auth:string[]=[];
await syncOfflineDraft(manifest,draft,request,value=>auth.push(value));assert.equal(auth[0],'synthetic-csrf');assert.equal(calls.at(-1)?.method,'POST');assert.equal(calls.at(-1)?.body.id,'draft');
calls=[];await syncOfflineDraft(manifest,{...draft,base:3},request,()=>{});assert.equal(calls.at(-1)?.method,'PUT');assert.equal(calls.at(-1)?.body.revision,3);
revision=4;await syncOfflineDraft(manifest,{...draft,base:3},request,()=>{}); // server handles same-revision retry idempotently
for(const failure of ['user','account','revision','state']){user=failure==='user'?'foreign':'user';accounts=failure==='account'?[]:['account'];revision=failure==='revision'?9:3;state=failure==='state'?'queued':'pending';calls=[];await assert.rejects(syncOfflineDraft(manifest,{...draft,base:3},request,()=>{}));assert.equal(calls.filter(call=>call.method).length,0);}
assert.equal(calls.some(call=>/approve|send|attachment|oauth/.test(call.path)),false);
console.log('Offline nonextractable crypto, tamper/owner isolation, limits, fresh authorization, CAS and no-send guards passed');
