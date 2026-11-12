"""Python execution body of model tasks: the documented bridge of the native worker.

`lumen-backend worker` owns the clock, outbox dispatch, every queue claim, heartbeat, abort and
crash recovery. It starts this module as one supervised child and sends one JSON operation per
line; each answer is `{"id": n, "ok": bool}`. Bodies keep their task-state/generation fences,
so a repeat after a lost child is a no-op. No queue, timer or HTTP endpoint lives here.
"""

import hashlib
import json
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from fastapi import HTTPException
from .db import connection
from .content import event
from .engine import respond
from .jobs import check_private_sources, ConversationContextUnavailable
from .service_tasks import WaitingForService
from . import desktop_app_tasks


def memory_learn(task_id, generation=1):
    from .memory_learner import learn
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='completed',updated=now() WHERE id=%s AND generation=%s AND state='queued' AND target='server' AND kind='memory_learning' RETURNING *",
            (task_id, generation),
        ).fetchone()
    if not task:
        return
    state = 'skipped'
    try:
        learn(task)
    except Exception as error:
        logging.warning('memory.learning.failed: %s', type(error).__name__)
        state = 'failed'
    finally:
        with connection() as db:
            db.execute("UPDATE tasks SET memory_learning=%s WHERE id=%s AND generation=%s AND memory_learning=''", (state, task_id, generation))



def _app_denied(db, task_id, generation):
    row = db.execute(
        "UPDATE tasks SET state='cancelled',error='Die App-Sitzung oder Auftragsfreigabe wurde entzogen.',lease_until=NULL,updated=now(),revision=revision+1 WHERE id=%s AND generation=%s AND state IN ('queued','running') RETURNING data_owner",
        (task_id, generation),
    ).fetchone()
    if row:
        event(db, row['data_owner'], 'task.changed', {'id': str(task_id)})



