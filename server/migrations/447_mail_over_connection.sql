-- A mailbox over one of the person's MCP connections (rust/src/mail_google.rs): it names its connection and has no
-- IMAP or SMTP target. Only additions: every account stored before keeps its targets and stays as it is.
ALTER TABLE mail_accounts ADD COLUMN service_id uuid REFERENCES service_access(id);
ALTER TABLE mail_accounts ALTER COLUMN imap_target DROP NOT NULL, ALTER COLUMN smtp_target DROP NOT NULL;
ALTER TABLE mail_accounts ADD CONSTRAINT mail_accounts_way CHECK (
    CASE WHEN service_id IS NULL THEN imap_target IS NOT NULL AND smtp_target IS NOT NULL
         ELSE imap_target IS NULL AND smtp_target IS NULL END);

-- Gmail names a mail and its conversation with text; Lumen's mail routes need a number. `page` keeps Google's mark
-- of the page that follows the mail with this number, by the question that was asked.
CREATE TABLE mail_gmail_messages (
    account_id uuid NOT NULL REFERENCES mail_accounts(id) ON DELETE CASCADE,
    uid bigint GENERATED ALWAYS AS IDENTITY (MINVALUE 2 MAXVALUE 4294967295),
    message text NOT NULL,
    thread text NOT NULL,
    page jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (account_id, uid),
    UNIQUE (account_id, message)
);
ALTER TABLE mail_gmail_messages ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_mail_gmail_messages ON mail_gmail_messages
    USING (EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id = account_id AND a.user_id = lumen_uid()))
    WITH CHECK (EXISTS(SELECT 1 FROM mail_accounts a WHERE a.id = account_id AND a.user_id = lumen_uid() AND NOT a.revoked));
GRANT SELECT, INSERT, UPDATE ON mail_gmail_messages TO lumen_app;
