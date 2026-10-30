import assert from 'node:assert/strict';
import {CalendarCache} from '../src/calendar-cache.ts';

const cache=new CalendarCache<{items:string[]}>();let calls=0,resolve!:(value:{items:string[]})=>void;
const read=()=>{calls++;return new Promise<{items:string[]}>(accept=>{resolve=accept;});};
const first=cache.load('owned-calendar|period|role|revision',read),second=cache.load('owned-calendar|period|role|revision',read);
await Promise.resolve();assert.equal(calls,1);resolve({items:['first']});assert.deepEqual(await first,await second);
await cache.load('owned-calendar|period|role|revision',read);assert.equal(calls,1);
const pending=cache.load('other-period',read);await Promise.resolve();cache.clear();resolve({items:['old user']});await assert.rejects(pending,{name:'AbortError'});assert.equal(cache.read('other-period'),undefined);
for(let index=0;index<14;index++)await cache.load(String(index),async()=>({items:[String(index)]}));
assert.equal(cache.read('0'),undefined);assert.deepEqual(cache.read('13'),{items:['13']});
await cache.load('range|month',async()=>({items:['month']}));
assert.deepEqual(cache.find('range|',value=>value.items.includes('month')),{items:['month']});assert.equal(cache.find('other|',()=>true),undefined);
const old=Date.now;Date.now=()=>old()+31000;try{assert.equal(cache.read('13'),undefined);}finally{Date.now=old;}
console.log('Calendar deduplication, mounted-user invalidation, finite memory and expiry passed.');
