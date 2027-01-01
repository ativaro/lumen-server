import assert from 'node:assert/strict';
import {readRequest, invalidateReads, lastRead} from '../src/read-requests.ts';
import {liveChanged} from '../src/live-refresh.ts';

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

// What stays for a page the person returns to, and what has to take it away.
const answer = (value: unknown) => () => Promise.resolve(value);
const refuse = (status: number) => () => Promise.reject(Object.assign(new Error(String(status)), {status}));
const keep = async () => { await readRequest('/bookmarks', answer({tiles: ['a']})); await readRequest('/files-storage', answer({used: 1})); };
await keep();
lastRead<{tiles: string[]}>('/bookmarks')!.tiles.push('changed');
assert.deepEqual(lastRead('/bookmarks'), {tiles: ['a']});
for (const path of ['/photos/timeline', '/vault/items', '/inbox/messages/1', '/chats', '/status']) {
  await readRequest(path, answer({})); assert.equal(lastRead(path), undefined, path + ' must not be kept');
}
invalidateReads(); assert.ok(lastRead('/bookmarks'), 'ending shared reads alone keeps the lists');
await assert.rejects(readRequest('/bookmarks', () => Promise.reject(new TypeError('offline'))));
assert.ok(lastRead('/bookmarks'), 'a failed read keeps the last state');
await assert.rejects(readRequest('/bookmarks', refuse(404)));
assert.equal(lastRead('/bookmarks'), undefined); assert.ok(lastRead('/files-storage'));
for (const status of [401, 403]) {
  await keep(); await assert.rejects(readRequest('/anything', refuse(status)));
  assert.equal(lastRead('/files-storage'), undefined, status + ' takes everything');
}
await keep(); invalidateReads(true); assert.equal(lastRead('/bookmarks'), undefined, 'another session sees nothing');
let late: (value: unknown) => void = () => {};
const overtaken = readRequest('/bookmarks', () => new Promise(r => {late = r;}));
await Promise.resolve(); invalidateReads(); late({tiles: ['deleted']}); await overtaken;
assert.equal(lastRead('/bookmarks'), undefined, 'a read a write overtook is not kept');
for (let n = 0; n < 70; n++) await readRequest('/documents?q=' + n, answer([n]));
assert.equal(lastRead('/documents?q=9'), undefined); assert.deepEqual(lastRead('/documents?q=69'), [69]);

liveChanged(true); await keep();
for (const kind of ['task.changed', 'task.created', 'notification.changed', 'chat.changed']) liveChanged(true, kind);
assert.ok(lastRead('/bookmarks'), 'progress of a running answer and a chat message take nothing');
for (const kind of ['file.trashed', 'document.deleted', 'task.completed', 'drive.share_changed', 'reset']) {
  await keep(); liveChanged(true, kind); assert.equal(lastRead('/bookmarks'), undefined, kind);
}
liveChanged(false); await keep(); assert.ok(lastRead('/bookmarks'));
liveChanged(true); assert.equal(lastRead('/bookmarks'), undefined, 'what happened while away is unknown');
console.log('Kept lists: only the named ones, gone with refusals, sessions, events and overtaken reads');

// Notes asks with `?tasks=app`: its lists are kept all the same.
await readRequest('/note-collections?tasks=app', async () => [1]);
assert.deepEqual(lastRead('/note-collections?tasks=app'), [1]);
