import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
import yaml

from database import connection
from test_auth import account


def test_recovery_covers_worker_claims():
    """A new claim site needs review even if it has no job in procrastinate."""
    import re

    root = Path(__file__).resolve().parents[1]
    src = root / "rust/src"
    queues = set(re.findall(r'queue:\s*"([^"]+)"', (src / "worker/jobs.rs").read_text()))
    assert queues == {
        "default",
        "inbox",
        "inbox-sync",
        "calendar-sync",
        "photo-previews",
        "document-previews",
    }
    tables = set()
    for path in src.rglob("*.rs"):
        for query in re.findall(r'"([^"]*?\bSKIP LOCKED)\b', path.read_text()):
            # Ignore EXTRACT(epoch FROM ...) and follow FOR UPDATE OF <alias>.
            claim = re.search(r"FOR UPDATE OF (\w+)", query)
            sources = re.findall(r"\bFROM\s+([a-z_]+)\b(?!\.)(?:\s+([a-z]+))?", query)
            if sources:
                aliases = {alias: table for table, alias in reversed(sources)}
                tables.add(aliases.get(claim[1] if claim else "", sources[0][0]))
    stop = (root / "updater/src/sql/stop-delivery.sql").read_text()
    stopped = set(re.findall(r"\b(?:UPDATE|DELETE FROM)\s+([a-z_]+)", stop))
    # Row locks for authentication, push destinations, local indexing, history
    # and code definitions do not deliver work. The requests are stopped separately.
    records = {
        "devices",
        "web_push_subscriptions",
        "mobile_push_tokens",
        "lumen_mobile_notification_recipients",
        "document_preparations",
        "infrastructure_incident_entries",
        "code_library",
    }
    assert not tables - stopped - records, sorted(tables - stopped - records)
    # Schedulers that read without SKIP LOCKED: a new source also needs a decision.
    sources = set()
    for name in (
        "access/routine_jobs",
        "access/push",
        "worker/clock",
        "worker/devices",
        "inbox_send",
        "taskexec_inbox",
        "infrastructure_outposts",
        "service_calls",
        "access/inbox_sync",
        "access/calendar_sync",
    ):
        sources.update(
            re.findall(
                r"(?<!DISTINCT )(?<!epoch )\bFROM\s+([a-z_]+)\b(?!\.)", (src / f"{name}.rs").read_text()
            )
        )
    context = {
        "again",
        "gone",
        "page",
        "unnest",
        "users",
        "mail_accounts",
        "mail_targets",
        "jsonb_each",
        "account_sign_ins",
        "infrastructure_outposts",
        "inbox_sync_folders",
        "inbox_sync_state",
        "calendar_accounts",
        "calendar_external_ranges",
        "service_access",
        "overdue",
        "inbox_calendar_events",
        "inbox_calendars",
        "inbox_preferences",
        "device_management_grants",
        "code_native_turns",
        "code_native_projects",
        "project_chat_contexts",
        "events",
        "service_health",
        "procrastinate_events",
        "infrastructure_share_wakes",
        "infrastructure_systems",
        "infrastructure_wake_groups",
        "web_push_key",
        "lumen_mobile_push_recipients",
        # taskexec_inbox::dates reads them; on the day of a restore it rings nothing.
        "household",
        "inbox_tasks",
    }
    assert not sources - stopped - context - records, sorted(sources - stopped - context - records)
    # Calendar notifications are materialised per occurrence. A restored
    # series must reject elapsed occurrences, without disabling the series.
    assert "server-restored" in stop and "server-restored" in (src / "taskexec_inbox.rs").read_text()
    clock = (src / "worker/clock.rs").read_text()
    assert set(re.findall(r'report\(\s*"([^"]+)"', clock)) == {
        "cleanup",
        "photos",
        "meetings",
        "dates",
        "mail_watch",
        "heartbeat",
        "outbox",
        "recover",
        "subtasks",
        "housekeeping",
        "devices",
        "events",
        "versions",
        "requests",
        "stalled",
        "reconcile",
        "storage",
        "engines",
        "updates",
    }
    assert {
        "outbox",
        "mail_drafts",
        "inbox_message_states",
        "tasks",
        "routines",
        "notifications",
        "procrastinate_jobs",
        "device_schedules",
        "storage_gc",
        "recovery_codes",
        "device_pairings",
        "invitations",
        "backup_recovery",
        "chat_meetings",
    } <= stopped


