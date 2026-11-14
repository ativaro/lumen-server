"""Proposal contracts; generated drafts pass through the native draft reader, no model fixture."""
import copy
import json
import unittest
from pydantic import ValidationError
from code_proposal_oracle import generated, prompt


def draft(value):
    return {'version': 3, 'nodes': [
        {'id': '0' * 31 + '1', 'kind': 'manual', 'title': 'Synthetic start',
         'config': json.dumps(value)},
        {'id': '0' * 31 + '2', 'kind': 'save_note', 'title': 'Save result',
         'config': 'Synthetic result'}]}


class ProposalContract(unittest.TestCase):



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
        from uuid import uuid4
        from task_oracle import TaskRequest
        from test_auth import account
        request = 'x' * 12000
        client, _ = account()
        url = '/api/code-library/block-proposal'
        self.assertEqual(client.post(url, json={'request': request, 'idempotency_key': uuid4().hex}).status_code, 200)
        self.assertEqual(client.post(url, json={'request': request + 'x', 'idempotency_key': uuid4().hex}).status_code, 422)
        compiled = prompt(request)
        self.assertTrue(compiled.endswith(request))
        self.assertEqual(len(TaskRequest(prompt='x' * 20000, idempotency_key='public-limit').prompt), 20000)
        with self.assertRaises(ValidationError) as failure:
            TaskRequest(prompt='x' * 20001, idempotency_key='public-limit')
        self.assertEqual([(e['loc'], e['type']) for e in failure.exception.errors()],
                         [(('prompt',), 'string_too_long')])


if __name__ == '__main__':
    unittest.main()
