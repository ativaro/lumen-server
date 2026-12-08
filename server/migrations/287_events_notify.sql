-- Open event streams are told at once instead of looking every second (rust/src/events.rs). A notification goes
-- out at commit, carries no content and gives no right: each stream still reads through its own session and row
-- security, and looks by itself now and then, so a lost notification only costs time. Additions only, no row changes.
-- commits that notify queue on PostgreSQL's one notification lock; fine at household scale.
CREATE FUNCTION lumen_events_added() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 -- The lowest new id: ids are taken before commit, so a stream that already sent a higher one reads back to here.
 PERFORM pg_notify('lumen_events', min(id)::text) FROM added HAVING count(*)>0;
 RETURN NULL;
END $$;
CREATE TRIGGER events_added AFTER INSERT ON events REFERENCING NEW TABLE AS added
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_events_added();
-- What ends or changes the access of an open stream writes no event: it wakes the streams too, so that a sign-out,
-- a withdrawn device right or project membership is noticed at once, as before.
CREATE FUNCTION lumen_access_changed() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM pg_notify('lumen_events', '');
 RETURN NULL;
END $$;
CREATE TRIGGER sessions_ended AFTER DELETE ON sessions
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_access_changed();
CREATE TRIGGER device_access_changed AFTER UPDATE OF permissions_revision,revoked ON devices
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_access_changed();
CREATE TRIGGER account_access_changed AFTER UPDATE OF active ON users
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_access_changed();
CREATE TRIGGER project_access_changed AFTER INSERT OR UPDATE OR DELETE ON project_collection_members
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_access_changed();
-- A stream examines other people's events once, so whatever can make an older event visible has to wake it. The read
-- rules of events look at accounts and project members (above) and, for a Drive recipient, at the shares and at where
-- a file or folder lies and whether it is in the bin. Other shares and memberships do not enter these rules.
CREATE TRIGGER drive_shares_changed AFTER INSERT OR UPDATE OR DELETE ON drive_shares
 FOR EACH STATEMENT EXECUTE FUNCTION lumen_access_changed();
CREATE TRIGGER file_place_changed AFTER UPDATE OF folder_id,trashed ON files
 FOR EACH ROW WHEN (OLD.folder_id IS DISTINCT FROM NEW.folder_id OR OLD.trashed AND NOT NEW.trashed)
 EXECUTE FUNCTION lumen_access_changed();
CREATE TRIGGER folder_place_changed AFTER UPDATE OF parent_id,trashed ON file_folders
 FOR EACH ROW WHEN (OLD.parent_id IS DISTINCT FROM NEW.parent_id OR OLD.trashed AND NOT NEW.trashed)
 EXECUTE FUNCTION lumen_access_changed();
