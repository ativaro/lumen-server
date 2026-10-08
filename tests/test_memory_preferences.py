from test_auth import account
from server.db import connection
from server.memory_retrieval import memories


def test_settings_are_private_revision_bound_and_gate_retrieval():
    a, user = account()
    b, _ = account()
    initial = a.get("/api/memory/preferences").json()
    assert initial == dict(enabled=False, learn=False, solutions=True, automatic=False, revision=0)
    doc = a.post(
        "/api/documents",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            kind="memory",
            title="Sample",
            body="Synthetic memory",
            confirmed=True,
        ),
    ).json()
    assert a.get("/api/memory/preferences").json()["enabled"]
    changed = a.put("/api/memory/preferences", json=initial)
    assert changed.status_code == 200 and changed.json()["revision"] == 1
    assert a.put("/api/memory/preferences", json=initial).status_code == 409
    assert b.get("/api/memory/preferences").json()["revision"] == 0
    with connection(user["id"]) as db:
        assert memories(db, user["workspace_id"], "", browse=True) == []
    changed = a.put("/api/memory/preferences", json=dict(changed.json(), enabled=True)).json()
    with connection(user["id"]) as db:
        assert [str(r["id"]) for r in memories(db, user["workspace_id"], "", browse=True)] == [doc["id"]]


def test_shared_learning_contract_is_identical_and_requires_exact_evidence():
    from pathlib import Path
    from server.memory_learning import validated_items

    canonical = Path(__file__).resolve().parents[1] / "server/memory_learning.py"
    desktop = canonical.parents[2] / "lumen-search-qml/files/memory_learning.py"
    if desktop.exists():
        assert canonical.read_bytes() == desktop.read_bytes()
    fact = dict(title="回答", text="短く答える。", evidence="短く", kind="preference", scope="global")
    assert len(validated_items([fact], "短く")) == 1
    assert validated_items([fact], "長く") == []
    solution = dict(fact, kind="solution", confirmed=True, source_answer="previous")
    context = dict(id="previous", answer="Verified prior answer")
    assert len(validated_items([solution], "短く", context)) == 1
    assert validated_items([solution], "短く", context, solutions=False) == []
