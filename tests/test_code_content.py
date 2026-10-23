import unittest
from datetime import date, timedelta
from uuid import uuid4

from server.code_content import validate, matches_task


class ContentContract(unittest.TestCase):
    def test_concrete_blocks_can_be_combined(self):
        identity = str(uuid4())
        blocks = [dict(kind='tasks', project_id=identity, scope='due'),
                  dict(kind='conversations', project_id=identity, scope='new', ids=[str(uuid4())]),
                  dict(kind='sources', scope='selected', refs=[dict(kind='note', id=str(uuid4()))]),
                  dict(kind='text', text='Anmerkung')]
        self.assertEqual(validate(blocks), blocks)

    def test_untrusted_shapes_and_foreign_scope_values_are_rejected(self):
        for blocks in ([], [dict(kind='unknown')], [dict(kind='text', text='\0')],
                       [dict(kind='tasks', scope='all')], [dict(kind='tasks', scope='open', path='/tmp')],
                       [dict(kind='tasks', scope='open', project_id='/tmp/project')],
                       [dict(kind='sources', scope='selected', refs=[dict(kind='note', id=str(uuid4()), revision=1)])],
                       [dict(kind='text', text='a')] * 7):
            with self.subTest(blocks=blocks), self.assertRaises(ValueError):validate(blocks)

    def test_due_filter_is_a_real_date_filter_not_a_text_guess(self):
        today = date(2026, 10, 23)
        row = dict(id=uuid4(), state='open', due=today + timedelta(days=7))
        self.assertTrue(matches_task(row, 'due', today=today))
        for due in (None, today - timedelta(days=1), today + timedelta(days=8)):
            self.assertFalse(matches_task({**row, 'due':due}, 'due', today=today))
        self.assertFalse(matches_task({**row, 'state':'completed'}, 'due', today=today))
        self.assertTrue(matches_task({**row, 'state':'completed'}, 'selected', [str(row['id'])]))

    def test_project_due_date_model_rejects_invalid_dates(self):
        from server.projects import EditItem
        from pydantic import ValidationError
        self.assertEqual(EditItem(revision=1,title='Test',due='2026-10-30').due,date(2026,10,30))
        with self.assertRaises(ValidationError):EditItem(revision=1,title='Test',due='2026-02-31')
