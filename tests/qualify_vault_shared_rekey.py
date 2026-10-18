"""Synthetic real-KDBX shared rotation; ONLY run via check_vault_isolated.py.

Uses the existing readonly Node/dependency mounts and owned Unix PostgreSQL.
This is API + VaultSession evidence, not a browser, native broker or hardware run.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
import pytest

from server.app import app
from test_auth import account


REPO = Path(__file__).resolve().parents[1]
OLD = "Q09 synthetic original shared passphrase"
NEW = "Q09 synthetic replacement shared passphrase"

NODE = r"""
import assert from 'node:assert/strict';
import {readFileSync,writeFileSync} from 'node:fs';
import {VaultSession,text} from '__VAULT_CRYPTO__';
const root=process.env.Q09_CASE, mode=process.env.Q09_MODE;
const old=process.env.Q09_OLD, next=process.env.Q09_NEW;
const bytes=name=>{const b=readFileSync(root+'/'+name+'.kdbx');
 return b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength)};
const save=async(v,name)=>writeFileSync(root+'/'+name+'.kdbx',Buffer.from(await v.save()));
const fields=n=>({Title:'Q09 shared synthetic',UserName:'q09@example.test',
 Password:'SYNTHETIC-Q09-SECRET-'+n,URL:'https://example.test/login',
 Notes:'Synthetic history\nretained across rekey',CustomProtected:'SYNTHETIC-Q09-CUSTOM',LumenType:'login'});
const open=async(name,password)=>{const v=new VaultSession();await v.open(bytes(name),password);return v};
const check=(v,id,current,history)=>{
 assert.equal(v.list().length,1);
 const full=v.get(id,true).fields;
 for(const [key,value] of Object.entries(fields(current))) assert.equal(full[key],value);
 assert.equal(v.get(id).history,history.length);
 assert(!JSON.stringify(v.get(id)).includes('SYNTHETIC-Q09-SECRET'));
 const e=[...v.db.getDefaultGroup().allEntries()].find(e=>e.uuid.id===id);
 for(let i=0;i<history.length;i++) for(const [key,value] of Object.entries(fields(history[i])))
  assert.equal(text(e.history[i],key),value);
};
if(mode==='create'){
 const a=new VaultSession();await a.create(old,'Q09 shared synthetic');
 const id=a.put(null,fields(1));await save(a,'v1');
 a.put(id,fields(2));await save(a,'v2');
 writeFileSync(root+'/fixture.json',JSON.stringify({id}));
}else{
 const {id}=JSON.parse(readFileSync(root+'/fixture.json','utf8'));
 if(mode==='editor'){
  // Two independent sessions load the bytes B actually downloaded through the API.
  const b=await open('b-v2',old);check(b,id,2,[1]);
  b.put(id,fields(3));await save(b,'v3');
  const stale=await open('b-v2',old);stale.put(id,fields('offline'));
  await save(stale,'old-branch');
 }else if(mode==='rotate'){
  const a=await open('a-v3',old);check(a,id,3,[1,2]);
  const oldBundle=await a.credentials();
  await assert.rejects(a.rekey(old));
  await a.rekey(next);await save(a,'rotated');
  const rotated=bytes('rotated');
  await assert.rejects(new VaultSession().open(rotated,old));
  await assert.rejects(new VaultSession().openCredential(rotated,oldBundle));
  check(await open('rotated',next),id,3,[1,2]);
 }else if(mode==='after'){
  // Fresh process and fresh session: no in-memory pre-rotation database survives.
  const b=await open('b-rotated',next);check(b,id,3,[1,2]);
  await assert.rejects(new VaultSession().open(bytes('b-rotated'),old));
  b.put(id,fields(4));await save(b,'v5');
  const stale=await open('b-rotated',next);stale.put(id,fields('new-offline'));
  await save(stale,'new-branch');
 }else if(mode==='verify'){
  for(const [name,value,history,password] of [
   ['owner-v1',1,[],old],['owner-v2',2,[1],old],['owner-v3',3,[1,2],old],
   ['owner-old-branch','offline',[1,2],old],['fresh-rotated',3,[1,2],next],
   ['fresh-head',4,[1,2,3],next],['fresh-branch','new-offline',[1,2,3],next]]){
    const v=await open(name,password);check(v,id,value,history);
    assert(!Buffer.from(bytes(name)).includes(Buffer.from('SYNTHETIC-Q09-SECRET')));
  }
  // Retained pre-revocation ciphertext is deliberately NOT made unreadable remotely.
  check(await open('reader-cached-v2',old),id,2,[1]);
  await assert.rejects(new VaultSession().open(bytes('fresh-head'),old));
 }else throw Error('Unknown synthetic mode');
}
console.log('PASS: synthetic shared KDBX '+mode);
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def shared_case(request, tmp_path):
    # Guard before resolving the existing DB/storage fixture, even if run by mistake.
    run = Path("/qualification/run")
    assert run.is_dir() and tmp_path.is_relative_to(run)
    assert Path(os.environ["HOME"]).is_relative_to(run)
    assert Path(conninfo_to_dict(os.environ["LUMEN_DATABASE_URL"])["host"]).is_relative_to(run)
    assert not Path("/home/user/.ssh").exists()
    assert Path(os.environ["LUMEN_RESTORE_NODE"]).is_file()
    request.getfixturevalue("vault_storage")
    return tmp_path


