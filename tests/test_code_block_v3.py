"""Pure saved-plan contracts; no account, database or runner fixtures."""
import copy
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from server.code_block_v3 import (MAX_EXECUTIONS, MAX_LOOP_ITEMS, available, config,
                                  flatten, tree, validate, validate_empty_draft)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def node(kind, value='', title='Synthetic'):
    return dict(id=uuid4().hex, kind=kind, title=title,
                config=encoded(value) if isinstance(value, dict) else value)


def plan(source=None, *actions):
    return dict(version=3, nodes=[node('manual', source or {'kind': 'text', 'text': ''}),
                                 *(actions or [node('notify')])])


class Drafts(unittest.TestCase):
    def test_unbound_sources_and_targets_are_structural_drafts(self):
        sources = [{'kind': k} for k in ('text', 'message', 'calendar', 'file', 'project')]
        sources += [{'kind': 'file', 'ref': None, 'trigger': {'kind': 'file'}},
                    {'kind': 'project', 'project_id': '', 'revision': 0,
                     'trigger': {'kind': 'project'}}]
        actions = [node('read_file'), node('save_file'), node('project_note'),
                   node('project_note', {}), node('project_note', {'project_id': '', 'revision': 0}),
                   node('ai'), node('ai_check')]
        for source in sources:
            with self.subTest(source=source):
                value = plan(source, *actions)
                self.assertEqual(validate(value), value)

    def test_one_node_is_only_an_explicit_temporary_draft(self):
        value = plan(); value['nodes'].pop()
        self.assertEqual(validate_empty_draft(value), value)
        with self.assertRaises(ValueError): validate(value)
        with self.assertRaises(ValueError): validate_empty_draft(plan())
        value['nodes'][0]['kind'] = 'notify'
        with self.assertRaises(ValueError): validate_empty_draft(value)

    def test_validation_does_not_mutate_or_alias_the_input(self):
        value = plan(); before = copy.deepcopy(value)
        result = validate(value); result['nodes'][0]['title'] = 'Changed copy'
        self.assertEqual(value, before)
        self.assertEqual(result['nodes'][1]['id'], value['nodes'][1]['id'])

    def test_shared_context_model_validates_present_references_without_reads(self):
        from server.context import ContextRef
        from server import db
        for kind in ('file', 'note'):
            ref = dict(id=str(uuid4()), kind=kind, revision=2, mode='reference')
            value = plan({'kind': 'file', 'ref': ref}, node('read_file', ref))
            with patch.object(db, 'connection', side_effect=AssertionError('No DB reads')), \
                 patch.object(ContextRef, 'model_validate', wraps=ContextRef.model_validate) as checked:
                self.assertEqual(validate(value), value)
                self.assertEqual(checked.call_count, 2)

    def test_invalid_references_never_become_unbound(self):
        base = dict(id=str(uuid4()), kind='file', revision=1)
        values = [False, [], '', {**base, 'kind': 'unknown'}, {**base, 'id': '/etc/passwd'},
                  {**base, 'revision': 0}, {**base, 'revision': True},
                  {**base, 'revision': '1'}, {**base, 'surprise': 'ignored'}]
        for ref in values:
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError): validate(plan({'kind': 'file', 'ref': ref}))
                with self.assertRaises(ValueError): validate(plan(None, node('read_file', encoded(ref))))

    def test_project_references_and_filename_have_server_shapes(self):
        ref = dict(project_id=str(uuid4()), revision=3)
        value = plan({'kind': 'project', **ref}, node('project_note', ref), node('save_file', 'report.txt'))
        self.assertEqual(validate(value), value)
        for ref in ({'project_id': '/tmp/project'}, {'project_id': str(uuid4()), 'revision': -1},
                    {'revision': True}, {'revision': '1'}, {'path': '/tmp/project'}):
            with self.subTest(ref=ref):
                with self.assertRaises(ValueError): validate(plan({'kind': 'project', **ref}))
                with self.assertRaises(ValueError): validate(plan(None, node('project_note', ref)))
        for name in ('../report.txt', '/report.txt', 'a/b.txt', 'a\\b.txt', '.', '..', '\nreport.txt'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError): validate(plan(None, node('save_file', name)))

    def test_sources_reject_paths_unknown_fields_and_wrong_types(self):
        for source in ({'kind': 'directory'}, {'kind': 'file', 'path': '/tmp/a'},
                       {'kind': 'text', 'sender': 'Someone'}, {'kind': 'message', 'has_attachment': 1},
                       {'kind': 'calendar', 'subject': False}, {'kind': 'text', 'text': 'x' * 8001},
                       {'kind': 'text', 'text': '\0'}):
            with self.subTest(source=source):
                with self.assertRaises(ValueError): validate(plan(source))

    def test_clock_and_change_triggers_are_explicit_and_typed(self):
        clock = dict(kind='weekly', time='08:00', date='2026-10-19', days=[0], month_day=1, minutes=60)
        for source in ({'kind': 'text', 'trigger': {'kind': 'clock', 'clock': clock}},
                       {'kind': 'file', 'ref': {'id': str(uuid4()), 'kind': 'file', 'revision': 1},
                        'trigger': {'kind': 'file'}},
                       {'kind': 'project', 'trigger': {'kind': 'project'}},
                       {'kind': 'message', 'trigger': {'kind': 'message'}}):
            value = plan(source)
            self.assertEqual(validate(value), value)
        bad = [{'kind': 'text', 'trigger': {'kind': 'file'}},
               {'kind': 'message', 'trigger': {'kind': 'file'}},
               {'kind': 'file', 'trigger': {'kind': 'file', 'folder': str(uuid4())}},
               {'kind': 'file', 'trigger': {'kind': 'project'}},
               {'kind': 'text', 'trigger': {'kind': 'clock', 'clock': {**clock, 'kind': 'manual'}}},
               {'kind': 'file', 'ref': {'id': str(uuid4()), 'kind': 'note', 'revision': 1},
                'trigger': {'kind': 'file'}}]
        for source in bad:
            with self.subTest(source=source):
                with self.assertRaises(ValueError): validate(plan(source))

    def test_clock_timezone_is_optional_validated_and_never_added_implicitly(self):
        clock = dict(kind='weekly', time='08:00', date='2026-10-19', days=[0], month_day=1, minutes=60)
        original = plan({'kind': 'text', 'trigger': {'kind': 'clock', 'clock': clock}})
        self.assertEqual(validate(original), original)
        self.assertNotIn('timezone', config(validate(original)['nodes'][0])['trigger'])
        for timezone in ('Europe/Zurich', 'America/New_York', 'UTC'):
            with self.subTest(timezone=timezone):
                value = plan({'kind': 'text', 'trigger': {'kind': 'clock', 'clock': clock, 'timezone': timezone}})
                self.assertEqual(validate(value), value)

    def test_invalid_clock_timezones_and_timezone_on_change_triggers_are_rejected(self):
        clock = dict(kind='weekly', time='08:00', date='2026-10-19', days=[0], month_day=1, minutes=60)
        for timezone in ('Unknown/Timezone', '', None, 42, True, [], {}, 'UTC\n', 'UTC\x7f', 'UTC\x85', 'x' * 81):
            with self.subTest(timezone=timezone):
                with self.assertRaises(ValueError):
                    validate(plan({'kind': 'text', 'trigger': {'kind': 'clock', 'clock': clock, 'timezone': timezone}}))
        for kind in ('file', 'project'):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    validate(plan({'kind': kind, 'trigger': {'kind': kind, 'timezone': 'UTC'}}))


