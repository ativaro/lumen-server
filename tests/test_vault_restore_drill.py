"""Real local Restic/pg_dump drill; run ONLY through check_vault_isolated.py.

Requires readonly LUMEN_RESTORE_NODE and LUMEN_RESTORE_RESTIC tools. The harness
must expose the existing web/node_modules symlink target readonly. No production
copy, Docker, TCP, client keychain, TLS or external storage service is exercised.
"""

import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.db import connection, migrate
from server.engine import cipher
from test_auth import account


REPO = Path(__file__).resolve().parents[1]
RESTIC_SHA256 = "01143daba61a1dc8afb0cb3d03ba83e6b118f55b6b146b27473a09efc3df13d6"
PERSONAL = "/api/vault/personal/versions"
NATIVE = "/bridge/vault"
LOGIN_PASSWORD = "a sufficiently long test phrase"
# This is a synthetic recovery passphrase, deliberately NOT server configuration.
MASTER = "Q10 synthetic separately retained recovery passphrase"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files(root):
    return {str(p.relative_to(root)): digest(p) for p in sorted(root.rglob("*")) if p.is_file()}


def verify_bundle(bundle):
    expected = json.loads((bundle / "manifest.json").read_text())
    observed = files(bundle)
    del observed["manifest.json"]
    assert observed == expected, "Restored bundle hash mismatch"


def command(*args, env=None, cwd=None, succeeds=True):
    # Do not echo arguments, database dumps, credential files or child stderr.
    result = subprocess.run(args, env=env or dict(os.environ), cwd=cwd,
                            capture_output=True, timeout=90)
    if (result.returncode == 0) != succeeds:
        # This drill has only synthetic data; retain bounded diagnostics, never stdout.
        raise AssertionError("Synthetic restore subprocess failed: " + result.stderr.decode(errors="replace")[-2000:])
    return result.stdout


def logged_in(email):
    client = TestClient(app, client=(uuid4().hex, 50000))
    reply = client.post("/api/auth/login", json={"email": email, "password": LOGIN_PASSWORD},
                        headers={"Origin": "http://testserver"})
    assert reply.status_code == 200
    client.headers.update({"Origin": "http://testserver", "X-Lumen-CSRF": reply.json()["csrf"]})
    return client


def native_client(token):
    return TestClient(app, headers={"Authorization": "Bearer " + token})


def assert_rights(owner, stranger, reader, native, revoked, restricted, identities, shared):
    assert stranger.get(PERSONAL).json() == []
    assert native.get(NATIVE).status_code == 200
    assert revoked.get(NATIVE).status_code == 401
    assert restricted.get(NATIVE).status_code == 403
    for identity in identities:
        assert stranger.get(f"{PERSONAL}/{identity}/content").status_code == 404
        assert stranger.delete(f"{PERSONAL}/{identity}").status_code == 404
    assert stranger.get(shared + "/versions").status_code == 404
    assert reader.get(shared + "/versions").status_code == 200
    assert reader.post(shared + f"/versions/{uuid4()}?epoch=1", content=b"denied").status_code == 403
    assert owner.get(PERSONAL).status_code == 200


