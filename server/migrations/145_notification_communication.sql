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

ALTER TABLE notification_preferences ADD COLUMN delivery jsonb NOT NULL DEFAULT '{}';
ALTER TABLE notifications ADD COLUMN push_after timestamptz NOT NULL DEFAULT clock_timestamp();
ALTER TABLE notifications ADD COLUMN push_mode text NOT NULL DEFAULT 'immediate' CHECK(push_mode IN ('immediate','digest'));
CREATE INDEX notifications_feed ON notifications(user_id,GREATEST(updated,visible_after) DESC,id DESC);

-- Existing cards retain their owner and state; only their intent/return reference is enriched.
UPDATE notifications n SET origin=jsonb_build_object('kind','task','id',t.id),
 kind=CASE WHEN t.state='waiting_approval' THEN 'decision' WHEN t.state IN ('failed','interrupted') THEN 'problem' ELSE n.kind END
 FROM tasks t WHERE n.task_id=t.id AND n.user_id=t.actor_id AND NOT n.proactive;
UPDATE notifications n SET origin=jsonb_build_object('kind','service_call','id',c.id)
 FROM service_calls c WHERE n.task_id=c.task_id AND n.user_id=c.user_id AND n.kind='decision' AND c.state='pending';
