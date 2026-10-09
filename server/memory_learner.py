"""One bounded, tool-free learning pass after an opted-in personal conversation."""

import json
from .db import connection
from .memory_preferences import load
from .memory_learning import extraction_prompt, validated_items


def learn(task):
    if task["kind"] != "assistant" or task.get("routine_id") or task.get("tool_device_id"):
        return
    if not 1 <= len(task["prompt"].strip()) <= 6000:
        return
    user = dict(id=task["actor_id"], workspace_id=task["workspace_id"])
    with connection(user["id"]) as db:
        settings = load(db)
        if not settings["enabled"] or not settings["learn"]:
            return
        if not db.execute(
            "SELECT 1 FROM workspaces WHERE id=%s AND owner_id=%s AND private",
            (task["workspace_id"], user["id"]),
        ).fetchone():
            return
        if not db.execute(
            "UPDATE tasks SET memory_learning='running' WHERE id=%s AND generation=%s AND state='completed' AND memory_learning='' RETURNING id",
            (task["id"], task["generation"]),
        ).fetchone():
            return
        rows = db.execute(
            "SELECT id,title,body,revision,memory_meta FROM documents WHERE workspace_id=%s AND kind='memory' AND confirmed AND NOT deleted ORDER BY updated DESC LIMIT 40",
            (task["workspace_id"],),
        ).fetchall()
        from .jobs import history

        previous = history(db, task["id"])[:-1]
        prior = previous[-1] if previous and previous[-1]["state"] == "completed" else None
        context = (
            dict(id=str(prior["id"]), answer=prior["result"])
            if prior and 1 <= len(prior["result"] or "") <= 8000
            else {}
        )
    candidates = [
        dict(path=str(r["id"]), title=r["title"], text=r["body"][:1600], memory=r["memory_meta"])
        for r in rows
    ]

    def check():
        with connection(user["id"]) as db:
            if load(db) != settings:
                raise RuntimeError("Memory consent changed")
            if not db.execute(
                "SELECT 1 FROM tasks WHERE id=%s AND actor_id=%s AND generation=%s AND state='completed' AND NOT dismissed",
                (task["id"], user["id"], task["generation"]),
            ).fetchone():
                raise RuntimeError("Conversation unavailable")
            for r in rows:
                if not db.execute(
                    "SELECT 1 FROM documents WHERE id=%s AND workspace_id=%s AND revision=%s AND confirmed AND NOT deleted",
                    (r["id"], task["workspace_id"], r["revision"]),
                ).fetchone():
                    raise RuntimeError("Memory source changed")
            if (
                prior
                and not db.execute(
                    "SELECT 1 FROM tasks WHERE id=%s AND state='completed' AND result=%s AND NOT dismissed",
                    (prior["id"], prior["result"]),
                ).fetchone()
            ):
                raise RuntimeError("Source answer changed")

    state = "failed"
    try:
        from .engine import respond

        check()
        request = dict(
            task,
            prompt=extraction_prompt(task["prompt"], candidates, context),
            _memory_learning=True,
            tools_enabled=False,
            service_refs=[],
            routine_id=None,
        )
        raw = respond(request, "", check)
        data = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
        if not isinstance(data, dict) or not isinstance(data.get("memories"), list) or len(data["memories"]) > 3:
            raise ValueError("Invalid learning response")
        items = validated_items(
            data.get("memories"), task["prompt"], context, solutions=settings["solutions"]
        )
        from .proposals import Proposal, propose, approve
        from .memory_sync import Metadata

        for item in items:
            if item["scope"] != "global":
                continue  # Project mapping must be explicitly configured first.
            old = next((r for r in rows if str(r["id"]) == item["path"]), None)
            if item["path"] and (not old or not old["memory_meta"].get("automatic")):
                continue
            # Manual entries cannot be silently replaced or duplicated.
            if not item["path"] and any(
                r["title"] == item["title"] or r["body"] == item["text"] for r in rows
            ):
                continue
            check()
            with connection(user["id"]) as db:
                db.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    ("memory-preferences:" + str(user["id"]),),
                )
                if load(db) != settings:
                    raise RuntimeError("Memory consent changed")
                from .memory_lifecycle import fingerprint

                if db.execute(
                    "SELECT 1 FROM memory_forgotten WHERE workspace_id=%s AND digest=ANY(%s)",
                    (task["workspace_id"], [fingerprint(item[k]) for k in ("title", "text", "evidence")]),
                ).fetchone():
                    continue
                preview = propose(
                    task["id"],
                    Proposal(
                        title=item["title"],
                        body=item["text"],
                        document_id=old["id"] if old else None,
                        document_revision=old["revision"] if old else 0,
                        memory_meta=Metadata(
                            kind=item["kind"],
                            evidence=item["evidence"],
                            automatic=True,
                            correction=item["correction"],
                            verification=item["verification"],
                            source="Lumen conversation " + str(task["id"]),
                        ),
                    ),
                    user,
                )
                if settings["automatic"]:
                    saved = approve(preview["id"], user)
                    if old:
                        old.update(
                            body=saved["body"],
                            title=saved["title"],
                            revision=saved["revision"],
                            memory_meta=saved["memory_meta"],
                        )
                    else:
                        rows.append(saved)
        state = "completed"
    except Exception:
        # No source text/provider output in errors; no automatic retry or chat backlog.
        state = "failed"
    finally:
        with connection(user["id"]) as db:
            db.execute(
                "UPDATE tasks SET memory_learning=%s WHERE id=%s AND generation=%s AND memory_learning='running'",
                (state, task["id"], task["generation"]),
            )
