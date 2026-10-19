"""Pure condition contracts; run with unittest without database fixtures."""
import copy
import json
import math
import unittest

from server.code_conditions import FIELDS, OPERATORS, evaluate, validate


def leaf(field='text', op='equals', value='ready'):
    return dict(field=field, op=op, value=value)


class ConditionsV3Test(unittest.TestCase):
    def test_typed_nested_groups_and_casefold(self):
        value = {'all': [leaf(value='STRASSE'), {'any': [
            leaf('size', 'at_least', 10), leaf('has_attachment', value=True)
        ]}, {'not': leaf('success', value=False)}]}
        self.assertTrue(evaluate(value, {'text': 'Straße', 'size': 12, 'success': True}))
        self.assertFalse(evaluate(value, {'text': 'Straße', 'size': 1, 'success': True}))
        self.assertFalse(evaluate(value, {'text': 'Straße', 'size': 12, 'success': False}))

    def test_all_text_operators_are_case_insensitive(self):
        for op, expected in [('equals', 'STRASSE.TXT'), ('contains', 'SSE'),
                             ('starts_with', 'STRA'), ('ends_with', '.TXT')]:
            with self.subTest(op=op):
                self.assertTrue(evaluate(leaf('filename', op, expected), {'filename': 'Straße.txt'}))
                self.assertFalse(evaluate(leaf('filename', op, expected), {'filename': 123}))

    def test_numeric_comparisons_and_actual_types(self):
        for op, expected in [('equals', 10.0), ('greater', 9), ('less', 11),
                             ('at_least', 10), ('at_most', 10)]:
            with self.subTest(op=op):
                value = leaf('size', op, expected)
                self.assertTrue(evaluate(value, {'size': 10}))
                for actual in [True, '10', math.nan, math.inf, -math.inf]:
                    self.assertFalse(evaluate(value, {'size': actual}))

    def test_large_integers_remain_finite_without_float_conversion(self):
        large = 10 ** 400
        value = leaf('size', value=large)
        self.assertIs(validate(value), value)
        self.assertTrue(evaluate(value, {'size': large}))
        self.assertTrue(evaluate(leaf('size', 'greater', 0), {'size': large}))
        self.assertFalse(evaluate(leaf('size', 'greater', large), {'size': 0}))

    def test_boolean_comparison_does_not_coerce(self):
        for expected in (True, False):
            value = leaf('matched', value=expected)
            self.assertTrue(evaluate(value, {'matched': expected}))
            for actual in [int(expected), str(expected), None]:
                self.assertFalse(evaluate(value, {'matched': actual}))

    def test_missing_fields_and_exists(self):
        for field, expected in [('text', 'ready'), ('size', 0), ('success', False)]:
            self.assertFalse(evaluate(leaf(field, value=expected), {}))
        for actual in (None, ''):
            self.assertFalse(evaluate(leaf(op='exists', value=True), {'text': actual}))
            self.assertTrue(evaluate(leaf(op='exists', value=False), {'text': actual}))
        for field, actual in [('size', 0), ('success', False), ('text', 'ready')]:
            self.assertTrue(evaluate(leaf(field, 'exists', True), {field: actual}))
        self.assertTrue(evaluate(leaf(op='exists', value=False), {}))

    def test_field_availability_and_unknown_fields(self):
        self.assertIn('item_index', FIELDS)
        self.assertIn('exists', OPERATORS['boolean'])
        value = {'all': [leaf(), leaf('result', value='done')]}
        validate(value, {'text', 'result'})
        for invalid, available in [(value, {'text'}), (leaf('future'), None),
                                   (leaf(['text']), None)]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    validate(invalid, available)

    def test_strict_keys_and_operator_types(self):
        invalid = [None, [], {}, {'all': [], 'any': []},
                   {**leaf(), 'extra': True}, {'not': leaf(), 'extra': True},
                   {'field': 'text', 'op': 'equals'}, leaf(op='greater', value='x'),
                   leaf('size', 'contains', 1), leaf('success', 'greater', True),
                   leaf(op=['equals']), leaf(op='exists', value=1)]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(value)

    def test_expected_types_and_finite_numbers(self):
        for expected in [True, '1', None, math.nan, math.inf, -math.inf]:
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                validate(leaf('hour', value=expected))
        for expected in [0, 1, 'true', None]:
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                validate(leaf('has_attachment', value=expected))
        for expected in [False, None, 'bad\0text']:
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                validate(leaf(value=expected))

    def test_group_size_and_depth_bounds(self):
        for name in ('all', 'any'):
            validate({name: [leaf()] * 8})
            for rows in ([], [leaf()] * 9, leaf()):
                with self.subTest(name=name, rows=rows), self.assertRaises(ValueError):
                    validate({name: rows})
        value = leaf()
        for _ in range(4):
            value = {'not': value}
        validate(value)
        with self.assertRaises(ValueError):
            validate({'not': value})
        cyclic = {}
        cyclic['not'] = cyclic
        with self.assertRaises(ValueError):
            validate(cyclic)

    def test_text_and_total_json_size_bounds(self):
        validate(leaf(value='x' * 2000))
        with self.assertRaises(ValueError):
            validate(leaf(value='x' * 2001))
        with self.assertRaises(ValueError):
            validate({'all': [leaf(value='x' * 1500)] * 8})

    def test_condition_budget_counts_compact_utf8_bytes_at_the_boundary(self):
        wire = lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        value = {'all': [leaf(value='ä' * 2000), leaf(value='ä' * 2000), leaf(value='')]}
        remaining = 12000 - len(wire(value))
        value['all'][-1]['value'] = 'ä' * (remaining // 2) + 'a' * (remaining % 2)
        self.assertLessEqual(len(value['all'][-1]['value']), 2000)
        self.assertEqual(len(wire(value)), 12000)
        self.assertIs(validate(value), value)
        value['all'][-1]['value'] += 'a'
        self.assertEqual(len(wire(value)), 12001)
        with self.assertRaises(ValueError): validate(value)

    def test_validation_and_evaluation_preserve_inputs(self):
        value = {'all': [leaf(), leaf('success', value=True)]}
        data = {'text': 'READY', 'success': True, 'unused': ['keep']}
        before = copy.deepcopy((value, data))
        available = {'text', 'success'}
        self.assertIs(validate(value, available), value)
        self.assertTrue(evaluate(value, data))
        self.assertEqual((value, data), before)
        self.assertEqual(available, {'text', 'success'})


if __name__ == '__main__':
    unittest.main()
