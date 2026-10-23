# Durable execution

Procrastinate uses the same PostgreSQL service as Lumen. An outbox transaction creates the task before the dispatcher publishes it. Duplicate delivery is harmless because execution claims only a queued task. The completed database state and artifact record commit together. This is not an
exactly-once guarantee for external systems: an uncertain external write is not
blindly replayed, and stopping a task does not undo a completed external action. Files use a deterministic task identity, so recovery does not create a second result file.

A running task owns a renewable 60-second lease. An expired lease becomes `interrupted`; restarting a worker never automatically repeats an uncertain external operation. The user can inspect the result and deliberately create another task. Procrastinate's delivery record may remain `doing` after a killed process; Lumen's durable task state is authoritative and prevents its replay from repeating effects.

`tests/test_queue_process.py` starts the actual dispatcher and Procrastinate worker against a disposable PostgreSQL database. It kills the process during a synthetic engine operation, restarts it, redelivers the outbox item, and executes a due interval routine. The operation marker occurs once and the periodic task produces one artifact, even after redelivery. DST and two-scheduler behavior have separate clock-controlled tests in `test_routine_recovery.py`.
