"""Read registered backend contracts without starting ASGI lifespan or workers."""

import argparse
import ast
import asyncio
from collections import Counter
import hashlib
from importlib.metadata import version
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

ROOT = Path(__file__).resolve().parents[1]


def effective_routes(routes):
    # FastAPI's pinned lazy routers carry prefix/dependency context here, not in .routes.
    for route in routes:
        if hasattr(route, "effective_candidates"):
            yield from effective_routes(route.effective_candidates())
        else:
            yield route


def symbol(fn):
    return fn.__module__ + "." + fn.__qualname__


def source_facts(fn):
    fn = inspect.unwrap(fn)
    path = Path(inspect.getsourcefile(fn))
    lines, start = inspect.getsourcelines(fn)
    source = "".join(lines)
    tree = ast.parse(textwrap.dedent(source))
    imports = sorted({node.module for node in ast.walk(tree)
                      if isinstance(node, ast.ImportFrom) and node.module})
    bindings = {alias.asname or alias.name: ("." * node.level) + (node.module or "") + "." + alias.name
                for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                for alias in node.names}
    calls = sorted({ast.unparse(node.func) for node in ast.walk(tree)
                    if isinstance(node, ast.Call)})
    selectors = [{"line": start + node.lineno - 1, "condition": ast.unparse(node.test)}
                 for node in ast.walk(tree) if isinstance(node, ast.If)
                 and re.search(r"\b(action|path|parts|command|op)\b", ast.unparse(node.test))]
    tables = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.search(r"\b(SELECT|INSERT|DELETE|UPDATE)\b", node.value):
                tables.update(re.findall(r"\b(?:FROM|JOIN|UPDATE|INTO)\s+([a-z_][a-z0-9_]*)", node.value))
    return {"owner": symbol(fn), "file": str(path.relative_to(ROOT)), "line": start,
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "local_imports": imports, "local_import_bindings": bindings,
            "calls": calls, "dispatch_selectors": selectors, "literal_sql_tables": sorted(tables)}


def dependencies(dependant):
    found = set()
    for item in getattr(dependant, "dependencies", ()):
        if callable(item.call):
            found.add(symbol(item.call))
        found.update(dependencies(item))
    return sorted(found)


async def registered_entries():
    from server.app import app, boundaries, lifespan
    from server.assistant_tools import TOOLS
    from server.mcp import server as mcp
    from server.worker import queue, dispatch, _dispatch_pending, main
    from server import (code_runner, code_ssh, native_tools, memory_service,
                        routines, device_schedules, code_block_triggers, photo_previews,
                        code_runtime_client, storage, inbox_processing, inbox_sync,
                        calendar_cache, document_index, vault_remote_unlock)
    from starlette.routing import Mount

    entries = []
    for route in effective_routes(app.routes):
        if isinstance(route, Mount):
            if route.path != "/mcp":
                raise ValueError("Unclassified ASGI mount: " + route.path)
            entries.append({"id": "mount:/mcp", "owner": "server.mcp.PairedMCP",
                            "file": "server/mcp.py", "path": route.path, "kind": "mount"})
            continue
        fn = route.endpoint
        if fn.__module__ == "fastapi.applications":
            if route.path != "/openapi.json":
                raise ValueError("Unclassified framework route: " + route.path)
            entries.append({"id": "framework:/openapi.json", "kind": "framework",
                            "owner": symbol(fn), "path": route.path,
                            "disposition": "API schema; edge does not route this path to API."})
            continue
        methods = sorted(getattr(route, "methods", None) or ["WEBSOCKET"])
        for method in methods:
            entries.append({"id": method + ":" + route.path, "kind": "http",
                            "method": method, "path": route.path,
                            "schema_path": route.path_format,
                            "dependencies": dependencies(getattr(route, "dependant", None)),
                            **source_facts(fn)})
    for tool in await mcp.list_tools():
        fn = mcp._tool_manager._tools[tool.name].fn
        entries.append({"id": "mcp:" + tool.name, "kind": "mcp", **source_facts(fn)})
    for name, spec in sorted(TOOLS.items()):
        entries.append({"id": "agent:" + name, "kind": "agent",
                        **{key: spec[key] for key in ("capability", "private", "writes", "external")},
                        **source_facts(spec["fn"])})
    for name, task in sorted(queue.tasks.items()):
        if not name.startswith("lumen."):
            entries.append({"id": "queue:" + name, "kind": "queue-library",
                            "owner": "procrastinate", "disposition": "Queue housekeeping; qualify with R07, remove Python dependency in R24."})
            continue
        entries.append({"id": "queue:" + name, "kind": "queue", **source_facts(task.func)})
    for fn in (boundaries, lifespan, dispatch, _dispatch_pending, main):
        entries.append({"id": "lifecycle:" + symbol(fn), "kind": "lifecycle", **source_facts(fn)})
    for fn in (code_runner.Handler.route, code_ssh.serve, native_tools.binding, memory_service.run):
        entries.append({"id": "service:" + symbol(fn), "kind": "service", **source_facts(fn)})
    for fn in (routines.tick, device_schedules.tick, code_block_triggers.tick, photo_previews.tick,
               code_runtime_client.reconcile, storage.collect_deleted, inbox_processing.enqueue,
               inbox_sync.enqueue, calendar_cache.enqueue, document_index.enqueue, vault_remote_unlock.cleanup):
        entries.append({"id": "scheduled:" + symbol(fn), "kind": "scheduled", **source_facts(fn)})
    identifiers = [item["id"] for item in entries]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Duplicate registered contract identifiers")
    return sorted(entries, key=lambda item: item["id"])


