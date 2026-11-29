-- Lumen handelt („Stufen und Handeln“): per person and area what Lumen may change on its own in
-- its own runs (Wachdienst, Vorhaben): 'read' (nur lesen), 'confirm' (mit Ja ändern) or 'unasked'
-- (ohne Rückfrage). A missing row means 'confirm' everywhere, so no existing account becomes more
-- permissive without its own choice. The calendar offers no step without asking. `house_service`
-- names the person's remote MCP connection that is their house; the house level applies to it only.
CREATE TABLE action_levels (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 household text NOT NULL DEFAULT 'confirm' CHECK(household IN ('read','confirm','unasked')),
 mail text NOT NULL DEFAULT 'confirm' CHECK(mail IN ('read','confirm','unasked')),
 calendar text NOT NULL DEFAULT 'confirm' CHECK(calendar IN ('read','confirm')),
 tasks text NOT NULL DEFAULT 'confirm' CHECK(tasks IN ('read','confirm','unasked')),
 notes text NOT NULL DEFAULT 'confirm' CHECK(notes IN ('read','confirm','unasked')),
 files text NOT NULL DEFAULT 'confirm' CHECK(files IN ('read','confirm','unasked')),
 house_service uuid REFERENCES service_access(id) ON DELETE SET NULL,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1),
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE action_levels ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_action_levels ON action_levels
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON action_levels TO lumen_app;

-- One step Lumen took or proposes in its own run: exactly what it does (`step`), what taking it
-- back does (`undo`, required: a step without a way back never runs without asking) and its state.
-- The row is the receipt: it is written before anything is changed, and an unclear outcome is
-- never retried.
CREATE TABLE acts (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 kind text NOT NULL CHECK(kind IN ('note','reminder','mail_sort','file','household')),
 area text NOT NULL CHECK(area IN ('household','mail','tasks','notes','files')),
 title text NOT NULL CHECK(char_length(title) BETWEEN 1 AND 200),
 why jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(why)='array'),
 step jsonb NOT NULL CHECK(jsonb_typeof(step)='object'),
 undo jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(undo)='object'),
 result jsonb NOT NULL DEFAULT '{}',
 asked boolean NOT NULL,
 state text NOT NULL CHECK(state IN ('proposed','declined','executing','done','failed','uncertain','undoing','undone','undo_failed')),
 error text NOT NULL DEFAULT '',
 created timestamptz NOT NULL DEFAULT now(),
 expires timestamptz NOT NULL DEFAULT now()+interval '7 days',
 decided timestamptz,
 undone timestamptz
);
CREATE INDEX acts_recent ON acts(user_id,created DESC);
CREATE INDEX acts_task ON acts(task_id) WHERE task_id IS NOT NULL;
ALTER TABLE acts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_acts ON acts USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON acts TO lumen_app;

-- One quiet time instead of four: the quiet time of Lumen Notification (notification_preferences
-- .delivery: quiet_from, quiet_until, timezone) holds for notices and pushes and for Inbox notices;
-- Lumen's own initiative (Mitdenken, Wachdienst, Vorhaben) starts no run in it, while routines the
-- person planned and events run at their time and only their notice waits. The quiet times of the Inbox and of each routine (routines and Mitdenken) are taken
-- over once, here, and then removed. Rule (decided 29.11.2026), per account: a saved notification
-- quiet time stays and the others are dropped; otherwise an Inbox quiet time that is switched on and
-- differs from its default 22:00–07:00 (start rounded down, end up to the full hour, with the Inbox
-- zone); otherwise the most frequent quiet time of the switched-on own routines that is neither none
-- nor their default 22–7 (on a tie the longer one, with that routine's zone); otherwise the default
-- 22–8 stays. A saved notification zone is never replaced.
WITH inbox AS (
 SELECT owner_id AS user_id,
  split_part(payload->>'quiet_start',':',1)::int AS from_hour,
  (split_part(payload->>'quiet_end',':',1)::int+(split_part(payload->>'quiet_end',':',2)::int>0)::int)%24 AS until_hour,
  coalesce(nullif(payload->>'timezone',''),'UTC') AS zone
 FROM inbox_preferences
 WHERE payload ? 'quiet_start' AND coalesce((payload->>'quiet_enabled')::boolean,true)
  AND (payload->>'quiet_start',payload->>'quiet_end') IS DISTINCT FROM ('22:00','07:00')
), routine AS (
 SELECT DISTINCT ON (user_id) user_id,quiet_start AS from_hour,quiet_end AS until_hour,timezone AS zone
 FROM routines
 WHERE enabled AND template='' AND quiet_start<>quiet_end AND (quiet_start,quiet_end)<>(22,7)
 GROUP BY user_id,quiet_start,quiet_end,timezone
 ORDER BY user_id,count(*) DESC,(quiet_end-quiet_start+24)%24 DESC,quiet_start
), chosen AS (
 SELECT coalesce(i.user_id,r.user_id) AS user_id,
  CASE WHEN i.user_id IS NULL THEN r.from_hour ELSE i.from_hour END AS from_hour,
  CASE WHEN i.user_id IS NULL THEN r.until_hour ELSE i.until_hour END AS until_hour,
  CASE WHEN i.user_id IS NULL THEN r.zone ELSE i.zone END AS zone
 FROM inbox i FULL JOIN routine r ON r.user_id=i.user_id
)
INSERT INTO notification_preferences(user_id,delivery)
SELECT user_id,jsonb_build_object('quiet_from',from_hour,'quiet_until',until_hour,'timezone',zone) FROM chosen
ON CONFLICT(user_id) DO UPDATE SET
 delivery=notification_preferences.delivery||jsonb_build_object('quiet_from',excluded.delivery->'quiet_from','quiet_until',excluded.delivery->'quiet_until')
  ||CASE WHEN notification_preferences.delivery ? 'timezone' THEN '{}'::jsonb ELSE jsonb_build_object('timezone',excluded.delivery->'timezone') END,
 revision=notification_preferences.revision+1
WHERE NOT (notification_preferences.delivery ? 'quiet_from' OR notification_preferences.delivery ? 'quiet_until');
UPDATE inbox_preferences SET payload=payload-'quiet_start'-'quiet_end'-'quiet_enabled'-'timezone',revision=revision+1
 WHERE payload ?| ARRAY['quiet_start','quiet_end','quiet_enabled','timezone'];
ALTER TABLE routines DROP COLUMN quiet_start, DROP COLUMN quiet_end;
