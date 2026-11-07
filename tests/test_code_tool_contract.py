import json
import pytest
from server.code_tool import spec, instructions, editing


def test_general_inputs_and_outputs_keep_the_existing_wire_contract():
    value = dict(input='Notizen und Termine aus meinem Projekt', output='Ein Wochenplan und eine neue Aufgabe', rules=['Priorisiere offene Punkte.'])
    assert spec(json.dumps(value)) == value
    assert instructions(value) == 'Eingabe: Notizen und Termine aus meinem Projekt\n\n1. Priorisiere offene Punkte.\n\nErgebnis: Ein Wochenplan und eine neue Aufgabe'


def test_optional_descriptions_and_more_than_eight_rules_are_supported():
    value = dict(input='', output='', rules=[f'Prüfe Punkt {i}.' for i in range(12)])
    assert instructions(value) == '\n'.join(f'{i+1}. {rule}' for i, rule in enumerate(value['rules']))
    assert editing(dict(definition=dict(prompt='Mein bestehender Auftrag'))) == dict(input='', output='', rules=['Mein bestehender Auftrag'])


@pytest.mark.parametrize('change', [dict(input=[]), dict(output=False), dict(input='Text\0'), dict(rules=[]), dict(rules=['']), dict(rules=[1]), dict(rules=['Text\0'])])
def test_invalid_tool_values_are_still_rejected(change):
    with pytest.raises(ValueError):
        spec(json.dumps(dict(input='', output='', rules=['Prüfen'], **{}) | change))
