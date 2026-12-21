-- The identity remains after disconnection. Losing the account must never select every inbox.
ALTER TABLE routines ADD COLUMN mail_account uuid,
    ADD CONSTRAINT routine_mail_scope CHECK (mail_account IS NULL OR trigger = 'mail.received');
