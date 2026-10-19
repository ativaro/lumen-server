"""Synthetic control checkpoints using the real v3 validator, without a runner."""
import copy
import hashlib
import json
import unittest
from uuid import UUID, uuid4, uuid5

from server.code_block_control import route, enter, leave, effect_key
from server.code_block_v3 import flatten, validate


def node(kind, config=''):
    return dict(id=uuid4().hex, kind=kind, title=kind, config=config)


def condition(field='text', value='yes'):
    return dict(field=field, op='equals', value=value)


def choice(cases, otherwise=()):
    result=node('choose'); result.update(cases=[dict(when=when, steps=list(steps)) for when,steps in cases], otherwise=list(otherwise))
    return result


def loop(steps):
    result=node('for_each'); result.update(steps=list(steps), end=node('end_each', result['id']))
    return result


def pending():
    return dict(state='pending', input='', output='', error='', task_id=None, attempt=0, context={})


def run_with(*nodes, source=None):
    start=node('manual', json.dumps(source or {'kind':'text'}))
    plan=validate(flatten([start,*nodes]))
    return dict(cursor=1,value=dict(plan=plan,steps=[pending() for _ in plan['nodes']],context={}))


def at(run, identity):
    run['cursor']=next(i for i,n in enumerate(run['value']['plan']['nodes']) if n['id']==identity)
    return run['value']['plan']['nodes'][run['cursor']]


class Routes(unittest.TestCase):
    def test_condition_false_skips_entire_suffix_and_true_preserves_it(self):
        gate=node('condition',json.dumps(condition())); last=node('notify')
        for matches in (True,False):
            run=run_with(gate,last); n=at(run,gate['id']); previous={'text':'yes' if matches else 'no'}
            output=route(run,n,previous)
            self.assertEqual(output,{**previous,'condition':matches})
            self.assertEqual(run['value']['steps'][-1]['state'],'pending' if matches else 'skipped')
            self.assertEqual(previous,{'text':'yes' if matches else 'no'})

    def test_first_true_case_wins_without_touching_following_nodes(self):
        a,b,c,last=[node('notify') for _ in range(4)]
        branch=choice([(condition(),[a]),(condition(),[b])],[c])
        run=run_with(branch,last); branch=at(run,branch['id'])
        output=route(run,branch,{'text':'yes'})
        states={n['id']:s['state'] for n,s in zip(run['value']['plan']['nodes'],run['value']['steps'])}
        self.assertEqual([states[n['id']] for n in (a,b,c,last)],['pending','skipped','skipped','pending'])
        self.assertIsInstance(output['branch'],str)

    def test_default_case_and_nested_branch_skip_every_owned_descendant(self):
        inner=choice([(condition(),[node('notify')])],[node('notify')])
        repeat=loop([inner]); fallback=node('notify'); last=node('notify')
        outer=choice([(condition(),[repeat])],[fallback])
        run=run_with(outer,last); outer=at(run,outer['id'])
        result=route(run,outer,{'text':'no'})
        self.assertEqual(result['branch'],'Sonst')
        start=next(i for i,n in enumerate(run['value']['plan']['nodes']) if n['id']==repeat['id'])
        end=next(i for i,n in enumerate(run['value']['plan']['nodes']) if n['id']==repeat['end']['id'])
        self.assertTrue(all(s['state']=='skipped' for s in run['value']['steps'][start:end+1]))
        self.assertEqual(run['value']['steps'][-1]['state'],'pending')

    def test_nested_condition_is_a_global_stop_including_loop_end_and_suffix(self):
        gate=node('condition',json.dumps(condition())); repeat=loop([gate,node('notify')])
        run=run_with(repeat,node('notify')); gate=at(run,gate['id'])
        output=route(run,gate,{'text':'no'})
        self.assertFalse(output['condition'])
        self.assertTrue(all(s['state']=='skipped' for s in run['value']['steps'][run['cursor']+1:]))


