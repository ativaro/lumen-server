import assert from 'node:assert/strict';
import {readCodeDraft,saveCodeDraft,clearCodeDrafts} from '../src/code-drafts.ts';

class Storage {
  getItem(key:string){return Object.hasOwn(this,key)?String((this as any)[key]):null;}
  setItem(key:string,value:string){Object.defineProperty(this,key,{value,writable:true,enumerable:true,configurable:true});}
  removeItem(key:string){delete (this as any)[key];}
}
Object.defineProperty(globalThis,'sessionStorage',{value:new Storage(),configurable:true});
const draft={input:'test\n\n\n\ntest1',mode:'build' as const,materials:[],materialDirty:false,target:'',session:'ses_a',files:{'main.ts':{text:'unsaved\n',etag:'old'}},intent:{signature:'request',key:'one-submission'},git:{branch:'lumen/change',base:'main',message:'Reviewed change',remote:'https://git.example.invalid/app.git'}};
assert.equal(saveCodeDraft('alice','project',draft),true);
assert.deepEqual(readCodeDraft('alice','project'),draft);
assert.equal(readCodeDraft('bob','project'),undefined);
assert.equal(saveCodeDraft('bob','project',{...draft,input:'different account'}),true);
clearCodeDrafts('alice');
assert.equal(readCodeDraft('alice','project'),undefined);
assert.equal(readCodeDraft('bob','project')?.input,'different account');
sessionStorage.setItem('lumen:code-draft:bob:project','{broken');
assert.equal(readCodeDraft('bob','project'),undefined);
sessionStorage.setItem('lumen:code-draft:bob:project',JSON.stringify({version:1,draft:{...draft,files:{bad:{text:4}}}}));
assert.equal(readCodeDraft('bob','project'),undefined);
Object.defineProperty(globalThis,'localStorage',{value:new Storage(),configurable:true});
Object.defineProperty(globalThis,'window',{value:{lumenTransientCodeDrafts:true},configurable:true});
assert.equal(saveCodeDraft('alice','mobile',draft),true);
Object.defineProperty(globalThis,'sessionStorage',{value:new Storage(),configurable:true});
assert.deepEqual(readCodeDraft('alice','mobile'),draft);
assert.equal(readCodeDraft('bob','mobile'),undefined);
clearCodeDrafts('alice');
assert.equal(readCodeDraft('alice','mobile'),undefined);
delete (globalThis as any).window;
Object.defineProperty(globalThis,'sessionStorage',{get(){throw new Error('Blocked');},configurable:true});
assert.equal(saveCodeDraft('alice','project',draft),false);
assert.equal(readCodeDraft('alice','project'),undefined);
assert.doesNotThrow(()=>clearCodeDrafts('alice'));
console.log('Code drafts: reload, blank lines, files, send identity, account separation, logout and blocked/corrupt storage passed');
