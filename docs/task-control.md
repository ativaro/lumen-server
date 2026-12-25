# Controlling tasks

Tasks shows running and earlier executions from conversations, projects and
automations. Status, origin, target, last progress, result and error
belong to the execution. Starting creates a task; stopping ends this
run. Running again creates a new ID and keeps the old history.
A running task is stopped before a restart.

Conversation restarts keep the previous conversation context as a fixed copy.
Source links and service permissions are checked again; explicitly
attached copies are kept. Project restarts use the current
project version including dependencies. Automations can run once
again without activating or moving their schedule. Deactivating an
automation ends its running tasks and prevents further automatic
starts. External steps already executed are not taken back by stopping.

Readers can watch. Running personal tasks again uses only
your own account; project tasks need project and original rights; a project membership
grants no blanket release of linked private content.
Duplicate start requests with the same ID create exactly one new run.

## Check on 6 October 2026

175 backend checks passed after integrating the Persona and Files changes, 9 environment-dependent checks skipped.
Web build with TypeScript successful. Browser with a separate PostgreSQL database:
new task, stop during real worker execution, preserved partial result,
restart with a new ID and jump back to the old result, try again after an error,
one-time deactivated automation, deactivate an automation and stop a running
run, read rights, search, status and origin filters and German and English checked.
Views at 320, 768, 1024 and 1440 pixels without horizontal overflow.
The model call was replaced in a controlled way for the stop test; execution and
abort protection ran through the real worker.

## Historical installed state of 06.10.2026

On 6 October 2026 installed locally as `task-control-d79ffb7` for API, worker and web;
source state integrated into `main`. PostgreSQL dump and earlier
container images are under `.runtime/task-control-before.*`. The migration of that time added fields. The way-back receipts of that time are under
`.runtime/task-control-release-d79ffb7/rollback-images.json`; they are not a
rollback procedure for today's databases. For a current way back,
[server backup and recovery](server-recovery.md) applies.

Over HTTPS with a verified server certificate: a task completed through the real queue,
a new run with a new ID and an unchanged previous result,
result file HTTP 200, event history and active worker checked. In the installed
browser additionally ran again, stopped and opened the earlier result;
no browser exception. Temporary account, tasks, queue entries
and result files removed afterwards. Installed Python files as well as delivered
JavaScript and CSS files compared against the release.
