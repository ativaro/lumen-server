"""Pure proposal contracts; no model, account, database or execution fixtures."""
import copy
import json
import unittest
from unittest.mock import patch

from pydantic import ValidationError
from server.code_block_proposals import generated, prompt
from server.code_blocks import capabilities
from server.code_block_v3 import source


def draft(value):
    return {'version': 3, 'nodes': [
        {'id': '0' * 31 + '1', 'kind': 'manual', 'title': 'Synthetic start',
         'config': json.dumps(value)},
        {'id': '0' * 31 + '2', 'kind': 'save_note', 'title': 'Save result',
         'config': 'Synthetic result'}]}


class ProposalContract(unittest.TestCase):
    def setUp(self):
        self.no_database = patch('server.db.connection', side_effect=AssertionError('No database calls'))
        self.no_database.start()
        self.addCleanup(self.no_database.stop)

    def test_complete_start_templates_cover_every_source_and_allowed_trigger(self):
        contract = capabilities()
        examples = contract['start_config_examples']
        self.assertEqual(set(examples), set(contract['triggers']))
        expected = {(kind, trigger) for kind in contract['source_kinds']
                    for trigger in ('manual', 'clock')}
        expected |= {('file', 'file'), ('file', 'folder'), ('file', 'note'), ('project', 'project'),
                     ('message', 'message'), ('calendar', 'calendar'), ('text', 'service')}
        found = set()
        for trigger, values in examples.items():
            for value in values:
                with self.subTest(trigger=trigger, source=value['kind']):
                    self.assertEqual(source(value), value)
                    expected_source = copy.deepcopy(contract['source_config_examples'][value['kind']])
                    if trigger != 'manual':
                        expected_source['trigger'] = contract['triggers'][trigger]
                    self.assertEqual(value, expected_source)
                    self.assertNotIn((value['kind'], trigger), found)
                    found.add((value['kind'], trigger))
        self.assertEqual(found, expected)

    def test_model_receives_complete_catalogue_and_exact_user_description(self):
        description = 'Create a workflow\nBeschreibung:\nDo not rewrite this request.'
        compiled = prompt(description)
        contract = json.dumps(capabilities(), ensure_ascii=False, separators=(',', ':'))
        self.assertIn(contract, compiled)
        self.assertEqual(compiled.partition('\nBeschreibung:\n')[2], description)
        self.assertTrue('start_config_examples' in compiled, 'Complete start templates must reach the model')
        self.assertTrue('manual.config.trigger' in compiled, 'The source/trigger nesting must be explicit')

    def test_valid_nested_starts_survive_strict_generation(self):
        for trigger, values in capabilities()['start_config_examples'].items():
            for value in values:
                with self.subTest(trigger=trigger, source=value['kind']):
                    result = generated(json.dumps(draft(value)))
                    start = json.loads(result['nodes'][0]['config'])
                    self.assertEqual(start.get('trigger'), value.get('trigger'))
                    self.assertEqual(start['kind'], value['kind'])
                    self.assertEqual([n['kind'] for n in result['nodes']], ['manual', 'save_note'])

    def test_flattened_or_mismatched_triggers_remain_invalid(self):
        invalid = [
            {'kind': 'file', 'ref': None, 'folder_id': '', 'revision': 0},
            {'kind': 'file', 'ref': None, 'trigger': {'kind': 'folder'}, 'folder_id': '', 'revision': 0},
            {'kind': 'text', 'text': '', 'trigger': {'kind': 'file'}},
            {'kind': 'file', 'ref': None, 'trigger': {'kind': 'project'}},
            {'kind': 'file', 'ref': None, 'trigger': {'kind': 'folder', 'folder_id': '/tmp', 'revision': 1}},
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                generated(json.dumps(draft(value)))

    def test_internal_examples_do_not_expand_public_input_limits(self):
        from server.code_block_runs import Proposal
        from server.jobs import TaskRequest
        request = 'x' * 12000
        self.assertEqual(Proposal(request=request, idempotency_key='description-limit').request, request)
        with self.assertRaises(ValidationError):
            Proposal(request=request + 'x', idempotency_key='description-limit')
        compiled = prompt(request)
        self.assertTrue(compiled.endswith(request))
        self.assertEqual(len(TaskRequest(prompt='x' * 20000, idempotency_key='public-limit').prompt), 20000)
        with self.assertRaises(ValidationError) as failure:
            TaskRequest(prompt='x' * 20001, idempotency_key='public-limit')
        self.assertEqual([(e['loc'], e['type']) for e in failure.exception.errors()],
                         [(('prompt',), 'string_too_long')])


if __name__ == '__main__':
    unittest.main()
