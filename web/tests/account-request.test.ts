import assert from 'node:assert/strict';

// As in Safari before 17.4, Firefox before 124 and Chrome before 116.
delete (AbortSignal as { any?: unknown }).any;
const { accountFetch, changeAccount } = await import('../src/account-request.ts');

let answer = true;
globalThis.fetch = ((_: string, init: RequestInit) => new Promise((resolve, reject) => {
  if (answer) resolve(new Response('{}'));
  init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true });
})) as typeof fetch;

changeAccount('anna');
assert.equal((await accountFetch('/api/me', { signal: AbortSignal.timeout(4000) })).status, 200);

answer = false;
const stop = new AbortController();
const stopped = assert.rejects(accountFetch('/api/me', { signal: stop.signal }), { name: 'TimeoutError', message: 'too long' });
await Promise.resolve(); stop.abort(new DOMException('too long', 'TimeoutError')); await stopped;
await assert.rejects(accountFetch('/api/me', { signal: stop.signal }), { name: 'TimeoutError' });

// Another account: what was on its way ends, and says nothing in the browser's own words.
const left = assert.rejects(accountFetch('/api/me', { signal: new AbortController().signal }), { name: 'AbortError', message: '' });
await Promise.resolve(); changeAccount('ben'); await left;
