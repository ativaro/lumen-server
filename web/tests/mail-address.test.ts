import assert from 'node:assert/strict';
import {recipientSegment,completeRecipient,recipientParts,recipientEmail,completeGroup} from '../src/mail-address.ts';
assert.deepEqual(recipientSegment('anna@example.test, br'),{start:18,end:21,query:'br'});
const quoted='"Muster, Lea" <lea@example.test>, br';
assert.equal(recipientSegment(quoted).query,'br');
assert.equal(recipientSegment(quoted,10).start,0);
const middle='anna@example.test; br; next@example.test';
assert.equal(completeRecipient(middle,21,{name:'Bruno Baum',email:'bruno@example.test'}).value,'anna@example.test; "Bruno Baum" <bruno@example.test>; next@example.test');
assert.equal(completeRecipient('le',2,{name:'Lea "L" Muster',email:'lea@example.test'}).value,'"Lea \\"L\\" Muster" <lea@example.test>, ');
assert.equal(completeRecipient('',0,{name:'',email:'lea@example.test'}).value,'lea@example.test, ');
assert.equal(recipientSegment('Lea <le').query,'le');
assert.equal(recipientSegment('"Escaped \\"name, here\\"" <mail@example.test>; b').query,'b');
console.log('Mail recipient caret and quoting checks passed');

const chips=recipientParts('"Muster, Lea" <lea@example.test>, bob@example.test; partial');
assert.deepEqual(chips.parts.map(p=>p.email),['lea@example.test','bob@example.test']);
assert.equal(chips.tail,' partial');
assert.equal(recipientParts('broken input; bob@example.test, ').parts.length,0);
assert.equal(recipientEmail('"Muster, Lea" <lea@example.test>'),'lea@example.test');
assert.equal(completeGroup('lea@example.test, tea',21,['lea@example.test','bob@example.test','BOB@example.test']).value,'lea@example.test,bob@example.test, ');
assert.equal(recipientParts('a@example.test, ').tail,' ');

assert.equal(completeGroup('lea@nordlicht.example,Projekt',0,['lea@nordlicht.example','bob@example.test']).value,'lea@nordlicht.example,bob@example.test, ');
assert.equal(completeGroup('lea@nordlicht.example,bob@example.test, ',0,['lea@nordlicht.example','bob@example.test']).value,'lea@nordlicht.example,bob@example.test,');