class Structure(unittest.TestCase):
    def test_branches_and_loops_roundtrip_with_matching_end(self):
        repeat = node('for_each'); repeat.update(steps=[node('ai_check', 'Prüfe den Inhalt')],
                end=node('end_each', repeat['id']))
        choice = node('choose'); choice.update(cases=[dict(when={'field': 'subject', 'op': 'contains', 'value': 'Invoice'},
                                                          steps=[repeat])], otherwise=[node('notify')])
        value = flatten([node('manual', {'kind': 'message', 'subject': 'Invoice'}), choice, node('notify')])
        self.assertEqual(validate(value), value)
        self.assertEqual(flatten(tree(value)), value)
        self.assertEqual(MAX_LOOP_ITEMS, 20); self.assertEqual(MAX_EXECUTIONS, 1000)

    def test_typed_namespace_tracks_sources_checks_and_loop_scope(self):
        repeat = node('for_each'); repeat.update(steps=[node('ai_check', 'Check')], end=node('end_each', repeat['id']))
        value = flatten([node('manual', {'kind': 'file'}), repeat, node('notify')]); nodes = value['nodes']
        self.assertEqual(available(nodes, 0), {'weekday', 'hour', 'success'})
        self.assertTrue({'filename', 'extension', 'size', 'text', 'item', 'item_index'} <= available(nodes, 2))
        self.assertNotIn('matched', available(nodes, 2))
        self.assertIn('matched', available(nodes, 4)); self.assertNotIn('item', available(nodes, 4))
        for condition in ({'field': 'sender', 'op': 'contains', 'value': 'x'},
                          {'field': 'matched', 'op': 'equals', 'value': True}):
            with self.assertRaises(ValueError): validate(plan(None, node('condition', condition)))

    def test_unknown_duplicate_cyclic_and_orphan_membership_is_rejected(self):
        repeat = node('for_each'); repeat.update(steps=[node('notify')], end=node('end_each', repeat['id']))
        good = flatten([node('manual', {'kind': 'text'}), repeat, node('notify')])
        variants = []
        value = copy.deepcopy(good); c = config(value['nodes'][1]); c['nodes'] = ['f' * 32]; value['nodes'][1]['config'] = encoded(c); variants.append(value)
        value = copy.deepcopy(good); c = config(value['nodes'][1]); c['nodes'] *= 2; value['nodes'][1]['config'] = encoded(c); variants.append(value)
        value = copy.deepcopy(good); c = config(value['nodes'][1]); c['nodes'] = [value['nodes'][1]['id']]; value['nodes'][1]['config'] = encoded(c); variants.append(value)
        value = copy.deepcopy(good); value['nodes'][3]['config'] = 'f' * 32; variants.append(value)
        variants += [plan(None, node('end_each', 'f' * 32)),
                     plan(None, node('choose', {'cases': [], 'otherwise': []}))]
        for value in variants:
            with self.subTest(value=value):
                with self.assertRaises(ValueError): validate(value)

    def test_canonical_order_and_structure_config_are_preserved(self):
        choice = node('choose'); choice.update(cases=[dict(when={'field': 'text', 'op': 'exists', 'value': True}, steps=[node('notify')])], otherwise=[])
        value = flatten([node('manual', {'kind': 'text'}), choice])
        self.assertEqual(validate(value), value)
        value['nodes'][1]['config'] = json.dumps(config(value['nodes'][1]))
        self.assertEqual(validate(value), value)
        value = flatten([node('manual', {'kind': 'text'}), choice]); value['nodes'][1:] = reversed(value['nodes'][1:])
        with self.assertRaises(ValueError): validate(value)

    def test_compact_javascript_number_configs_keep_their_original_bytes(self):
        for number in ('1e-7', '0.000001', '1.0', '1'):
            with self.subTest(number=number):
                raw = '{"cases":[{"when":{"field":"size","op":"less","value":' + number + '},"nodes":[]}],"otherwise":[]}'
                value = plan({'kind': 'file', 'ref': None}, node('choose', raw), node('notify'))
                before = copy.deepcopy(value)
                accepted = validate(value)
                self.assertEqual(accepted, before)
                self.assertEqual(value, before)
                self.assertEqual(accepted['nodes'][1]['config'].encode(), raw.encode())

    def test_loop_control_json_accepts_spacing_without_rewriting_or_loosening_keys(self):
        repeat = node('for_each'); repeat.update(steps=[node('notify')], end=node('end_each', repeat['id']))
        value = flatten([node('manual', {'kind': 'text'}), repeat])
        value['nodes'][1]['config'] = json.dumps(config(value['nodes'][1]), indent=2)
        self.assertEqual(validate(value), value)
        for kind in ('for_each', 'choose'):
            bad = copy.deepcopy(value) if kind == 'for_each' else plan(None, node('choose', {'cases': [{'when': {'field': 'text', 'op': 'exists', 'value': True}, 'nodes': []}], 'otherwise': []}))
            extra = config(bad['nodes'][1]); extra['unexpected'] = True
            bad['nodes'][1]['config'] = encoded(extra)
            with self.assertRaises(ValueError): validate(bad)

    def test_plan_budget_is_compact_utf8_bytes_with_exact_boundary(self):
        unicode_input = plan({'kind': 'text', 'text': 'ä' * 8000}, node('notify'))
        self.assertGreater(len(json.dumps(unicode_input)), 30000)
        self.assertEqual(validate(unicode_input), unicode_input)
        value = plan(None, node('ai', '🙂' * 2900), node('ai', '🙂' * 2900), node('ai'))
        used = len(encoded(value).encode('utf-8'))
        value['nodes'][-1]['config'] = 'a' * (30000 - used)
        self.assertEqual(len(encoded(value).encode('utf-8')), 30000)
        self.assertEqual(validate(value), value)
        value['nodes'][-1]['config'] += 'a'
        with self.assertRaises(ValueError): validate(value)

    def test_version_two_parser_ids_and_config_bytes_remain_unchanged(self):
        from server.code_blocks import parse as legacy_parse
        value = {'version': 2, 'nodes': [node('manual'), node('ai', '  Älterer Auftrag\n\t  ')]}
        original = copy.deepcopy(value)
        self.assertEqual(legacy_parse(value), original)
        self.assertEqual(value, original)

    def test_case_limit_and_excessive_json_nesting_fail_as_validation(self):
        choice = node('choose', {'cases': [{'when': {'field': 'text', 'op': 'exists', 'value': True},
                                            'nodes': []} for _ in range(13)], 'otherwise': []})
        with self.assertRaises(ValueError): validate(plan(None, choice))
        with self.assertRaises(ValueError): config(node('condition', '[' * 2000 + '0' + ']' * 2000))

    def test_shape_size_node_count_and_delay_limits(self):
        mutations = [lambda p: p.update(version=2), lambda p: p.update(version=3.0),
                     lambda p: p.update(extra=True), lambda p: p['nodes'][1].update(extra=True),
                     lambda p: p['nodes'][1].update(id=p['nodes'][0]['id']),
                     lambda p: p['nodes'][1].update(id='A' * 32),
                     lambda p: p['nodes'][1].update(title=' '),
                     lambda p: p['nodes'][1].update(title='x' * 161),
                     lambda p: p['nodes'][1].update(config='x' * 12001),
                     lambda p: p['nodes'][1].update(config='\0'),
                     lambda p: p['nodes'][1].update(kind='manual'),
                     lambda p: p['nodes'][1].update(kind='execute_python')]
        for mutate in mutations:
            value = plan(); mutate(value)
            with self.subTest(value=value):
                with self.assertRaises(ValueError): validate(value)
        with self.assertRaises(ValueError): validate(plan(None, *[node('notify') for _ in range(60)]))
        with self.assertRaises(ValueError): validate(plan(None, *[node('ai', 'x' * 12000) for _ in range(3)]))
        self.assertEqual(len(validate(plan(None, *[node('notify') for _ in range(59)]))['nodes']), 60)
        for seconds in ('0', '3600'):
            validate(plan(None, node('delay', seconds)))
        for seconds in ('-1', '3601', '1.5', 'True', ''):
            with self.assertRaises(ValueError): validate(plan(None, node('delay', seconds)))
        for raw in ('[]', 'null', 'false', 'not json'):
            with self.assertRaises(ValueError): config(node('manual', raw))

    def test_four_nested_branches_exceed_desktop_depth(self):
        nested = node('notify')
        for _ in range(4):
            parent = node('choose'); parent.update(cases=[dict(when={'field': 'text', 'op': 'exists', 'value': True}, steps=[nested])], otherwise=[])
            nested = parent
        with self.assertRaises(ValueError): validate(flatten([node('manual', {'kind': 'text'}), nested]))


if __name__ == '__main__':
    unittest.main()