class Loops(unittest.TestCase):
    def test_empty_loop_skips_body_then_restores_parent_context(self):
        repeat=loop([node('notify')]); run=run_with(repeat,node('notify'))
        previous={'text':' \n\t','iteration_key':'/parent:2','item':'parent','source':{'revision':7}}
        result=enter(run,at(run,repeat['id']),previous)
        self.assertEqual(result['items_count'],0)
        self.assertEqual(run['value']['steps'][2]['state'],'skipped')
        output=leave(run,at(run,repeat['end']['id']),result)
        self.assertEqual(output,{**previous,'text':'','items_count':0})

    def test_bounds_and_blank_line_filter_are_checked_before_mutation(self):
        repeat=loop([node('notify')]); run=run_with(repeat); n=at(run,repeat['id'])
        output=enter(run,n,{'text':' first \n\nsecond\n  '})
        self.assertEqual(output['text'],' first ')
        self.assertEqual(run['value']['loops'][repeat['id']]['items'],[' first ','second'])
        for text in ('\n'.join(str(i) for i in range(21)),'x'*8001):
            run=run_with(repeat); before=copy.deepcopy(run)
            with self.assertRaises(ValueError): enter(run,at(run,repeat['id']),{'text':text})
            self.assertEqual(run,before)
        run=run_with(repeat)
        enter(run,at(run,repeat['id']),{'text':'\n'.join('x'*8000 for _ in range(20))})
        self.assertEqual(len(run['value']['loops'][repeat['id']]['items']),20)

    def test_next_iteration_resets_all_ephemeral_fields_and_returns_new_input(self):
        body=node('ai','Process'); repeat=loop([body]); run=run_with(repeat)
        previous={'text':'first\nsecond','source':{'id':str(uuid4()),'revision':3}}
        first=enter(run,at(run,repeat['id']),previous)
        step=run['value']['steps'][2]
        task_id=str(uuid4()); receipt={'id':'receipt'}
        step.update(state='completed',input='first',output='FIRST RESULT',context={**first,'effect':receipt},
                    task_id=task_id,attempt=2,until=123,effect='old',ticket='old')
        output=leave(run,at(run,repeat['end']['id']),{**first,'text':'FIRST RESULT'})
        self.assertEqual(output['text'],'second'); self.assertEqual(output['item_index'],2)
        self.assertEqual(output['_next_cursor'],2)
        self.assertEqual(run['value']['steps'][2],pending())
        self.assertEqual(run['value']['steps'][1]['context']['text'],'second')
        self.assertEqual(run['value']['steps'][1]['output'],'second')
        history=run['value']['loops'][repeat['id']]['history']
        self.assertEqual(history[0]['text'],'FIRST RESULT')
        self.assertEqual(history[0]['steps'][0]['task_id'],task_id)
        self.assertEqual(history[0]['steps'][0]['effect'],receipt)
        receipt['id']='Changed outside checkpoint'
        self.assertEqual(history[0]['steps'][0]['effect']['id'],'receipt')
        self.assertEqual(previous['source']['revision'],3)

    def test_nested_paths_restore_parent_item_namespace_and_unique_effects(self):
        body=node('notify'); inner=loop([body]); outer=loop([inner]); run=run_with(outer)
        outer_input=enter(run,at(run,outer['id']),{'text':'outer1\nouter2'})
        inner_input=enter(run,at(run,inner['id']),{**outer_input,'text':'inner1\ninner2'})
        self.assertEqual(inner_input['iteration_key'],'/'+outer['id']+':0/'+inner['id']+':0')
        first_key=effect_key(body,inner_input)
        next_inner=leave(run,at(run,inner['end']['id']),inner_input)
        run['cursor']=next_inner.pop('_next_cursor')
        self.assertNotEqual(first_key,effect_key(body,next_inner))
        after_inner=leave(run,at(run,inner['end']['id']),next_inner)
        self.assertEqual(after_inner['item'],'outer1')
        self.assertEqual(after_inner['iteration_key'],'/'+outer['id']+':0')
        next_outer=leave(run,at(run,outer['end']['id']),after_inner)
        run['cursor']=next_outer.pop('_next_cursor')
        new_inner=enter(run,at(run,inner['id']),{**next_outer,'text':'inner1'})
        self.assertNotEqual(first_key,effect_key(body,new_inner))

    def test_overflow_rejection_keeps_the_complete_checkpoint_unchanged(self):
        repeat=loop([node('notify')]); run=run_with(repeat)
        first=enter(run,at(run,repeat['id']),{'text':'first\nsecond'})
        next_item=leave(run,at(run,repeat['end']['id']),{**first,'text':'x'*60000})
        n=at(run,repeat['end']['id']); before=copy.deepcopy(run)
        with self.assertRaises(ValueError): leave(run,n,{**next_item,'text':'y'*60000})
        self.assertEqual(run,before)
        done=leave(run,n,{**next_item,'text':'y'*59999})
        self.assertEqual(len(done['text']),120000)

    def test_serialized_pause_resume_keeps_context_receipts_and_plan_provenance(self):
        body=node('notify'); repeat=loop([body]); run=run_with(repeat,source={'kind':'file','ref':None})
        original=copy.deepcopy(run['value']['plan'])
        previous={'text':'one\ntwo','sources':[{'id':str(uuid4()),'kind':'file','revision':4}]}
        first=enter(run,at(run,repeat['id']),previous)
        run['value']['context']=first; run['state']='paused'
        restored=json.loads(json.dumps(run))
        self.assertEqual(effect_key(body,restored['value']['context']),effect_key(body,first))
        restored['state']='running'
        next_item=leave(restored,at(restored,repeat['end']['id']),{**first,'text':'ONE'})
        self.assertEqual(next_item['sources'],previous['sources'])
        next_item['sources'][0]['revision']=99
        self.assertEqual(previous['sources'][0]['revision'],4)
        self.assertEqual(restored['value']['loops'][repeat['id']]['input']['sources'][0]['revision'],4)
        self.assertEqual(restored['value']['plan'],original)
        restored['state']='cancelled'; snapshot=json.loads(json.dumps(restored))
        self.assertEqual(snapshot['value']['loops'],restored['value']['loops'])


class Identities(unittest.TestCase):
    def test_effect_identity_uses_full_iteration_path_and_run_namespace(self):
        n=node('notify'); path='/outer:0/inner:2'
        expected=n['id']+'-'+hashlib.sha256(path.encode()).hexdigest()[:16]
        self.assertEqual(effect_key(n,{}),n['id'])
        self.assertEqual(effect_key(n,{'iteration_key':path}),expected)
        self.assertEqual(effect_key(n,{'iteration_key':path,'attempt':8}),expected)
        other=effect_key(n,{'iteration_key':'/outer:1/inner:2'})
        self.assertNotEqual(other,expected)
        first_run=UUID('00000000-0000-0000-0000-000000000001')
        second_run=UUID('00000000-0000-0000-0000-000000000002')
        self.assertEqual(uuid5(first_run,expected),uuid5(first_run,effect_key(n,{'iteration_key':path})))
        self.assertNotEqual(uuid5(first_run,expected),uuid5(second_run,expected))
        self.assertNotEqual(uuid5(first_run,expected),uuid5(first_run,other))


if __name__=='__main__':
    unittest.main()
