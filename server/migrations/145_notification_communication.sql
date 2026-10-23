ALTER TABLE notifications ADD COLUMN kind text NOT NULL DEFAULT 'message'
 CHECK(kind IN ('message','result','question','decision','suggestion','problem','reminder'));
ALTER TABLE notifications ADD COLUMN resolved boolean NOT NULL DEFAULT false;
ALTER TABLE notifications ADD COLUMN origin jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(origin)='object');
ALTER TABLE notifications ADD COLUMN source_key text CHECK(length(source_key)<=256);
ALTER TABLE notifications ADD COLUMN updated timestamptz NOT NULL DEFAULT clock_timestamp();
UPDATE notifications SET updated=created,
 kind=CASE WHEN proactive THEN 'suggestion'
 WHEN reminder_key IS NOT NULL AND snoozed_until>created THEN 'reminder'
 WHEN task_id IS NOT NULL THEN 'result' ELSE 'message' END;
CREATE UNIQUE INDEX notifications_source_key ON notifications(user_id,source_key) WHERE source_key IS NOT NULL;

CREATE OR REPLACE FUNCTION notification_state_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF ROW(NEW.read,NEW.archived,NEW.snoozed_until,NEW.resolved,NEW.kind,NEW.title,NEW.body,NEW.origin,NEW.attention)
 IS DISTINCT FROM ROW(OLD.read,OLD.archived,OLD.snoozed_until,OLD.resolved,OLD.kind,OLD.title,OLD.body,OLD.origin,OLD.attention) THEN
  NEW.state_revision := OLD.state_revision+1;
 END IF;
 RETURN NEW;
END;
$$;
