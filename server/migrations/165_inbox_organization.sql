-- Additive private Inbox metadata; no existing mail or calendar data is rewritten.
CREATE TABLE inbox_contacts (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 payload jsonb NOT NULL,
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE inbox_preferences (
 owner_id uuid PRIMARY KEY REFERENCES users(id),
 payload jsonb NOT NULL,
 revision integer NOT NULL DEFAULT 1,
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE inbox_message_states (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 account_id uuid NOT NULL REFERENCES mail_accounts(id),
 folder text NOT NULL,
 validity bigint NOT NULL,
 uid bigint NOT NULL,
 metadata jsonb NOT NULL DEFAULT '{}',
 favorite boolean NOT NULL DEFAULT false,
 snoozed_until timestamptz,
 followup_at timestamptz,
 wait_for_reply boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(account_id,folder,validity,uid)
);
CREATE TABLE inbox_rules (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 account_id uuid NOT NULL REFERENCES mail_accounts(id),
 payload jsonb NOT NULL,
 enabled boolean NOT NULL DEFAULT false,
 position integer NOT NULL DEFAULT 0,
 baseline_validity bigint,
 baseline_uid bigint,
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_contacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbox_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbox_message_states ENABLE ROW LEVEL SECURITY;
ALTER TABLE inbox_rules ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_contacts_private ON inbox_contacts FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
CREATE POLICY inbox_preferences_private ON inbox_preferences FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
CREATE POLICY inbox_messages_private ON inbox_message_states FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid() AND EXISTS(
  SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked));
CREATE POLICY inbox_rules_private ON inbox_rules FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid() AND EXISTS(
  SELECT 1 FROM mail_accounts a WHERE a.id=account_id AND a.user_id=lumen_uid() AND NOT a.revoked));
GRANT SELECT,INSERT,DELETE ON inbox_contacts,inbox_rules,inbox_message_states TO lumen_app;
GRANT SELECT,INSERT ON inbox_preferences TO lumen_app;
GRANT UPDATE(payload,revision,updated) ON inbox_contacts,inbox_preferences TO lumen_app;
GRANT UPDATE(payload,enabled,position,baseline_validity,baseline_uid,revision,updated) ON inbox_rules TO lumen_app;
GRANT UPDATE(folder,validity,uid,metadata,favorite,snoozed_until,followup_at,wait_for_reply,revision,updated) ON inbox_message_states TO lumen_app;
CREATE INDEX inbox_contacts_owner ON inbox_contacts(owner_id,id);
CREATE INDEX inbox_messages_owner ON inbox_message_states(owner_id,account_id,id);
CREATE INDEX inbox_rule_order ON inbox_rules(owner_id,account_id,position,id);