@pytest.mark.parametrize("main", [False, True])
def test_a_restored_server_asks_about_a_stored_main_address(isolated_database, main):
    _, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        db.execute("INSERT INTO server_addresses(address,main) VALUES ('https://old.invalid',%s)", (main,))
    stop = (Path(__file__).resolve().parents[1] / "updater/src/sql/stop-delivery.sql").read_text()
    # The file brings its own transaction, as the update service runs it.
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as db:
        db.execute(stop)
    with connection() as db:
        rows = db.execute("SELECT source_key,title FROM notifications WHERE source_key LIKE 'server-restored:%'")
        said = {row["source_key"]: row["title"] for row in rows}
    assert "server-restored:devices" in said
    assert said.get("server-restored:address") == ("Bitte die Hauptadresse prüfen" if main else None)


def test_all_packaged_mounts_have_a_recovery_policy():
    import re

    root = Path(__file__).resolve().parents[1]
    compose = yaml.safe_load((root / "deploy/container/compose.yaml").read_text())
    mounts = {
        mount["source"].split("/")[1]
        for service in compose["services"].values()
        for mount in service.get("volumes", [])
        if isinstance(mount, dict) and mount.get("type") == "bind"
    }
    backup = (root / "updater/src/runtime/server_backup.rs").read_text()
    trees = set(re.findall(r'"([^"]+)"', backup.split("const TREES:")[1].split("= ", 1)[1].split("];")[0]))
    # Logical dump, fresh proxy settings and fresh control socket respectively.
    assert mounts == trees | {"db", "caddy-config", "updater-api"}
    assert not trees.intersection({"db", "caddy-config", "updater-api"})


def test_checkpoint_cleanup_is_independent_of_the_backup_hold():
    src = Path(__file__).resolve().parents[1] / "rust/src"
    assert "storage_hold::deletion" not in (src / "taskexec_engine/checkpoint.rs").read_text()


def test_backup_and_drive_share_the_encrypted_record_reader():
    root = Path(__file__).resolve().parents[1]
    readers = [root / "updater/src/runtime/server_backup/inventory.rs", root / "rust/src/file_storage.rs"]
    for reader in readers:
        assert "lumen-object-v1" not in reader.read_text()
        assert "object_format" in reader.read_text()


def test_recovery_sheet_never_enters_container_logs(monkeypatch, tmp_path):
    from docker_server_recovery import Installation
    import docker_server_recovery as recovery_package

    command = Mock(return_value=SimpleNamespace(stdout="{}", returncode=0))
    monkeypatch.setattr(recovery_package, "docker", command)
    monkeypatch.setenv("RECOVERY_UPDATER", "/test")
    Installation(tmp_path, "fixture", ({"updater": "test"}, {}, {})).service("none", action="init")
    assert "--log-driver=none" in command.call_args.args


def test_v1_contract_and_isolated_migration_precede_delivery_stop():
    import hashlib

    updater = Path(__file__).resolve().parents[1] / "updater/src"
    # Retain the v1 query and its reader when adding a new contract.
    query = (updater / "sql/backup-contract.sql").read_bytes()
    assert hashlib.sha256(query).hexdigest() == "e41cf30e7e4445a16f70b054e10e025e4ae6681387f779f71e3d6abebf94c215"
    restore = (updater / "runtime/server_backup/restore.rs").read_text()
    ordered = ["self.load_database(", "rt.database_contract()", "rt.migrate_restored()", "stop-delivery.sql", "rt.validate("]
    body = restore[restore.index("pub(super) async fn restore_server"):]
    positions = [body.index(operation) for operation in ordered]
    assert positions == sorted(positions)
    assert "networks: !override [private]" in restore
    compose = yaml.safe_load((updater.parents[1] / "deploy/container/compose.yaml").read_text())
    assert compose["networks"]["private"]["internal"] is True


def test_restore_instructions_cover_external_storage_approvals():
    root = Path(__file__).resolve().parents[1]
    for path in ("docs/server-recovery.md", "docs/storage.md", "deploy/container/README.md"):
        text = (root / path).read_text()
        if path == "docs/server-recovery.md":
            text = text.split("## Restore on an empty server")[1].split("\n2.")[0]
        assert any(
            all(key in paragraph for key in (".env", "LUMEN_STORAGE_ROOTS", "LUMEN_STORAGE_S3_ORIGINS"))
            for paragraph in text.split("\n\n")
        ), path