def login(user):
    client = TestClient(app, client=(uuid4().hex, 50000))
    response = client.post(
        "/api/auth/login",
        json={"email": user["email"], "password": "a sufficiently long test phrase"},
        headers={"Origin": "http://testserver"},
    )
    assert response.status_code == 200
    client.headers.update({"Origin": "http://testserver", "X-Lumen-CSRF": response.json()["csrf"]})
    return client


def test_real_shared_rekey_epoch_cas_revocation_and_complete_history(shared_case):
    case = shared_case
    source_paths = (
        "tests/qualify_vault_shared_rekey.py",
        "scripts/check_vault_isolated.py",
        "tests/conftest.py",
        "server/vault_shared.py",
        "server/vault_storage.py",
        "server/storage.py",
        "server/auth.py",
        "server/mobile_devices.py",
        "server/migrations/060_shared_vaults.sql",
        "web/src/vault-crypto.ts",
        "web/package-lock.json",
        "web/node_modules/kdbxweb/dist/kdbxweb.js",
    )
    source_hashes = {p: digest(REPO / p) for p in source_paths}
    script = case / "shared.mts"
    script.write_text(NODE.replace("__VAULT_CRYPTO__", (REPO / "web/src/vault-crypto.ts").as_uri()))

    def node(mode):
        env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG")}
        env.update(Q09_CASE=str(case), Q09_MODE=mode, Q09_OLD=OLD, Q09_NEW=NEW, UV_THREADPOOL_SIZE="1")
        result = subprocess.run(
            [
                os.environ["LUMEN_RESTORE_NODE"],
                "--max-old-space-size=128",
                "--disable-wasm-trap-handler",
                "--v8-pool-size=1",
                "--experimental-strip-types",
                str(script),
            ],
            env=env,
            capture_output=True,
            timeout=90,
        )
        assert result.returncode == 0, result.stderr.decode(errors="replace")[-2000:]
        assert result.stdout == ("PASS: synthetic shared KDBX " + mode + "\n").encode()

    owner, owner_user = account()
    editor, editor_user = account()
    reader, reader_user = account()
    stranger, _ = account()
    vault = owner.post("/api/vault/shared", json={"title": "Q09 synthetic rotation"})
    assert vault.status_code == 200 and vault.json()["epoch"] == 1
    root = "/api/vault/shared/" + vault.json()["id"]
    versions = root + "/versions"
    for user, role in [(editor_user, "editor"), (reader_user, "reader")]:
        assert owner.post(root + "/members", json={"email": user["email"], "role": role}).status_code == 200
    assert stranger.get(versions).status_code == 404

    def put(client, name, epoch, expected=None, revoke=None, identity=None):
        identity = identity or str(uuid4())
        query = {"epoch": epoch}
        if expected:
            query["expected"] = expected
        if revoke:
            query["revoke"] = str(revoke)
        return identity, client.post(
            versions + "/" + identity, params=query, content=(case / (name + ".kdbx")).read_bytes()
        )

    def download(client, identity, name):
        response = client.get(f"{versions}/{identity}/content")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        content = response.content
        listing = client.get(versions)
        assert listing.status_code == 200
        metadata = next(row for row in listing.json() if row["id"] == identity)
        assert metadata["size"] == len(content)
        assert metadata["sha256"] == hashlib.sha256(content).hexdigest()
        (case / (name + ".kdbx")).write_bytes(content)
        return hashlib.sha256(content).hexdigest()

    node("create")
    v1, response = put(owner, "v1", 1)
    assert response.status_code == 200 and response.json()["applied"]
    v2, response = put(owner, "v2", 1, v1)
    assert response.status_code == 200 and response.json()["applied"]
    download(editor, v2, "b-v2")
    download(reader, v2, "reader-cached-v2")
    assert put(reader, "v2", 1, v2)[1].status_code == 403
    assert reader.delete(versions + "/" + v1).status_code == 403
    node("editor")
    v3, response = put(editor, "v3", 1, v2)
    assert response.status_code == 200 and response.json()["applied"]
    old_branch, response = put(editor, "old-branch", 1, v2)
    assert response.status_code == 200 and not response.json()["applied"]
    assert response.json()["head"]["id"] == v3
    download(owner, v3, "a-v3")
    node("rotate")
    assert put(owner, "rotated", 1, v2, reader_user["id"])[1].status_code == 409
    assert put(owner, "v3", 1, v3, reader_user["id"])[1].status_code == 422
    assert reader.get(versions).status_code == 200  # Failed attempts must not revoke.
    assert owner.get("/api/vault/shared").json()[0]["epoch"] == 1
    rotated, response = put(owner, "rotated", 1, v3, reader_user["id"])
    assert response.status_code == 200 and response.json()["applied"]
    assert response.json()["version"]["epoch"] == 2
    replay = put(owner, "rotated", 1, v3, reader_user["id"], rotated)[1]
    assert replay.status_code == 200 and replay.json()["applied"]
    assert put(owner, "v3", 1, v3, reader_user["id"], rotated)[1].status_code == 409

    owner.close()
    editor.close()
    reader.close()
    owner, editor, reader = [login(u) for u in (owner_user, editor_user, reader_user)]
    assert reader.get("/api/vault/shared").json() == []
    assert reader.get(versions).status_code == 404
    assert reader.get(root + "/members").status_code == 404
    for identity in (v1, v2, v3, old_branch, rotated):
        assert reader.get(f"{versions}/{identity}/content").status_code == 404
    assert put(reader, "rotated", 2, rotated)[1].status_code == 404
    for identity in (v1, v2, v3, old_branch):
        assert editor.get(f"{versions}/{identity}/content").status_code == 404
    rows = editor.get(versions).json()
    assert [(r["id"], r["epoch"], r["current"]) for r in rows] == [(rotated, 2, True)]
    assert put(editor, "old-branch", 1, rotated)[1].status_code == 409
    download(editor, rotated, "b-rotated")
    node("after")
    v5, response = put(editor, "v5", 2, rotated)
    assert response.status_code == 200 and response.json()["applied"]
    new_branch, response = put(editor, "new-branch", 2, rotated)
    assert response.status_code == 200 and not response.json()["applied"]
    assert response.json()["head"]["id"] == v5
    rows = owner.get(versions).json()
    assert len(rows) == 7 and [r["id"] for r in rows if r["current"]] == [v5]
    assert owner.get("/api/vault/shared").json()[0]["epoch"] == 2
    for identity, name, original in [
        (v1, "owner-v1", "v1"),
        (v2, "owner-v2", "v2"),
        (v3, "owner-v3", "v3"),
        (old_branch, "owner-old-branch", "old-branch"),
    ]:
        assert download(owner, identity, name) == digest(case / (original + ".kdbx"))
    fresh = login(editor_user)
    for identity, name in [(rotated, "fresh-rotated"), (v5, "fresh-head"), (new_branch, "fresh-branch")]:
        download(fresh, identity, name)
    node("verify")
    assert source_hashes == {p: digest(REPO / p) for p in source_paths}
    print(
        json.dumps(
            {
                "proof": "Q09 real shared KDBX rotation",
                "source_sha256": source_hashes,
                "versions": len(rows),
                "epoch": 2,
                "node_processes": 5,
                "fresh_http_clients": 4,
                "history_before_and_after_rekey": [1, 2, 3],
                "checks": "reader/revoked/stranger, stale CAS, old epoch, replay, wrong old key and bundle, complete fields/history, owner old versions",
                "limit": "Retained old ciphertext remains decryptable with old key; no browser/hardware proof",
            }
        )
    )
