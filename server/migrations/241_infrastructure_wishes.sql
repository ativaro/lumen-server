-- Infrastructure app, block 2f, stage 2. Wünsche: someone asks for something about the owner's IT in
-- a mail or in a conversation with Lumen. Lumen records it with where it came from and who asked;
-- the server checks the sender against the owner's contacts and directory whenever it is shown. A
-- Wunsch prepares a task; it is never a yes and allows nothing. Only the owner, in the app, starts
-- the run that proposes the plan, and only the owner's yes runs it. Additive: one new table, no
-- existing row changes.
CREATE TABLE infrastructure_wishes (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 via text NOT NULL CHECK(via IN ('mail','conversation')),
 -- The mail it came in, or the turn of the conversation that recorded it.
 message_id uuid REFERENCES inbox_message_states(id) ON DELETE SET NULL,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 -- Who asked, as the mail's From names them or as the owner said; empty for the owner.
 sender_name text NOT NULL DEFAULT '' CHECK(length(sender_name)<=200),
 sender_address text NOT NULL DEFAULT '' CHECK(length(sender_address)<=254),
 -- Where a reply to the mail would go, when its Reply-To names another address.
 reply_to text NOT NULL DEFAULT '' CHECK(length(reply_to)<=254),
 quote text NOT NULL CHECK(length(quote) BETWEEN 1 AND 1000),
 -- What Lumen made of it: the task in the owner's words, and where.
 what text NOT NULL CHECK(length(what) BETWEEN 1 AND 200),
 system_id uuid REFERENCES infrastructure_systems(id) ON DELETE SET NULL,
 guide text CHECK(length(guide) BETWEEN 1 AND 120),
 state text NOT NULL DEFAULT 'open' CHECK(state IN ('open','prepared','declined')),
 run_task uuid REFERENCES tasks(id) ON DELETE SET NULL,
 asked timestamptz NOT NULL,
 created timestamptz NOT NULL DEFAULT now(),
 decided timestamptz
);
-- One Wunsch per mail.
CREATE UNIQUE INDEX infrastructure_wishes_mail ON infrastructure_wishes(user_id,message_id) WHERE message_id IS NOT NULL;
CREATE INDEX infrastructure_wishes_recent ON infrastructure_wishes(user_id,created DESC);
ALTER TABLE infrastructure_wishes ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_wishes ON infrastructure_wishes
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND (system_id IS NULL OR EXISTS(
 SELECT 1 FROM infrastructure_systems s WHERE s.id=system_id AND s.user_id=lumen_uid())));
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_wishes TO lumen_app;
