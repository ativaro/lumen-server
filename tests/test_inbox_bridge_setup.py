"""Only Lumen's authenticated person can claim or revisit one isolated service pair."""
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server


def test_personal_bridge_allocation(inbox_target, rust_server, tmp_path):
    a, _ = account()
    b, _ = account()
    c, _ = account()
    origin = "https://testserver"
    rust_server.rust_env.update(LUMEN_DATA=str(tmp_path), LUMEN_ORIGIN=origin)
    rust_server.rust_restart()
    route = "/api/inbox/bridges"
    def headers(who):
        return {**auth(who), "Origin": origin}
    def prepare(who, body=None):
        return rust_server.post(route+"/prepare", headers=headers(who), json=body or {})
    def read(who):
        return rust_server.get(route, headers=headers(who)).json()
    assert read(a) == read(b) == []
    assert prepare(a).status_code == 503
    root = tmp_path/"inbox-bridges"
    root.mkdir(exist_ok=True)
    pool = root/"pool.json"
    entries = [dict(id=str(uuid4()), mail=f"mail-{i}.invalid", dav=f"dav-{i}.invalid",
                    ca=f"fixture-ca-{i}", client=f"fixture-client-{i}") for i in range(2)]
    pool.write_text(json.dumps(entries))
    pool.chmod(0o600)
    assert prepare(a, {"owner":str(uuid4())}).status_code == 422
    assert rust_server.post(route+"/prepare", headers={**headers(a), "X-Lumen-CSRF":"invalid"}, json={}).status_code == 403
    with ThreadPoolExecutor(max_workers=4) as workers:
        responses = list(workers.map(prepare, [a,b,a,b]))
    assert [r.status_code for r in responses] == [200]*4, [(r.status_code,r.text[:100]) for r in responses]
    one,two,again,other = [r.json() for r in responses]
    assert one == again and two == other and one["id"] != two["id"]
    assert one["senders"] == [] and one["address"] == ""
    assert all("fixture" not in r.text and ".invalid" not in r.text for r in responses)
    assert read(a) == [one] and read(b) == [two]
    assert prepare(c).status_code == 503 and read(c) == []
    for p,stranger in [(one,b),(two,a)]:
        path=p["mail_login"].removeprefix(origin)
        assert rust_server.get(path,headers=headers(stranger)).status_code == 503
        assert rust_server.get(path).status_code == 401
        assert rust_server.post(path+"identity",headers=headers(stranger)).status_code == 422
    assert rust_server.get(one["dav_login"].removeprefix(origin),headers=headers(a)).status_code == 409
    rust_server.rust_restart()
    assert read(a) == [one] and prepare(b).json() == two
    assert not any(e["id"] in (root/"assignments").read_text() for e in entries)


def test_on_demand_pairs_keep_reservations_private(inbox_target, rust_server, tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import time

    route = "/api/inbox/bridges"
    people = [account()[0] for _ in range(4)]
    origin = "https://testserver"
    rust_server.rust_env.update(LUMEN_DATA=str(tmp_path), LUMEN_ORIGIN=origin)
    rust_server.rust_restart()
    root = tmp_path / "inbox-bridges"
    root.mkdir(exist_ok=True)
    pool = root / "pool.json"
    entries = [dict(id=str(uuid4()), mail=f"mail-{i}.invalid", dav=f"dav-{i}.invalid",
                    ca=f"fixture-ca-{i}", client=f"fixture-client-{i}") for i in range(2)]
    pool.write_text(json.dumps(entries))
    pool.chmod(0o600)
    executable = (Path("/usr/local/bin/lumen-backend") if os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") == "1"
                  else Path(os.environ.get("CARGO_TARGET_DIR", Path(__file__).resolve().parents[1]/"rust/target"))/"debug/lumen-backend")

    def operator(action, ok=True, **args):
        result = subprocess.run([str(executable), "update-probe", "capacity"], env=rust_server.rust_env,
                                input=json.dumps(dict(action=action, **args)), capture_output=True, text=True)
        assert (result.returncode == 0) == ok, result.stderr[:120]
        return json.loads(result.stdout) if ok else None

    def poll():
        return operator("poll", expires=int(time.time())+300)["pending"]

    def headers(index):
        return {**auth(people[index]), "Origin":origin}

    def prepare(index):
        answer = rust_server.post(route+"/prepare", headers=headers(index), json={})
        assert answer.status_code == 200, answer.text[:120]
        return answer.json()

    def profiles(index):
        return rust_server.get(route, headers=headers(index)).json()

    assert poll() == []
    a,b = prepare(0),prepare(1)
    previous = (root/"assignments").read_bytes()
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(prepare,[2,2,3,2])) == [{"provisioning":True}]*4
    requests = poll()
    assert len(set(requests)) == len(requests) == 2
    assert previous == (root/"assignments").read_bytes()
    assert all(i not in (root/"reservations").read_text() for i in requests)
    assert profiles(2) == profiles(3) == []
    rust_server.rust_restart()
    assert poll() == requests
    assert prepare(2) == {"provisioning":True}
    assert prepare(0) == a and prepare(1) == b
    operator("publish", ok=False, slot={**entries[0], "id":str(uuid4())})
    for i, request in enumerate(requests):
        cert,key = tmp_path/"cert",tmp_path/"key"
        subprocess.run(["openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1",
                        "-nodes","-days","1","-subj","/CN=fixture","-keyout",str(key),"-out",str(cert)],
                       check=True,capture_output=True)
        slot=dict(id=request,mail=f"personal-{i}.invalid",dav=f"address-{i}.invalid",
                  ca=cert.read_text(),client=cert.read_text()+key.read_text())
        operator("publish",ok=False,slot={**slot,"mail":entries[0]["mail"]})
        operator("publish",slot=slot)
        operator("publish",slot=slot)
        operator("publish",ok=False,slot={**slot,"mail":"changed.invalid"})
    assert poll() == [] and profiles(2) == profiles(3) == []
    assert rust_server.post(route+"/prepare",headers={**headers(2),"X-Lumen-CSRF":"bad"},json={}).status_code==403
    assert profiles(2) == []
    rust_server.rust_restart()
    with ThreadPoolExecutor(max_workers=3) as workers:
        c,d,again=list(workers.map(prepare,[2,3,2]))
    assert c == again and {c["id"],d["id"]} == set(requests)
    assert profiles(0)==[a] and profiles(1)==[b] and profiles(2)==[c] and profiles(3)==[d]
    assert len(json.loads(pool.read_text())) == 4 and poll()==[]
    assert rust_server.get(c["mail_login"].removeprefix(origin),headers=headers(3)).status_code==503
    pool.write_text(json.dumps(entries))
    assert rust_server.post(route+"/prepare",headers=headers(2),json={}).status_code==503
    assert poll()==[]
