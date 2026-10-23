import assert from 'node:assert/strict';
import { setupToken } from '../src/setup-link.ts';
const token='a'.repeat(64);
assert.equal(setupToken('#setup='+token),token);
for(const hash of ['#setup=bad','#setup='+token+'&setup='+token,'#invite='+token,'#setup='+'A'.repeat(64),'#setup='+token+'%0A'])assert.equal(setupToken(hash),'');
console.log('6 setup-link cases passed');