NODE = r"""
import assert from 'node:assert/strict';
import {readFileSync,writeFileSync} from 'node:fs';
import {VaultSession,text} from '__VAULT_CRYPTO__';
const root=process.env.Q10_CASE, password=process.env.Q10_MASTER;
const bytes=p=>{const b=readFileSync(p);return b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength)};
const fieldset=n=>({Title:'Synthetic restore entry',UserName:'q10@example.test',
 Password:'SYNTHETIC-Q10-SECRET-'+n,URL:'https://example.test/login',
 Notes:'Synthetic multi-line\nhistory survives',CustomProtected:'SYNTHETIC-Q10-CUSTOM',LumenType:'login'});
if(process.env.Q10_MODE==='create'){
 const v=new VaultSession(); await v.create(password,'Q10 synthetic restore');
 const id=v.put(null,fieldset(1));writeFileSync(root+'/first.kdbx',Buffer.from(await v.save()));
 v.put(id,fieldset(2));writeFileSync(root+'/second.kdbx',Buffer.from(await v.save()));
 const branch=new VaultSession();await branch.open(bytes(root+'/first.kdbx'),password);
 branch.put(id,fieldset('offline'));writeFileSync(root+'/branch.kdbx',Buffer.from(await branch.save()));
 writeFileSync(root+'/fixture.json',JSON.stringify({id}));
}else if(process.env.Q10_MODE==='final'){
 const v=new VaultSession();await v.open(bytes(root+'/roundtrip.kdbx'),password);
 const id=v.list()[0].id;
 assert.equal(v.get(id,true).fields.Password,fieldset(3).Password);
 assert.equal(v.get(id).history,2);
 const e=[...v.db.getDefaultGroup().allEntries()][0];
 assert.deepEqual(e.history.map(h=>text(h,'Password')),
  [fieldset(1).Password,fieldset(2).Password]);
}else{
 const fixture=JSON.parse(readFileSync(root+'/fixture.json','utf8'));
 for(const [name,value,hist] of [['first',1,0],['second',2,1],['branch','offline',1]]){
  const data=bytes(root+'/'+name+'.kdbx');const v=new VaultSession();await v.open(data,password);
  assert.deepEqual(Object.fromEntries(Object.entries(v.get(fixture.id,true).fields)
   .filter(([k])=>k!=='LumenApiEnabled')),fieldset(value));
  assert.equal(v.get(fixture.id).history,hist);
  const e=[...v.db.getDefaultGroup().allEntries()].find(e=>e.uuid.id===fixture.id);
  if(hist) assert.deepEqual(Object.fromEntries([...e.history[0].fields.keys()]
   .filter(k=>k!=='LumenApiEnabled').map(k=>[k,text(e.history[0],k)])),fieldset(1));
  assert(!JSON.stringify(v.get(fixture.id)).includes('SYNTHETIC-Q10-SECRET'));
  await assert.rejects(new VaultSession().open(data,'wrong recovery passphrase'));
 }
 const next=new VaultSession();await next.open(bytes(root+'/second.kdbx'),password);
 next.put(fixture.id,fieldset(3));
 writeFileSync(root+'/roundtrip.kdbx',Buffer.from(await next.save()));
}
console.log('PASS: synthetic encrypted fields and complete history');
"""


