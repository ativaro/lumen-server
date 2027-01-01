-- Deleting for good in the Inbox and the calendar (`rust/src/purge`). A task goes with its edit receipts, a draft with
-- its attachment rows; the stored objects are left to the collector (`storage_gc`). The row rules of all three tables
-- already hold them to their owner.
GRANT DELETE ON inbox_tasks,inbox_task_edits,inbox_draft_attachments TO lumen_app;

-- A time of a series deleted for good stays cancelled, also through an older program that restores it: while the
-- series keeps its times, that exception stays exactly as it is. A split or a new rhythm moves keys and passes.
CREATE FUNCTION lumen_purged_time_stays() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF ARRAY[NEW.payload->'start',NEW.payload->'end',NEW.payload->'repeat',NEW.payload->'recurrence',
          NEW.payload->'timezone',NEW.payload->'_closed']
    IS NOT DISTINCT FROM ARRAY[OLD.payload->'start',OLD.payload->'end',OLD.payload->'repeat',OLD.payload->'recurrence',
          OLD.payload->'timezone',OLD.payload->'_closed']
  AND EXISTS(SELECT 1 FROM jsonb_each(coalesce(OLD.payload->'_exceptions','{}'::jsonb)) x
    WHERE x.value->>'purged'='true' AND (NEW.payload->'_exceptions'->x.key) IS DISTINCT FROM x.value) THEN
  RAISE EXCEPTION 'deleted for good' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_purged_time_stays() FROM PUBLIC;
CREATE TRIGGER purged_time_stays BEFORE UPDATE OF payload ON inbox_calendar_events
 FOR EACH ROW EXECUTE FUNCTION lumen_purged_time_stays();