def assign_ownership(entries, policy):
    modules = {}
    for name, group in policy["groups"].items():
        if not group["contract_tests"]:
            raise ValueError("Missing contract test assignment: " + name)
        for module in group["modules"]:
            if module in modules:
                raise ValueError("Ambiguous owner: " + module)
            modules[module] = name
        for test in group["contract_tests"]:
            if not (ROOT / test).is_file():
                raise ValueError("Missing contract test: " + test)
    assigned = []
    for entry in entries:
        identity, kind = entry["id"], entry["kind"]
        override = policy["overrides"].get(identity, {})
        if "group" in override:
            group = override["group"]
        elif kind in ("agent", "mcp"):
            group = policy["tool_groups"][identity]
        elif kind == "queue":
            group = policy["queue_groups"][identity.removeprefix("queue:")]
        elif kind == "queue-library":
            group = "queue"
        elif kind == "mount":
            group = "code"
        elif kind == "framework":
            group = "host"
        else:
            group = modules[entry["owner"].split(".")[1]]
        contract = policy["groups"][group]
        assigned.append({**entry, "group": group, "stage": override.get("stage", contract["stage"]),
                         "current_runtime": "python", "contract_tests": contract["contract_tests"]})
    stale = set(policy["overrides"]) - {row["id"] for row in entries}
    if stale:
        raise ValueError("Stale entry override: " + ", ".join(sorted(stale)))
    if set(policy["tool_groups"]) != {row["id"] for row in entries if row["kind"] in ("agent", "mcp")}:
        raise ValueError("Tool ownership inventory differs from registered tools")
    if set(policy["queue_groups"]) != {row["id"].removeprefix("queue:") for row in entries if row["kind"] == "queue"}:
        raise ValueError("Queue ownership inventory differs from registered tasks")
    return assigned


def client_references(entries, roots):
    """Bounded literal references; absence is not proof that a dynamic API has no caller."""
    clients = {}
    for name, (root, folder, suffixes) in roots.items():
        root = root.resolve()
        paths = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", folder]).decode().split("\0")
        texts = {}
        for value in paths:
            path = root / value
            if not value or path.suffix not in suffixes or path.name.startswith(("test_", "test-")):
                continue
            if path.stat().st_size > 2_000_000:
                raise ValueError("Client source exceeds inventory bound: " + value)
            texts[value] = path.read_text()
        clients[name] = {"revision": subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip(),
                         "root": str(root), "files_read": len(texts)}
        for entry in entries:
            needle = entry.get("path", "").split("{", 1)[0]
            if entry["kind"] in ("mcp", "agent"):
                needle = entry["id"].split(":", 1)[1]
            if name == "web" and needle.startswith("/api/"):
                needle = needle[4:]
            variants = [needle]
            if name == "mobile" and needle.startswith("/"):
                variants.append(needle[1:])
            hits = []
            if len(needle) > 4:
                for path, text in texts.items():
                    offsets = [text.find(value) for value in variants if value in text]
                    if offsets:
                        hits.append({"file": path, "line": text[:min(offsets)].count("\n") + 1})
            entry.setdefault("client_literal_references", {})[name] = {
                "count": len(hits), "sample": hits[:8],
                "interpretation": "Navigation candidates, not proof of an invocation or mobile permission." if hits else
                "No static literal match; retain registered contract for dynamic, external or future qualified callers."}
    return clients


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--desktop-root", type=Path)
    parser.add_argument("--mobile-root", type=Path)
    args = parser.parse_args()
    # Never bind inventory imports to the operator's database, origin or encryption key.
    os.environ.update(LUMEN_DATABASE_URL="postgresql://inventory:inventory@127.0.0.1:1/inventory",
                      LUMEN_SECRET_KEY="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                      LUMEN_ORIGIN="http://testserver")
    sys.path.insert(0, str(ROOT))
    policy = json.loads((ROOT / "tasks/backend-ownership.json").read_text())
    entries = assign_ownership(asyncio.run(registered_entries()), policy)
    roots = {"web": (ROOT, "web/src", {".ts", ".tsx"})}
    if args.desktop_root:
        roots["desktop"] = (args.desktop_root, "files", {".py", ".js"})
    if args.mobile_root:
        roots["mobile"] = (args.mobile_root, "Sources", {".swift"})
    clients = client_references(entries, roots)
    result = {"schema": 1, "counts": dict(Counter(item["kind"] for item in entries)),
              "entries": entries, "groups": policy["groups"], "clients": clients,
              "versions": {name: version(name) for name in ("fastapi", "mcp", "procrastinate")},
              "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "policy_sha256": hashlib.sha256((ROOT / "tasks/backend-ownership.json").read_bytes()).hexdigest(),
              "limits": ["Registration/source evidence, not behavior or authorization acceptance.",
                         "Function-local imports/calls/literal SQL are navigation evidence, not a complete dependency graph.",
                         "ASGI lifespan, queue workers, model tools and request handlers were not executed."]}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"entries": len(entries), "counts": result["counts"]}))


if __name__ == "__main__":
    main()
