"""Per-task model choice uses the current native catalogue without inference."""
import pytest
from server import jobs
from server.data_ownership import DataOwner
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider_models import runtime as runtime, configured
from test_rust_task_create import body


@pytest.mark.parametrize("kind", ["assistant", "radio_script", "meeting_summary"])
def test_native_task_model_is_selected_explicitly_and_fingerprinted(runtime,kind):
    client,_=runtime
    owner,user=configured()
    request=body(model="other/two",kind=kind)
    response=client.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    assert response.json()["model"]=="other/two"
    assert response.json()["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))


def test_native_task_unknown_or_malformed_model_is_rejected(runtime):
    client,_=runtime
    owner,_=configured()
    for model,status in [("not-a-model",422),("fixture/missing",400)]:
        result=client.post("/api/tasks",headers=auth(owner),json=body(model=model))
        assert result.status_code==status,result.text


def test_native_mobile_task_can_use_the_authorized_catalogue(runtime):
    from test_mobile_scopes import paired_mobile
    from server import engine
    client,_=runtime
    _,user,mobile,_=paired_mobile()
    engine.store_provider(user["id"],dict(provider="fixture",api_key="synthetic-mobile-key",model="fixture/one"))
    result=client.post("/api/tasks",headers=auth(mobile),json=body(model="fixture/one"))
    assert result.status_code==200,result.text