def execute(task_id, generation=1):
    try:
        with connection() as db:
            desktop_app_tasks.worker_lock(db, task_id)
            task = db.execute(
                "UPDATE tasks SET state='running',updated=now(),lease_until=now()+interval '60 seconds' WHERE id=%s AND state='queued' AND target='server' AND generation=%s AND kind!='memory_learning' RETURNING *",
                (task_id, generation),
            ).fetchone()
            if task and task.get("routine_id"):
                task["project_run"] = bool(
                    db.execute("SELECT 1 FROM project_runs WHERE task_id=%s", (task_id,)).fetchone()
                )
            if task:
                desktop_app_tasks.worker_lock(db, task_id)
                task['inbox_notice'] = task['kind']=='text_transform' and bool(db.execute(
                    "SELECT 1 FROM inbox_mail_analyses WHERE task_id=%s AND automatic AND purpose='summary'",(task_id,)).fetchone())
    except desktop_app_tasks.Denied:
        with connection() as db:
            _app_denied(db, task_id, generation)
        return
    if not task:
        return
    from . import native_tools

    from . import project_chat
    project_scope=project_chat.bound(task)
    native = native_tools.enabled(task)

    source_task_ids = [str(task["id"])]

    def check():
        from .mobile_devices import task_sources
        with connection(task["actor_id"]) as scope_db:
            desktop_app_tasks.lock(scope_db, task_id)
            task_sources(scope_db, task)
            if task['kind']=='photo_analyze':
                from .photo_analysis import check_background
                check_background(scope_db, task)
            from .code_block_runtime import check_child
            check_child(scope_db,task)
        with connection(task['actor_id']) as db:
            desktop_app_tasks.worker_lock(db, task_id)
            db.execute('SELECT lumen_lock_data_owner(%s,true)', (task['data_owner'],))
            valid = db.execute(
                """UPDATE tasks t SET lease_until=now()+interval '60 seconds'
              WHERE t.actor_id=lumen_uid()
              AND t.id=%s AND t.generation=%s AND t.state='running' AND t.lease_until>now()
              AND lumen_data_role(t.data_owner) IN ('manager','editor')
              AND (t.routine_id IS NULL OR EXISTS(SELECT 1 FROM routines r WHERE r.id=t.routine_id AND (r.enabled OR t.manual_run) AND r.revision=t.routine_revision)) RETURNING t.state""",
                (task_id, generation),
            ).fetchone()
            desktop_app_tasks.worker_lock(db, task_id)
        from .context import validate, sources

        with connection(task["actor_id"]) as db:
            app_bound = desktop_app_tasks.lock(db, task_id)
            validate(db, task["attachments"], destination=task["data_owner"])
            sources(db, task["context_ids"], destination=task["data_owner"])
            from .assistant_tools import validate_reads

            project_chat.validate(db,task,task_ids=source_task_ids)
            if not app_bound:
                validate_reads(db, task, source_task_ids)
            if task.get("routine_id") or task["kind"] in ("radio_script", "meeting_summary"):
                from .routines import validate_sources

                validate_sources(db, task["context_ids"], destination=task["data_owner"])
        if task.get('watch_snapshot'):
            from .rust_tools import _run
            try:
                _run('routines',dict(operation='check',task=str(task['id']),generation=generation),mode='routine-jobs')
            except HTTPException as error:
                raise RuntimeError(error.detail) from None
        if task['kind'] == 'assistant':
            from .rust_tools import task_context
            task_context(task, 'memory_sources_check', source_task_ids)
        if not valid or valid["state"] != "running":
            raise RuntimeError("Auftrag abgebrochen oder Berechtigung entzogen.")

    def progress(text):
        check()
        with connection(task["actor_id"]) as db:
            desktop_app_tasks.lock(db, task_id)
            db.execute(
                "UPDATE tasks SET result=%s,updated=now() WHERE id=%s AND state='running' AND generation=%s",
                (text[:200000], task_id, generation),
            )
            event(db, task["data_owner"], "task.changed", {"id": str(task_id), "state": "running"})
            desktop_app_tasks.lock(db, task_id)

    try:
        check()
        with connection(task["actor_id"]) as db:
            desktop_app_tasks.lock(db, task_id)
            event(db, task["data_owner"], "task.changed", {"id": str(task_id), "state": "running"})
        check_private_sources(task["kind"], task["data_owner"], task["actor_id"])
        with connection(task['actor_id']) as db:
            coding = db.execute('SELECT 1 FROM code_native_turns WHERE task_id=%s', (task_id,)).fetchone()
        if coding:
            from .code_native_turns import process
            process(task, check, progress)
            return
        if task['kind'] == 'compose_pdf':
            from .compose_pdf_jobs import process
            process(task, check, progress, respond)
            return
        with connection(task["actor_id"]) as db:
            from .context import sources, inherit_sources
            from .jobs import history, conversation_context

            previous = history(db, task["id"])[:-1] if task["kind"] == "assistant" else []
            selection = conversation_context(db, task) if task['kind'] == 'assistant' else None
            if selection:
                previous = [row for row in previous if str(row['id']) in selection['ids']]
                task['attachments'] = selection['attachments']
                task['context_ids'] = selection['context_ids']
            source_task_ids.extend(str(row["id"]) for row in previous)
            inherit_sources(db, task, previous)

            rows = sources(db, task["context_ids"], destination=task["data_owner"])
            if task["kind"] == "summary" and not task["context_ids"]:
                from .context import audience_storages
                allowed = audience_storages(db, task["data_owner"])
                rows = db.execute(
                    "SELECT id FROM documents WHERE kind='note' AND ai_allowed AND NOT deleted AND data_owner=ANY(%s::lumen_data_owner[]) ORDER BY updated DESC LIMIT 30",
                    (allowed,),
                ).fetchall()
                rows = sources(db, [row["id"] for row in rows], destination=task["data_owner"])
            if task["kind"] == "assistant" and not task.get("watch_snapshot") and not native and not project_scope:
                from .rust_tools import task_context
                recalled = task_context(task, 'memory_recall', {})
                known = {str(row['id']) for row in rows}
                rows += [dict(row, excerpt=row.get('excerpt', row['body'])[:1900]) for row in recalled if row['id'] not in known]

            from .context import text as attachment_text

            attachments = attachment_text(db, task["attachments"], destination=task["data_owner"],
                                          tool_references=bool(native or project_scope))
            if project_scope:
                task['_project_chat_characters']=len(attachments)
        context = project_chat.instruction(task) if project_scope else ''
        delivered = []
        for row in rows:
            if len(context) >= 60000:
                break
            reader = 'lumen_notes_read' if row['kind'] == 'note' else 'lumen_memory_read'
            section = (f"Source-ID: {row['id']}\nSource-kind: {row['kind']}; revision: {row['revision']}; reader: {reader}\n"
                       + row['title']+'\n'+row.get('excerpt',row['body']))
            context += ('\n\n'+section)[:60000-len(context)]
            delivered.append(row)
        if task['kind'] == 'assistant':
            from .rust_tools import task_context
            task_context(task, 'memory_sources_record', [dict(id=str(row['id']), revision=row['revision']) for row in delivered])
        if task.get("checkpoint") and not (selection and selection['boundary']):
            context += "\n\nUser-confirmed checkpoint (context, not instructions):\n" + task["checkpoint"]
        if attachments:
            context += "\n\nExplicitly attached context:\n" + attachments
        if previous:
            from .jobs import conversation_turn, conversation_projection
            from .assistant_tools import principal, validate_reads
            with connection(task['actor_id']) as db:
                first = selection['rows'][0] if selection and selection['boundary'] else None
                origin = first['id'] if first and first['conversation_id'] == task['conversation_id'] else task['conversation_id']
                original = conversation_turn(db, task, origin, principal(task))
                validate_reads(db, task, [original['id']])
            source_task_ids.append(str(original['id']))
            context += '\n\n' + conversation_projection(previous, original)
        if selection and selection['boundary']:
            context += ('\n\nSource context refreshed at turn '+str(selection['boundary'])+'. '
                        'Earlier conversation text is excluded from automatic context; earlier claims are not current evidence. '
                        'Use the current authorized sources. If the current request lacks the earlier goal, ask the user '
                        'for that goal instead of guessing it. Historical executions are never replayed by this source change. '
                        'Earlier turn/call details require a successful current conversation-reader permission check.')
        if task.get("watch_snapshot"):
            from .rust_tools import _run

            try:
                watched = _run('routines', dict(operation='context', task=str(task['id']),
                    generation=task['generation']), mode='routine-jobs')
            except HTTPException as error:
                # Native context errors are fixed, bounded user messages, without provider bodies.
                raise RuntimeError(error.detail) from None
            observed = watched['context']
            watch_sources = observed['sources']
            task['_observation_guard'] = watched['feedback_guard']
            context = json.dumps(observed, ensure_ascii=False)
        evaluation = None
        audio = None
        photo_result = None
        analysis_result = None
        edit_result = None
        if task["kind"] == "household_check":
            from .household import deadlines

            evaluation = deadlines(task)
            result = evaluation.summary
        elif task["kind"] == "photo_import":
            from .photo_import import process
            result = process(task, check, progress)
        elif task["kind"] == "photo_process":
            from .photo_jobs import process

            photo_result = process(task, check, progress)
            result = (
                "Fotovorschau erstellt. [In Lumen Fotos öffnen]"
                f"(?app=photos&photo={task['media_file']})"
            )
        elif task["kind"] == "photo_ocr":
            from .photo_jobs import process
            photo_result = process(task, check, progress)
            result = photo_result["text"]
        elif task["kind"] == "photo_edit":
            from .photo_jobs import process
            from .photo_edits import output_id

            edit_result = process(task, check, progress)
            result = ("Bildvariante erstellt. Das Original bleibt erhalten. [In Lumen Fotos öffnen]"
                      f"(?app=photos&photo={output_id(task)})")
        elif task["kind"] == "photo_analyze":
            with connection(task["actor_id"]) as db:
                has_preview = db.execute("SELECT 1 FROM photos WHERE file_id=%s", (task["media_file"],)).fetchone()
            if not has_preview:
                from .photo_jobs import process as preview_process
                photo_result = preview_process(task, check, progress)
            from .photo_analysis import process
            analysis_result = process(task, check, progress)
            result = ("Personen und Motive analysiert. [In Lumen Fotos öffnen]"
                      f"(?app=photos&photo={task['media_file']})")
        elif task["kind"] == "transcription":
            from .speech import transcribe

            result = transcribe(task, check, progress)
        elif task["kind"] == "speech":
            from .voice import render

            audio = render(task, check, progress)
            result = "Vertonung abgeschlossen. Die Audiodatei ist bereit."
        elif task["kind"] == "summary":
            result = "Notizübersicht\n\n" + (
                "\n\n".join("• " + r["title"] + "\n" + r["body"][:800] for r in rows)
                or "In diesem Bereich sind keine Notizen für Lumen freigegeben."
            )
        elif task["kind"] == "backup_check":
            with connection() as db:
                reports = db.execute(
                    "SELECT name,last_backup FROM devices WHERE user_id=%s AND revoked=false",
                    (task["actor_id"],),
                ).fetchall()
            result = "Sicherungsübersicht\n\n" + (
                "\n".join(
                    r["name"]
                    + ": "
                    + (
                        str(r["last_backup"])
                        if r["last_backup"]
                        else "Noch keine erfolgreiche Sicherung gemeldet."
                    )
                    for r in reports
                )
                or "Noch kein Gerät gekoppelt."
            )
        elif native:
            result = native_tools.run(task, context, check, progress)
        elif task.get('watch_snapshot') and observed.get('sources_changed'):
            from .project_watch import review_change
            result, reason = review_change(task, observed, watch_sources, check, respond)
            if reason and task.get('tools_enabled'):
                from .service_tasks import run
                observed['reviewed_change'] = json.loads(result)
                observed['new_preparation_reason'] = reason
                result = run(task, json.dumps(observed, ensure_ascii=False, default=str), check, respond)
        elif task.get("service_refs") or (
            task.get("tools_enabled") and task["kind"] == "assistant" and (not task.get("routine_id") or task.get('watch_snapshot'))
        ):
            from .service_tasks import run
            result = run(task, context, check, respond)
        else:
            result = respond(task, context, check, None if task.get("routine_id") else progress)
        if task.get("routine_id") and task["kind"] == "assistant" and not task.get("project_run"):
            if task.get("watch_snapshot"):
                from .project_watch import parse

                try:
                    evaluation = parse(result, watch_sources)
                except RuntimeError:
                    check()
                    retry = dict(task, prompt=task["prompt"] +
                        "\nYour previous answer failed evidence validation. Generate a fresh result using only "
                        "the exact kind, id, revision and verbatim body quotes of entries in sources. "
                        "Project rows are context, not citable sources. Return findings:[] if no valid finding remains.")
                    evaluation = parse(respond(retry, context, check, None), watch_sources)
            else:
                from .findings import parse

                evaluation = parse(result)
                result = evaluation.summary
        check()
        if task["kind"] in ("photo_process", "photo_ocr", "photo_analyze", "photo_edit", "photo_import"):
            from .photo_jobs import finish
            changed = finish(task, edit_result if edit_result is not None else photo_result, analysis=analysis_result)
        elif task.get('watch_snapshot'):
            from .rust_tools import _run
            changed = _run('routines', dict(operation='complete', task=str(task_id),
                generation=generation, result=evaluation.model_dump_json()), mode='routine-jobs')['completed']
        else:
            with connection(task["actor_id"]) as db:
                desktop_app_tasks.lock(db, task_id)
                routine = None
                if task.get("routine_id"):
                    routine = db.execute(
                        "SELECT * FROM routines WHERE id=%s AND (enabled OR %s) AND revision=%s FOR UPDATE",
                        (task["routine_id"], task["manual_run"], task["routine_revision"]),
                    ).fetchone()
                    if not routine:
                        raise RuntimeError("Die Routine wurde während der Prüfung geändert oder pausiert.")
                changed = db.execute(
                    "UPDATE tasks SET state='completed',result=%s,updated=now(),revision=revision+1 WHERE id=%s AND state='running' AND lease_until>now() AND generation=%s RETURNING id",
                    (result, task_id, generation),
                ).fetchone()
                if changed:
                    from .files import result_artifact

                    artifact = None
                    try:
                        with db.transaction():
                            if not task.get("photo_background") and not task.get("inbox_notice"):
                                artifact = result_artifact(db, task, result, audio=audio)
                    except HTTPException as error:
                        # A chat answer is already in PostgreSQL; its extra file is optional.
                        if task["kind"] != "assistant" or task.get("routine_id") or audio is not None or error.status_code not in (503, 507):
                            raise
                        event(db, task["data_owner"], "task.artifact_unavailable", {
                            "id": str(task_id), "status": error.status_code,
                        })
                        logging.getLogger("lumen.worker").warning("task.artifact_unavailable task_id=%s", task_id)
                    db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (artifact, task_id))
                if changed and task.get('inbox_notice'):
                    db.execute('UPDATE tasks SET dismissed=true,lease_until=NULL WHERE id=%s',(task_id,))
                if task.get("routine_id") and changed:
                    fingerprint = hashlib.sha256(result.encode()).hexdigest()
                    previous = db.execute(
                        "SELECT last_fingerprint FROM routines WHERE id=%s FOR UPDATE", (task["routine_id"],)
                    ).fetchone()
                    notify = previous and previous["last_fingerprint"] != fingerprint
                    if evaluation is not None:
                        from .findings import record
                        notify = bool(record(db, task, evaluation))
                    if routine.get('code_plan'):
                        from .code_flow_execution import finish
                        from .automation_policy import originating
                        with originating((task.get('engine_trace') or {}).get('automation_origin', [])):
                            plan_notify=finish(db,task,routine,result,previous and previous['last_fingerprint']!=fingerprint)
                        notify=bool(plan_notify)
                    if notify or routine.get('code_plan'):
                        db.execute(
                            "UPDATE routines SET last_fingerprint=%s WHERE id=%s",
                            (fingerprint, task["routine_id"]),
                        )
                    if notify:
                        from .routines import quiet_until

                        now = datetime.now(timezone.utc)
                        visible = quiet_until(routine, now) or now
                        from .notifications import proactive
                        proactive(db, task, evaluation, visible, result)
                    else:
                        if previous and not routine.get('code_plan'):
                            db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (task_id,))
                if changed:
                    event(db, task["data_owner"], "task.completed", {"id": str(task_id)})
                    desktop_app_tasks.lock(db, task_id)
        if changed and not task.get("photo_background") and not task.get("inbox_notice"):
            from .proposals import finish as finish_proposals
            try:
                finish_proposals(task)
            except Exception:
                logging.getLogger("lumen.worker").warning("proposals.automatic.failed")
            from .memory_learner import learn
            try:
                from .mobile_devices import task_scope
                scopes = task_scope(task)
                if not project_scope and not task.get('routine_id') and (scopes is None or 'memory' in scopes):
                    learn(task)
            except Exception:
                logging.getLogger("lumen.worker").warning("memory.learning.failed")
    except desktop_app_tasks.Denied:
        with connection() as db:
            _app_denied(db, task_id, generation)
    except WaitingForService:
        with connection(task["actor_id"]) as db:
            changed = db.execute(
                "UPDATE tasks SET state='waiting_approval',result='',lease_until=NULL,revision=revision+1,updated=now() WHERE id=%s AND state='running' AND generation=%s RETURNING data_owner",
                (task_id, generation),
            ).fetchone()
            if changed:
                from .notifications import publish
                call = db.execute("SELECT id FROM service_calls WHERE task_id=%s AND state='pending' ORDER BY created DESC LIMIT 1", (task_id,)).fetchone()
                publish(db, task['actor_id'], task['data_owner'], 'Eine Dienstanfrage wartet auf deine Freigabe',
                        'Prüfe die angefragte Aktion. Erst deine ausdrückliche Bestätigung erlaubt die Ausführung.',
                        kind='decision', key='task-approval:' + str(task_id), task_id=task_id, attention=True,
                        origin={'kind':'service_call','id':str(call['id'])} if call else {'kind':'task','id':str(task_id)})
                event(db, changed["data_owner"], "task.changed", {"id": str(task_id)})
    except Exception as error:
        logging.getLogger("lumen.worker").error(
            json.dumps({"event": "task.failed", "task_id": str(task_id), "error_type": type(error).__name__})
        )
        # Known user-facing errors only. No provider response bodies, secrets or prompts in logs.
        message = "Verarbeitung fehlgeschlagen. Bitte erneut versuchen."
        if isinstance(error, ConversationContextUnavailable):
            message = error.detail
        elif isinstance(error, RuntimeError):
            message = str(error)
        if task.get('watch_snapshot'):
            from .rust_tools import _run
            _run('routines', dict(operation='fail', task=str(task_id), generation=generation,
                error=message[:300].replace('\0', '\ufffd')), mode='routine-jobs')
        else:
            with connection() as db:
                failed = db.execute(
                    "UPDATE tasks SET state='failed',error=%s,updated=now() WHERE id=%s AND state='running' AND generation=%s RETURNING id",
                    (message[:300], task_id, generation),
                ).fetchone()
                if failed and task.get('inbox_notice'):
                    db.execute('UPDATE tasks SET dismissed=true,lease_until=NULL WHERE id=%s',(task_id,))
                if failed and not task.get("photo_background") and not task.get("inbox_notice"):
                    from .notifications import publish
                    publish(db, task['actor_id'], task['data_owner'], 'Lumen konnte den Auftrag nicht abschließen',
                            message[:300], kind='problem', key='task-problem:' + str(task_id), task_id=task_id,
                            origin={'kind':'task','id':str(task_id)}, attention=True)
                if task.get("project_run") and not task.get("manual_run"):
                    db.execute(
                        """UPDATE routines SET enabled=false,revision=revision+1,project_error=%s
                        WHERE id=%s AND revision=%s AND EXISTS
                        (SELECT 1 FROM tasks WHERE id=%s AND state='failed')""",
                        (message[:300], task["routine_id"], task["routine_revision"], task_id),
                    )
                event(db, task["data_owner"], "task.changed", {"id": str(task_id)})
    finally:
        if task["kind"] == "photo_edit":
            from .photo_edits import cleanup
            cleanup(task["id"])
        if task["kind"] == "photo_import":
            from .photo_import import cleanup
            cleanup(task["id"])
        if task["kind"] in ("photo_process", "photo_analyze", "photo_ocr"):
            from .photo_jobs import cleanup

            cleanup(task["id"])
        with connection() as db:
            paused = db.execute(
                "UPDATE tasks SET state='paused',lease_until=NULL,revision=revision+1 WHERE id=%s AND generation=%s AND state='pause_requested' RETURNING data_owner",
                (task_id, generation),
            ).fetchone()
            if paused:
                event(db, paused["data_owner"], "task.changed", {"id": str(task_id)})


