import assert from 'node:assert/strict';
import {readRequest, invalidateReads} from '../src/read-requests.ts';

let calls = 0;
let release: () => void = () => {};
let upstream: AbortSignal;
const load = async (signal: AbortSignal) => {
  calls++; upstream = signal;
  await new Promise<void>(r => {release = r; signal.addEventListener('abort', () => r(), {once:true});});
  signal.throwIfAborted();
  return {items: ['one']};
};
const a = new AbortController(), b = new AbortController();
const first = readRequest('/list', load, a.signal);
const firstError = assert.rejects(first, {name:'AbortError'});
const second = readRequest('/list', load, b.signal);
const third = readRequest('/list', load);
await Promise.resolve(); assert.equal(calls, 1);
a.abort(); await firstError; assert.equal(upstream!.aborted, false);
release(); const [v, w] = await Promise.all([second, third]);
v.items.push('changed'); assert.deepEqual(w.items, ['one']);
const fresh = readRequest('/list', load); await Promise.resolve(); assert.equal(calls, 2); release(); await fresh;

const cancelled = new AbortController(); cancelled.abort();
await assert.rejects(readRequest('/never', load, cancelled.signal), {name:'AbortError'}); assert.equal(calls, 2);
const one = new AbortController(), two = new AbortController();
const old = readRequest('/abort', load, one.signal), other = readRequest('/abort', load, two.signal);
const rejected = Promise.all([assert.rejects(old), assert.rejects(other)]);
await Promise.resolve(); one.abort(); assert.equal(upstream!.aborted,false); two.abort(); await rejected; assert.equal(upstream!.aborted,true);

let n = 0;
const failure = () => {n++; return Promise.reject(new Error('offline'));};
await Promise.all([assert.rejects(readRequest('/error', failure)), assert.rejects(readRequest('/error', failure))]);
assert.equal(n,1); await assert.rejects(readRequest('/error', failure)); assert.equal(n,2);

const before = readRequest('/write', load); await Promise.resolve(); const oldRelease = release;
invalidateReads(); const after = readRequest('/write', load); await Promise.resolve();
oldRelease(); await before; release(); await after;
const session = readRequest('/session', load); const sessionError = assert.rejects(session, {name:'AbortError'});
await Promise.resolve(); invalidateReads(true); await sessionError;
const detached = readRequest('/detached', load); const detachedError = assert.rejects(detached, {name:'AbortError'});
await Promise.resolve(); invalidateReads(); invalidateReads(true); await detachedError;
let slowRelease: (value: string) => void = () => {};
const ignoresAbort=readRequest('/ignores-abort',()=>new Promise<string>(r=>{slowRelease=r;}));
const ignoresError=assert.rejects(ignoresAbort,{name:'AbortError'});
await Promise.resolve();invalidateReads(true);await ignoresError;slowRelease('old-account-data');
console.log('Shared reads, independent cancellation, fresh reads, write/session invalidation and isolated results passed');