def test_fresh_encrypted_restic_restore_preserves_vault_versions_rights_and_history(monkeypatch, tmp_path, capsys):
    run = Path("/qualification/run")
    # Fail before DB access outside the owned Q02 environment, even if called by mistake.
    assert run.is_dir() and tmp_path.is_relative_to(run)
    assert Path(os.environ["HOME"]).is_relative_to(run)
    original = os.environ["LUMEN_DATABASE_URL"]
    source_options = conninfo_to_dict(original)
    assert Path(source_options["host"]).is_relative_to(run)
    assert not Path("/home/user/.ssh").exists()
    restic = Path(os.environ["LUMEN_RESTORE_RESTIC"])
    node = Path(os.environ["LUMEN_RESTORE_NODE"])
    assert digest(restic) == RESTIC_SHA256
    assert node.is_file()
    source_paths = ("scripts/check_vault_isolated.py", "tests/test_vault_restore_drill.py",
                    "server/db.py", "server/vault_sync.py", "server/vault_shared.py",
                    "server/vault_storage.py", "server/storage.py", "server/storage_crypto.py",
                    "web/src/vault-crypto.ts", "web/package-lock.json")
    source_hashes = {p: digest(REPO / p) for p in source_paths}
    source_name = "q10_source_" + uuid4().hex
    source_dsn = make_conninfo(original, dbname=source_name)
    source_removed = False
    started = False
    restore_data = tmp_path / "fresh-pg"
    restore_socket = tmp_path / "socket"
    restore_socket.mkdir()
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(source_name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", source_dsn)
    try:
        migrate()
        # Exactly the explicit filesystem fixture placement exception used in conftest.
        # A physical dedicated disk is not simulated by this bounded tmpfs drill.
        from server import storage, vault_storage
        monkeypatch.setattr(storage, "dedicated", lambda row: row)
        monkeypatch.setattr(vault_storage, "dedicated", lambda row: row)
        bundle = tmp_path / "bundle"
        store = bundle / "objects"
        store.mkdir(parents=True, mode=0o700)
        (store / ".lumen-storage").write_text("q10-synthetic")
        server_key = secrets.token_hex(32)
        monkeypatch.setenv("LUMEN_SECRET_KEY", server_key)
        monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"q10": {"path": str(store), "marker": "q10-synthetic"}}))
        target_id = str(uuid4())
        with connection() as db:
            db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent,encryption_enabled) VALUES(%s,'Q10 synthetic','filesystem',%s,now(),0,0,true)",
                       (target_id, cipher().encrypt(b'{"root":"q10"}').decode()))
            db.execute("INSERT INTO storage_classes VALUES('vault',%s)", (target_id,))
        owner, owner_user = account()
        stranger, stranger_user = account()
        reader, reader_user = account()
        devices = [owner.post("/api/devices", json={"name": "Q10 synthetic", "capabilities": caps}).json()
                   for caps in (["vault_sync"], ["vault_sync"], ["backup"])]
        native, revoked, restricted = [native_client(d["token"]) for d in devices]
        owner.delete("/api/devices/" + devices[1]["id"]).raise_for_status()
        case = tmp_path / "source-client"
        case.mkdir()
        script = tmp_path / "fixture.mts"
        script.write_text(NODE.replace("__VAULT_CRYPTO__", (REPO / "web/src/vault-crypto.ts").as_uri()))
        child_env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG")}
        node_env = dict(child_env, Q10_CASE=str(case), Q10_MASTER=MASTER, Q10_MODE="create", UV_THREADPOOL_SIZE="1")
        node_args = (str(node), "--max-old-space-size=128", "--disable-wasm-trap-handler", "--experimental-strip-types", str(script))
        command(*node_args, env=node_env)
        names = ("first", "second", "branch")
        blobs = {n: (case / f"{n}.kdbx").read_bytes() for n in names}
        identities = {n: str(uuid4()) for n in names}
        a, b, c = [identities[n] for n in names]
        assert owner.post(f"{PERSONAL}/{a}", content=blobs["first"]).json()["applied"]
        assert native.get(f"{NATIVE}/{a}/content").content == blobs["first"]
        assert native.post(f"{NATIVE}/{b}?expected={a}", content=blobs["second"]).json()["applied"]
        assert owner.get(f"{PERSONAL}/{b}/content").content == blobs["second"]
        stale = owner.post(f"{PERSONAL}/{c}?expected={a}", content=blobs["branch"]).json()
        assert not stale["applied"] and stale["head"]["id"] == b
        assert native.post(f"{NATIVE}/{b}?expected={a}", content=blobs["second"]).json()["applied"]
        assert native.post(f"{NATIVE}/{b}?expected={a}", content=blobs["branch"]).status_code == 409
        shared_id = owner.post("/api/vault/shared", json={"title": "Q10 synthetic shared"}).json()["id"]
        shared = "/api/vault/shared/" + shared_id
        owner.post(shared + "/members", json={"email": reader_user["email"], "role": "reader"}).raise_for_status()
        shared_version = str(uuid4())
        assert owner.post(shared + f"/versions/{shared_version}?epoch=1", content=blobs["second"]).json()["applied"]
        assert_rights(owner, stranger, reader, native, revoked, restricted, identities.values(), shared)
        with connection() as db:
            before = db.execute("SELECT id,parent,current,sha256,size FROM vault_versions ORDER BY id").fetchall()
            assert db.execute("SELECT bool_and(data IS NULL AND storage_target IS NOT NULL) ok FROM vault_versions").fetchone()["ok"]
            assert db.execute("SELECT bool_and(header IS NOT NULL) ok FROM storage_objects").fetchone()["ok"]
        store_hashes = files(store)
        # App is quiescent: all TestClient writes above completed before dump/store capture.
        command("/usr/bin/pg_dump", "--format=custom", "--file=" + str(bundle / "database.dump"), "--dbname=" + source_dsn)
        roles = command("/usr/bin/pg_dumpall", "--globals-only", "--dbname=" + source_dsn)
        (bundle / "roles.sql").write_bytes(roles)
        config = bundle / "server-config.json"
        config.write_text(json.dumps({"LUMEN_SECRET_KEY": server_key, "root_alias": "q10", "marker": "q10-synthetic"}))
        config.chmod(0o600)
        assert MASTER.encode() not in config.read_bytes()
        (bundle / "manifest.json").write_text(json.dumps(files(bundle), sort_keys=True))
        repository = tmp_path / "encrypted-repository"
        key = tmp_path / "restic-key"
        key.write_text(secrets.token_urlsafe(32))
        key.chmod(0o600)
        restic_env = dict(child_env, RESTIC_REPOSITORY=str(repository), RESTIC_PASSWORD_FILE=str(key),
                         RESTIC_CACHE_DIR=str(tmp_path / "restic-cache"), GOMAXPROCS="2")
        command(str(restic), "init", env=restic_env)
        command(str(restic), "backup", "--json", "--host", "q10-synthetic", "bundle", env=restic_env, cwd=tmp_path)
        command(str(restic), "check", "--read-data", env=restic_env)
        snapshots = json.loads(command(str(restic), "snapshots", "--json", env=restic_env))
        assert len(snapshots) == 1
        for file in repository.rglob("*"):
            if file.is_file():
                encrypted = file.read_bytes()
                assert server_key.encode() not in encrypted
                assert MASTER.encode() not in encrypted
                assert b"SYNTHETIC-Q10-SECRET" not in encrypted
        wrong = tmp_path / "wrong-restic-key"
        wrong.write_text("synthetic wrong independent recovery key")
        wrong.chmod(0o600)
        command(str(restic), "snapshots", "--json", env=dict(restic_env, RESTIC_PASSWORD_FILE=str(wrong)), succeeds=False)
        # Destroy only this drill's source. No API check below can silently use it.
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(source_name)))
        source_removed = True
        shutil.rmtree(bundle)
        shutil.rmtree(case)
        assert not bundle.exists() and not case.exists()
        restored = tmp_path / "restored"
        restored.mkdir()
        assert list(restored.iterdir()) == []
        command(str(restic), "restore", snapshots[0]["id"], "--target", str(restored), env=restic_env)
        restored_bundle = restored / "bundle"
        verify_bundle(restored_bundle)
        assert (restored_bundle / "server-config.json").stat().st_mode & 0o777 == 0o600
        assert files(restored_bundle / "objects") == store_hashes
        # Prove the integrity gate detects an incorrectly restored configuration.
        saved_config = (restored_bundle / "server-config.json").read_bytes()
        (restored_bundle / "server-config.json").write_bytes(saved_config + b"corrupt")
        with pytest.raises(AssertionError, match="bundle hash mismatch"):
            verify_bundle(restored_bundle)
        (restored_bundle / "server-config.json").write_bytes(saved_config)
        verify_bundle(restored_bundle)
        command("/usr/bin/initdb", "-D", str(restore_data), "-U", "q10_restore_bootstrap", "--auth=trust", "--no-locale", "-E", "UTF8")
        command("/usr/bin/pg_ctl", "-D", str(restore_data), "-l", str(tmp_path / "restore-pg.log"),
                "-o", f"-k {restore_socket} -h '' -p 16796 -F", "-w", "start")
        started = True
        bootstrap = make_conninfo(dbname="postgres", user="q10_restore_bootstrap", host=str(restore_socket), port=16796)
        command("/usr/bin/psql", "--dbname=" + bootstrap, "-v", "ON_ERROR_STOP=1", "--file=" + str(restored_bundle / "roles.sql"))
        with psycopg.connect(bootstrap, autocommit=True) as db:
            db.execute("CREATE DATABASE q10_restored OWNER lumen TEMPLATE template0")
        restored_dsn = make_conninfo(bootstrap, user="lumen", dbname="q10_restored")
        with psycopg.connect(restored_dsn) as db:
            assert db.execute("SELECT count(*) FROM pg_tables WHERE schemaname='public'").fetchone()[0] == 0
        command("/usr/bin/pg_restore", "--exit-on-error", "--dbname=" + restored_dsn, str(restored_bundle / "database.dump"))
        monkeypatch.setenv("LUMEN_DATABASE_URL", restored_dsn)
        restored_config = json.loads((restored_bundle / "server-config.json").read_text())
        monkeypatch.setenv("LUMEN_SECRET_KEY", restored_config["LUMEN_SECRET_KEY"])
        monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({restored_config["root_alias"]: {
            "path": str(restored_bundle / "objects"), "marker": restored_config["marker"]}}))
        owner, stranger, reader = [logged_in(u["email"]) for u in (owner_user, stranger_user, reader_user)]
        native, revoked, restricted = [native_client(d["token"]) for d in devices]
        assert_rights(owner, stranger, reader, native, revoked, restricted, identities.values(), shared)
        # A deliberately broken RLS restore must make the same rights oracle red.
        with connection() as db:
            db.execute("ALTER TABLE vault_versions DISABLE ROW LEVEL SECURITY")
        try:
            with pytest.raises(AssertionError):
                assert_rights(owner, stranger, reader, native, revoked, restricted, identities.values(), shared)
        finally:
            with connection() as db:
                db.execute("ALTER TABLE vault_versions ENABLE ROW LEVEL SECURITY")
        assert_rights(owner, stranger, reader, native, revoked, restricted, identities.values(), shared)
        with connection() as db:
            assert db.execute("SELECT id,parent,current,sha256,size FROM vault_versions ORDER BY id").fetchall() == before
            role = db.execute("SELECT rolsuper,rolbypassrls,rolcanlogin FROM pg_roles WHERE rolname='lumen_app'").fetchone()
            assert role == dict(rolsuper=False, rolbypassrls=False, rolcanlogin=False)
        fresh_client = tmp_path / "fresh-client"
        fresh_client.mkdir()
        for name, identity in identities.items():
            browser_blob = owner.get(f"{PERSONAL}/{identity}/content").content
            native_blob = native.get(f"{NATIVE}/{identity}/content").content
            assert browser_blob == native_blob == blobs[name]
            assert hashlib.sha256(browser_blob).hexdigest() == hashlib.sha256(blobs[name]).hexdigest()
            (fresh_client / f"{name}.kdbx").write_bytes(browser_blob)
        assert reader.get(shared + f"/versions/{shared_version}/content").content == blobs["second"]
        # Only the nonsecret ID oracle crosses the backup boundary; no source file survives.
        # The fixture ID is recovered from KDBX itself, without a surviving client index.
        fixture_id_script = NODE.replace("const fixture=JSON.parse(readFileSync(root+'/fixture.json','utf8'));",
            "const probe=new VaultSession();await probe.open(bytes(root+'/first.kdbx'),password);const fixture={id:probe.list()[0].id};")
        script.write_text(fixture_id_script.replace("__VAULT_CRYPTO__", (REPO / "web/src/vault-crypto.ts").as_uri()))
        command(*node_args, env=dict(node_env, Q10_CASE=str(fresh_client), Q10_MODE="verify"))
        roundtrip = (fresh_client / "roundtrip.kdbx").read_bytes()
        fourth = str(uuid4())
        assert native.post(f"{NATIVE}/{fourth}?expected={b}", content=roundtrip).json()["applied"]
        received = owner.get(f"{PERSONAL}/{fourth}/content").content
        assert received == roundtrip
        (fresh_client / "roundtrip.kdbx").write_bytes(received)
        command(*node_args, env=dict(node_env, Q10_CASE=str(fresh_client), Q10_MODE="final"))
        conflict = owner.post(f"{PERSONAL}/{uuid4()}?expected={b}", content=blobs["branch"]).json()
        assert not conflict["applied"] and conflict["head"]["id"] == fourth
        monkeypatch.setenv("LUMEN_SECRET_KEY", "wrong synthetic configuration key" * 2)
        with pytest.raises(Exception) as error:
            storage.target(target_id)
        assert type(error.value).__name__ == "InvalidToken"
        monkeypatch.setenv("LUMEN_SECRET_KEY", restored_config["LUMEN_SECRET_KEY"])
        assert owner.get(f"{PERSONAL}/{b}/content").content == blobs["second"]
        assert {p: digest(REPO / p) for p in source_paths} == source_hashes, "Sources changed during restore drill"
        evidence = dict(
            source_hashes=source_hashes, restic_sha256=digest(restic), node_sha256=digest(node),
            node_version=command(str(node), "--version").decode().strip(),
            restic_version=command(str(restic), "version").decode().strip(),
            pg_dump_version=command("/usr/bin/pg_dump", "--version").decode().strip(),
            snapshot=snapshots[0]["id"], source_database_and_store_removed=source_removed,
            fresh_cluster=True, target_public_tables_before_restore=0,
            restored_personal_versions=len(before), restored_object_files=len(store_hashes) - 1,
            source_store_hashes=store_hashes, application_role=role,
            encrypted_repository_bytes=sum(p.stat().st_size for p in repository.rglob("*") if p.is_file()),
            kdbx_history_before_and_after_restore=[0, 1, 1], post_restore_edit_history=2,
            wrong_restic_kdbx_and_configuration_keys_rejected=True,
            deliberately_broken_rls_and_configuration_detected=True,
            fresh_clients_have_no_independent_snapshot_freshness_anchor=True)
        with capsys.disabled():
            print("Q10_EVIDENCE " + json.dumps(evidence, sort_keys=True))
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        if started:
            command("/usr/bin/pg_ctl", "-D", str(restore_data), "-m", "immediate", "-w", "stop")
        if not source_removed:
            with psycopg.connect(original, autocommit=True) as db:
                db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(source_name)))
