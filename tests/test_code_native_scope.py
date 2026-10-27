import pytest
from fastapi import HTTPException
from server.code_native_tools import NAMES, scope


def test_project_capability_cannot_read_the_whole_lumen_account():
    for name in ('lumen_notes_search', 'lumen_vault_request', 'lumen_project_create'):
        with pytest.raises(HTTPException) as error:
            scope({'_code_project': True, '_code_mode': 'build'}, name)
        assert error.value.status_code == 403


def test_project_tools_do_not_leak_into_ordinary_conversations():
    for name in NAMES:
        with pytest.raises(HTTPException):
            scope({}, name)


def test_bounded_wait_is_shared_with_build_but_not_read_only_plan():
    scope({}, 'lumen_wait')
    scope({'_code_project': True, '_code_mode': 'build'}, 'lumen_wait')
    with pytest.raises(HTTPException):
        scope({'_code_project': True, '_code_mode': 'plan'}, 'lumen_wait')


def test_plan_reads_selected_material_but_cannot_start_or_stop_commands():
    plan = {'_code_project': True, '_code_mode': 'plan'}
    scope(plan, 'lumen_code_material_read')
    scope(plan, 'lumen_code_process_status')
    for name in ('lumen_code_ports', 'lumen_code_process_start', 'lumen_code_process_stop', 'lumen_code_result'):
        with pytest.raises(HTTPException):
            scope(plan, name)
