# Lumen projects and tasks

A project brings together sources, conversations, analyses and tasks. Originals
keep their own access rights; project membership releases no private files,
conversations or Code tools.

In the **Tasks** tab, a title is enough. Entries can be checked off, given a
multi-line note and an optional due date, and moved into a recoverable trash. The
desktop server app uses the same interface. On narrow screens the list opens a
detail view of its own with **Back to list**.

**Reminders** are personal. The point in time creates a notification in Lumen
Notification; phone notices are optional per reminder and use the existing
delivery settings and the quiet time. Reading the notification completes no task.
Checking off or archiving ends the reminder; reopening does not reactivate it
automatically. When project access is lost, new titles and contents are not
passed on to former members.

**Code actions** are optional: select an existing tool or an automation in Lumen
Code, check the preview and start it explicitly. The link starts nothing. Task
text and project reference serve as input; the Code action keeps its own sources,
shares, revisions and execution confirmations. Result and run status are visible
in the project. A completed run does not change the human checkmark. Where the project or the to-do is not surely
the person's (shared, holding words of others, or a to-do that came from a mail), the run of a tool counts as
having read foreign content ([Tools](assistant-tools.md)).

## Common data and tool path

- `/api/project-collections/{project_id}/tasks` uses existing manual
  `project_items`; there is no second store of tasks. Writing requires the current
  revision and the right to edit the project.
- Migration148 adds Code references as well as personal reminder and run
  assignments. RLS protects these assignments per person and current project
  right. Stored originals are neither moved nor converted.
- Code starts through the existing transactions from `code_library` and
  `code_block_runs`. Desktop connections have to share projects **and** Code;
  a withdrawn Code share blocks no ordinary text or checkmark changes.
- Native Lumen tools `lumen_project_task_*`, matching paired MCP tools and the
  built-in capability `lumen-project-tasks` use the same API core.
  In a source-bound project conversation, only the matching read tools are
  allowed.
- `/api/projects/{project_id}/items` carries undertakings and tasks. An entry
  executes nothing and does not repeat; what should run regularly is an ordinary
  routine with a task text. The project model introduces no workspaces.

## Checks

`tests/test_project_checklist.py` checks real PostgreSQL storage, competing
revisions, readers and other accounts, desktop app permissions, the reminder life
cycle, revocation and existing Code execution without automatic completion.
`web/tests/project-checklist.browser.js` checks the real interface with synthetic
API responses: text and blank lines, deliberate start, keeping conflicts,
trash, four themes and widths 320–1440. Before installation, a separate staging
run with ordinary synthetic accounts follows. A source check alone confirms
neither APNs delivery on a real iPhone nor native Mobile UI.
