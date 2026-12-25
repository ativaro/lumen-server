import assert from 'node:assert/strict';
import {detectedProvider,providerServers} from '../src/inbox-provider-settings.ts';
assert.equal(detectedProvider(' Example@Bluewin.CH '),'bluewin');
assert.equal(detectedProvider('x@bluewin.ch.evil.invalid'),'');
assert.equal(detectedProvider('x@@bluewin.ch'),'');
assert.equal(detectedProvider('x@icloud.com'),'icloud');assert.equal(detectedProvider('x@ik.me'),'infomaniak');
assert.equal(detectedProvider('x@outlook.com'),'microsoft');
// Google has no server preset: it is connected over the person's own service connection.
for(const address of ['x@gmail.com','x@googlemail.com'])assert.equal(detectedProvider(address),'google');
assert.deepEqual(providerServers('google'),[]);assert.equal(detectedProvider('x@my-company.ch'),'');
assert.deepEqual(providerServers('bluewin').map(s=>[s.host,s.port,s.tls]),[['imaps.bluewin.ch',993,'ssl'],['smtpauths.bluewin.ch',465,'ssl']]);
assert.deepEqual(providerServers('microsoft'),[]);assert.deepEqual(providerServers('custom'),[]);
assert(providerServers('icloud').every(s=>s.port!==25));
for (const domain of ['proton.me','protonmail.com','protonmail.ch','pm.me']) {
 assert.equal(detectedProvider('person@'+domain),'proton');
 assert.equal(detectedProvider('person@'+domain+'.example'),'');
}
assert.deepEqual(providerServers('proton'),[]);
console.log('PASS: exact-domain detection, no suffix guessing, provider TLS settings, no password fallback for Microsoft');