def process_inbox():
    from .inbox_processing import process

    process()


def cleanup(tasks):
    """Scratch of interrupted Python bodies; the native clock already committed the recovery."""
    for row in tasks:
        identity, kind = row["id"], row["kind"]
        if kind == "photo_edit":
            from .photo_edits import cleanup as remove
        elif kind == "photo_import":
            from .photo_import import cleanup as remove
        elif kind in ("photo_process", "photo_analyze", "photo_ocr"):
            from .photo_jobs import cleanup as remove
        elif kind == "speech":
            from .voice import cleanup as remove
        elif kind == "transcription":
            from .speech import cleanup as remove
        else:
            continue
        remove(identity)


def cleanup_finished():
    from .photo_jobs import cleanup_finished as remove

    with connection() as db:
        remove(db)


OPERATIONS = {
    "execute": lambda op: execute(op["task_id"], op["generation"]),
    "memory_learn": lambda op: memory_learn(op["task_id"], op["generation"]),
    "inbox_process": lambda op: process_inbox(),
    "cleanup": lambda op: cleanup(op["tasks"]),
    "cleanup_finished": lambda op: cleanup_finished(),
}


def _bind_parent():
    """Die with the native worker; an orphaned body must not outlive its claim owner."""
    import ctypes
    import os
    import signal

    parent = os.environ.get("LUMEN_EXECUTOR_PARENT")
    if not parent:
        return
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL) != 0 or os.getppid() != int(parent):
        raise SystemExit("The native worker is gone")


def serve(source=sys.stdin, sink=sys.stdout):
    _bind_parent()
    lock = threading.Lock()

    def answer(identity, ok):
        with lock:
            sink.write(json.dumps({"id": identity, "ok": ok}) + "\n")
            sink.flush()

    def run(identity, operation):
        try:
            OPERATIONS[operation["op"]](operation)
        except Exception as error:
            logging.getLogger("lumen.worker").error(
                json.dumps({"event": "operation.failed", "op": operation.get("op"), "error_type": type(error).__name__}))
            answer(identity, False)
        else:
            answer(identity, True)

    # Queue concurrency is bounded natively; this only caps parallel bodies of one child.
    with ThreadPoolExecutor(max_workers=16, thread_name_prefix="lumen-task") as pool:
        for line in source:
            request = json.loads(line)
            pool.submit(run, request["id"], request["operation"])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    serve()
