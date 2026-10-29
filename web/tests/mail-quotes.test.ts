import assert from 'node:assert/strict';
import {quotedTail} from '../src/mail-quotes.ts';
for(const text of ['Answer\n\n> First\n> Second\n','Antwort\r\n\r\n> Original\r\n','Answer\n> first\nInline answer\n> second']){
 const result=quotedTail(text);assert.ok(result.quote.trimStart().startsWith('>'));assert.equal(result.main+result.quote,text);
}
for(const text of ['> Whole message\n> Quote only','> first\nInline answer','no quote',''])assert.deepEqual(quotedTail(text),{main:text,quote:''});
console.log('Trailing quotes preserve original and inline replies');
