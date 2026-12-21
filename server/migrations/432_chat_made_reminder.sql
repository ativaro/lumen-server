-- A reminder Lumen sets from a message she asked it about („Mach das“) leads back to that message like a note or a task
-- does: it is recorded as made from it (`chat_links.kind = 'reminder'`, `resource_id` = the key the reminder was made
-- under, `notifications.reminder_key`). Only the kind is added to what a record of 'made' may name; no row changes.
ALTER TABLE chat_links DROP CONSTRAINT chat_links_kind_check;
ALTER TABLE chat_links ADD CONSTRAINT chat_links_kind_check CHECK (kind IN (
    'note', 'file', 'folder', 'project', 'project_task', 'inbox_task', 'event',
    'mail', 'conversation', 'recording', 'code', 'system', 'incident', 'bookmark', 'household', 'memory')
    OR (how = 'made' AND kind IN ('contact', 'mail_draft', 'vault_entry', 'reminder')));
