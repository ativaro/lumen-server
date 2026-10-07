ALTER TABLE notifications ADD COLUMN archived boolean NOT NULL DEFAULT false;
ALTER TABLE notifications ADD COLUMN snoozed_until timestamptz;
ALTER TABLE notifications ADD COLUMN state_revision bigint NOT NULL DEFAULT 1;
ALTER TABLE notifications ADD COLUMN body text NOT NULL DEFAULT '';
ALTER TABLE notifications ADD COLUMN attention boolean NOT NULL DEFAULT false;
ALTER TABLE notifications ADD COLUMN reminder_key uuid;
CREATE UNIQUE INDEX notifications_reminder_key ON notifications(user_id,reminder_key);
CREATE INDEX notifications_user_page ON notifications(user_id,id);

CREATE FUNCTION notification_state_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF ROW(NEW.read,NEW.archived,NEW.snoozed_until) IS DISTINCT FROM
     ROW(OLD.read,OLD.archived,OLD.snoozed_until) THEN
    NEW.state_revision := OLD.state_revision + 1;
  END IF;
  RETURN NEW;
END;
$$;
CREATE TRIGGER notification_state_revision BEFORE UPDATE ON notifications
FOR EACH ROW EXECUTE FUNCTION notification_state_revision();
