import assert from 'node:assert/strict';
import {config,flatten,makeNode,newRoutine,routineError} from '../src/code-sentence-plan.ts';

const first=newRoutine(),second=newRoutine();
assert.equal(first.version,3);
assert.equal(routineError(first),'');
assert.deepEqual(first.nodes.map(n=>n.kind),['manual','ai','notify']);
assert.deepEqual(config(first.nodes[0]).trigger.clock.days,[0,1,2,3,4]);
assert.equal(config(first.nodes[0]).trigger.clock.time,'08:30');
assert.ok(!first.nodes.some(n=>second.nodes.some(other=>n.id===other.id)),'new drafts have independent identities');
assert.equal(config(first.nodes[0]).kind,'text');
assert.ok(!JSON.stringify(first).includes('enabled'),'a starter never grants activation');
for(const kind of ['condition','choose','for_each']){
 const invalid=flatten([first.nodes[0],makeNode(kind),makeNode('notify')]);
 assert.ok(routineError(invalid),'routine rejects non-linear structure: '+kind);
}
assert.ok(routineError({version:2,nodes:[first.nodes[0],makeNode('notify')]}),'legacy plans keep their existing editor');
assert.equal(routineError(flatten([first.nodes[0],makeNode('delay'),makeNode('approval'),makeNode('notify')])),'');
console.log('Routine starter and linear contract passed.');
