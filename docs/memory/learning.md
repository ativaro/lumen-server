# Learning and permissions

## What Lumen keeps

Under **Settings → Memory and learning** you control whether Lumen may use memories
and learn from conversations. When memory is off, Lumen cannot read,
save, change or forget any memories through its tools. If only learning is switched off,
you can still explicitly ask Lumen to remember something.

With learning switched on, Lumen can directly save lasting statements about yourself made in an attended conversation.
In an unattended run such as a routine, Lumen only prepares saving, correcting and
forgetting as a proposal. Your memory changes only when you allow it.
If the Notes area is set to “read only”, there is no proposal there either.
“I generally want short answers” describes a preference. “Summarize this page
briefly” applies to the current task. Quotes and texts to translate or revise
count as material even if they are written in the first person.

The tools are only available with the rights of the task. A subtask cannot
write personal memories. As soon as the run has read outside content, the existing
origin check for personal statements applies. The check happens when saving.

## Review and take back

Under the answer, **Remembered:** leads directly to the entry. **Take back** removes a new
entry or restores the version from before this answer. This also applies if Lumen
changed the same entry several times in the answer. Other entries stay unchanged.
A change you made in between or later is
kept. With “Forget …” you have an entry removed. Forgetting is final.

In **Memory → Review memories**, proposals that are already open can still be decided until their
previous deadline expires. This also applies to authorized proposals from Inbox.
Saving directly needs no further model call.

## Own guides

If saving guides is allowed, a run with learning switched on can record a
successful approach as a guide. A guide is no evidence of personal
facts. Switching guides off prevents their use and new entries
of this type.

## Paired desktop

The server no longer runs its own learning check after the conversation. The earlier
interface for locally answered questions is gone as well. Under “This device”,
Desktop 1.2.0-263 can therefore report “Server learning is not available for this device”.
For learning in the account, use a conversation on the server. The pairing stays.

The API still returns `automatic: false` for older settings. When saving,
this outdated field may be missing. It sets no right and does not overwrite old values.

## Earlier evidence

The following results describe older versions with a follow-up run.

### Real model check on 2026-10-08

With the existing DeepSeek-v4.1-flash connection via Ollama Cloud, OpenCode
1.18.34 and a purely synthetic account: a Japanese preference was extracted,
reviewed and approved as a proposal; an English correction of the same ID with
revision 2. The extraction run used real inference; the preceding
assistant confirmation was a fixture. Duration 16.55 seconds. This qualifies
this flow and this model, not automatically all languages or providers.

### Permissions and learning results · 2026-10-09

Lumen Knowledge → Memory shows the number of usable and still locked
memories. “Review memories” shows the complete contents; up to 100
explicitly selected versions are approved atomically. If a
version changes beforehand, nothing is adopted. Devices and MCP cannot set an approval.
Desktop sync offers a direct entry into this server view.

A plain approval keeps the automatic origin and confirmation of solutions;
real manual changes of content or category still protect against automatic
correction. Synchronized content changes need to be reviewed again.
The server learning status shows adopted entries and open proposals with a conversation link.
Desktop also reports empty and failed learning runs. Faulty model responses
are no longer shown as a successful empty learning run. The correction mark
is kept during server-side learning.
