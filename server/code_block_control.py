"""Pure control checkpoints for validated v3 plans; no execution or persistence.

The caller fences and persists each transition. Returned context becomes both
value.context and the current step.context; consume _next_cursor before normal
cursor advancement. Effect identities also require the caller's run namespace.
Conditions stop the complete suffix, including inside a branch or loop. Nested
loops keep their latest outer iteration state; outer history retains body receipts.
"""
import copy
import hashlib
from .code_block_v3 import config, MAX_LOOP_ITEMS
from .code_conditions import evaluate, FIELDS


def _describe(value):
    if 'all' in value:
        return ' UND '.join('(' + _describe(row) + ')' for row in value['all'])
    if 'any' in value:
        return ' ODER '.join('(' + _describe(row) + ')' for row in value['any'])
    if 'not' in value:
        return 'NICHT (' + _describe(value['not']) + ')'
    labels = {'contains': 'enthält', 'equals': 'ist gleich', 'starts_with': 'beginnt mit',
              'ends_with': 'endet mit', 'exists': 'ist vorhanden', 'greater': 'ist größer als',
              'less': 'ist kleiner als', 'at_least': 'ist mindestens', 'at_most': 'ist höchstens'}
    expected = value['value']
    text = ('Ja' if expected else 'Nein') if type(expected) is bool else str(expected)
    return FIELDS[value['field']][0] + ' ' + labels[value['op']] + ' ' + text


def _branch_groups(plan, node):
    value = config(node)
    mapping = {n['id']: n for n in plan['nodes']}

    def collect(identities):
        result = set(identities)
        for identity in identities:
            child = mapping[identity]
            if child['kind'] == 'for_each':
                nested = config(child)
                result |= collect(nested['nodes'] + [nested['end']])
            if child['kind'] == 'choose':
                nested = config(child)
                for group in [*[case['nodes'] for case in nested['cases']], nested['otherwise']]:
                    result |= collect(group)
        return result

    return value, [collect(case['nodes']) for case in value['cases']] + [collect(value['otherwise'])]


def route(run, node, previous):
    value = run['value']; output = copy.deepcopy(previous)
    if node['kind'] == 'condition':
        matches = evaluate(config(node), previous)
        output['condition'] = matches
        skip = {n['id'] for n in value['plan']['nodes'][run['cursor'] + 1:]} if not matches else set()
        reason = 'Startbedingung nicht erfüllt'
    else:
        branch, groups = _branch_groups(value['plan'], node)
        selected = next((i for i, case in enumerate(branch['cases']) if evaluate(case['when'], previous)), len(groups) - 1)
        skip = set().union(*(group for i, group in enumerate(groups) if i != selected))
        output['branch'] = _describe(branch['cases'][selected]['when']) if selected < len(branch['cases']) else 'Sonst'
        reason = 'Anderer Weg gewählt'
    for planned, step in zip(value['plan']['nodes'], value['steps']):
        if planned['id'] in skip:
            step.update(state='skipped', error=reason)
    return output


def _item_input(state, identity):
    base = copy.deepcopy(state['input']); index = state['index']
    return {**base, 'text': state['items'][index], 'item': state['items'][index],
            'item_index': index + 1,
            'iteration_key': base.get('iteration_key', '') + '/' + identity + ':' + str(index)}


def enter(run, node, previous):
    value = run['value']; items = [line for line in previous.get('text', '').splitlines() if line.strip()]
    if len(items) > MAX_LOOP_ITEMS or any(len(line) > 8000 for line in items):
        raise ValueError('Bis zu zwanzig Textzeilen mit je 8.000 Zeichen durchlaufen.')
    cursor = run['cursor']
    end = next(i for i, planned in enumerate(value['plan']['nodes']) if planned['id'] == config(node)['end'])
    state = {'index': 0, 'items': items, 'input': copy.deepcopy(previous),
             'history': [], 'start': cursor, 'end': end}
    value.setdefault('loops', {})[node['id']] = state
    if not items:
        for step in value['steps'][cursor + 1:end]:
            step.update(state='skipped', error='Keine Elemente')
        return {**copy.deepcopy(previous), 'items_count': 0}
    return _item_input(state, node['id'])


def leave(run, node, previous):
    identity = node['config']; value = run['value']; state = value['loops'][identity]; steps = value['steps']
    if not state['items']:
        return {**copy.deepcopy(state['input']), 'text': '', 'items_count': 0}
    snapshot = {'index': state['index'] + 1, 'text': previous.get('text', ''),
                'steps': [{'id': planned['id'], 'state': step['state'], 'attempt': step['attempt'],
                           'task_id': step.get('task_id'),
                           'effect': copy.deepcopy(step.get('context', {}).get('effect')), 'error': step['error']}
                          for planned, step in zip(value['plan']['nodes'][state['start'] + 1:state['end']],
                                                   steps[state['start'] + 1:state['end']])]}
    history = [*state['history'], snapshot]
    joined = '\n'.join(row['text'] for row in history)
    if len(joined) > 120000:
        raise ValueError('Die gesammelten Ergebnisse sind größer als 120.000 Zeichen.')
    state['history'] = history; state['index'] += 1
    if state['index'] < len(state['items']):
        for step in steps[state['start'] + 1:state['end']]:
            step.clear()
            step.update(state='pending', attempt=0, input='', output='', error='', task_id=None, context={})
        output = _item_input(state, identity)
        steps[state['start']].update(context=copy.deepcopy(output), output=output['text'])
        return {**output, '_next_cursor': state['start'] + 1}
    return {**copy.deepcopy(state['input']), 'text': joined, 'result': joined, 'items_count': len(state['items'])}


def effect_key(node, previous):
    iteration = previous.get('iteration_key', '')
    return node['id'] + ('-' + hashlib.sha256(iteration.encode()).hexdigest()[:16] if iteration else '')
