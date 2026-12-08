-- New work tells the worker at once, over PostgreSQL's notifications as the event streams do (287): a task entered in
-- the outbox, and a conversation that became free for the task waiting behind it. The clock's tick stays and finds the
-- same work without a notification. Additions only, no row changes.
CREATE FUNCTION lumen_work_waiting() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM pg_notify('lumen_outbox', '');
 RETURN NULL;
END $$;

CREATE TRIGGER outbox_waiting AFTER INSERT OR UPDATE OF queued ON outbox
 FOR EACH ROW WHEN (NOT NEW.queued) EXECUTE FUNCTION lumen_work_waiting();

CREATE TRIGGER lane_freed AFTER UPDATE OF state ON tasks
 FOR EACH ROW WHEN (OLD.state IN ('queued','running','waiting_approval')
   AND NEW.state NOT IN ('queued','running','waiting_approval'))
 EXECUTE FUNCTION lumen_work_waiting();
