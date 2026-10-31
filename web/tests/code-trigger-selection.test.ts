import assert from 'node:assert/strict';
import {sourceWithKind,sourceWithTrigger,toolNode} from '../src/code-sentence-plan.ts';

const clock={kind:'clock',timezone:'Europe/Zurich',clock:{kind:'weekly',time:'08:30',date:'2030-01-01',days:[0,1,2,3,4],month_day:1,minutes:60}};
const initial={kind:'text',text:'Explicit text',trigger:clock};
assert.deepEqual(sourceWithKind(initial,'message'),{kind:'message',text:'',trigger:clock});
assert.deepEqual(initial.trigger,clock,'source switching never mutates the saved clock');
const file=sourceWithTrigger(initial,{kind:'file'});
assert.deepEqual(file,{kind:'file',ref:null,trigger:{kind:'file'}},'an event chooses its source type, never an invented reference');
assert.deepEqual(sourceWithTrigger(file,null),{kind:'file',ref:null},'manual start retains the explicitly selected input');
const bound={kind:'project',project_id:'explicit-id',revision:7};
assert.deepEqual(sourceWithTrigger(bound,{kind:'project'}),{...bound,trigger:{kind:'project'}});
assert.deepEqual(sourceWithKind({...bound,trigger:{kind:'project'}},'file'),{kind:'file',ref:null},'incompatible events do not follow another source');
const tool={id:'b980246f-71b8-47a8-b59c-13a77fec70d2',kind:'tool',archived:false,title:'Read decisions',revision:4,definition:{prompt:'Keep the original instruction exactly.\nNever invent a decision.'}};
const n=toolNode(tool);assert.equal(n.kind,'tool');assert.deepEqual(JSON.parse(n.config),{id:tool.id,revision:tool.revision});
assert.equal(n.title,'Read decisions · Version 4');assert.equal(n.id.length,32);
assert.equal(toolNode({...tool,definition:{prompt:'x'.repeat(20000)}}).kind,'tool');
for(const change of [{archived:true},{kind:'code'},{revision:0},{definition:{prompt:'x'.repeat(20001)}},{definition:{prompt:''}}])assert.throws(()=>toolNode({...tool,...change}));
console.log('Trigger changes preserve compatible schedules and versioned tool references without copying instructions or executing tools.');
